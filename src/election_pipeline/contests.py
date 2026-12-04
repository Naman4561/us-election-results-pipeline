"""Contest ids: the one place they are built, read and translated.

The convention is in docs/architecture/contest-ids.md.

An id is ``{STATE}-{LEVEL}-{OFFICE}[-{NUMBER}][-{EXTRAS}]``: ``FL-US-SEN-3-S`` is Florida's
special election for its Class 3 U.S. Senate seat; ``AK-US-HOU-00`` is Alaska's at-large U.S. House
seat; ``FL-ST-GOV`` is Florida's governor. Levels and offices are registered below, so a new office
is one entry here, and ``parse`` refuses any id that does not fit the registry.
"""

import functools
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

CONFIG = Path(__file__).resolve().parents[2] / "config"

# What an id's level and office slots may hold. ``number`` is the pattern of the slot after the
# office, or None where the office takes none.
LEVELS = {"US": "federal", "ST": "state"}
EXTRAS = ("S", "R")  # in this order; S special, R runoff
EXTRA_NAMES = {"S": "special", "R": "runoff"}


@dataclass(frozen=True)
class Office:
    name: str
    number: str | None
    number_means: str = ""
    # Elected by the whole state (a Senate seat, the governor), not by a district within it.
    statewide: bool = False


OFFICES = {
    ("US", "SEN"): Office("U.S. Senate", r"[123]", "the seat's Senate class", statewide=True),
    ("US", "HOU"): Office("U.S. House", r"[0-9]{2}", "the district; 00 is at-large"),
    ("ST", "GOV"): Office("Governor", None, statewide=True),
}
STATE = re.compile(r"[A-Z]{2}")


@dataclass(frozen=True)
class Contest:
    state: str
    level: str
    office: str
    number: str | None
    extras: tuple[str, ...]

    @property
    def id(self):
        return contest_id(self.state, self.level, self.office, self.number, self.extras)

    @property
    def statewide(self):
        return OFFICES[self.level, self.office].statewide

    @property
    def district(self):
        """A House race's district number (0 at large); None for any other office."""
        if (self.level, self.office) != ("US", "HOU"):
            return None
        return int(self.number)

    @property
    def special(self):
        return "S" in self.extras

    @property
    def runoff(self):
        return "R" in self.extras


def contest_id(state, level, office, number=None, extras=()):
    """The id of a contest, refused unless every slot is one the registry allows."""
    entry = OFFICES.get((level, office))
    if entry is None:
        raise ValueError(f"{level}-{office} is not a registered office")
    if not STATE.fullmatch(state):
        raise ValueError(f"{state!r} is not a state code")
    number = None if number is None else str(number)
    if (entry.number is None) != (number is None) or (
        number is not None and not re.fullmatch(entry.number, number)
    ):
        want = "no number" if entry.number is None else f"a number matching {entry.number}"
        raise ValueError(f"{level}-{office} takes {want}, not {number!r}")
    extras = tuple(extras)
    if list(extras) != [e for e in EXTRAS if e in extras] or len(set(extras)) != len(extras):
        raise ValueError(f"Extras are {EXTRAS} in that order, each once: {extras}")
    return "-".join([state, level, office, *([number] if number else []), *extras])


def parse(text):
    """The parts of an id, or ValueError if it is not one the registry allows."""
    parts = text.split("-")
    if len(parts) < 3:
        raise ValueError(f"Not a contest id: {text!r}")
    state, level, office, rest = parts[0], parts[1], parts[2], parts[3:]
    entry = OFFICES.get((level, office))
    number = None
    if entry is not None and entry.number is not None and rest:
        number, rest = rest[0], rest[1:]
    result = Contest(state, level, office, number, tuple(rest))
    if contest_id(*result.__dict__.values()) != text:
        raise ValueError(f"Not a contest id: {text!r}")
    return result


# The class of a Senate seat ---------------------------------------------------------------------


def regular_class(year):
    """The class whose regular election is held in ``year`` (2026: Class 2)."""
    if year % 2:
        raise ValueError(f"No Senate election is held in {year}")
    return (year - 2024) % 6 // 2 + 1


def classes():
    """{state: its two Senate classes} from ``config/senate_classes.toml``."""
    with (CONFIG / "senate_classes.toml").open("rb") as handle:
        return tomllib.load(handle)


def senate_class(state, year, declared=None):
    """The class of the Senate seat a state elects in ``year``.

    A regular election is the class that year belongs to. A special election is for a seat in
    another year's class, so the election definition declares which: ``declared``. Either must
    be one of the state's two classes.
    """
    held = classes()[state]
    seat = declared if declared is not None else regular_class(year)
    if seat not in held:
        raise ValueError(f"{state} has no Class {seat} seat (it has {held})")
    if declared is not None and declared == regular_class(year):
        raise ValueError(f"A Class {declared} seat is up in {year}: that is its regular election")
    return seat


def legacy(text):
    """A contest's id as it was written before this convention (``FL-SEN``, ``AK-AL``,
    ``LA-05-R``). Files saved before it are named from that form (``item-ga-sen.json``,
    ``KY-SEN.mhtml``), and saved files keep their names, so a parser that finds a race's file
    asks for the name here."""
    found = parse(text)
    seat = {"SEN": "SEN", "GOV": "GOV"}.get(found.office) or (
        "AL" if found.number == "00" else found.number
    )
    return "-".join([found.state, seat, *found.extras])


# Ids before this convention ---------------------------------------------------------------------

LEGACY = re.compile(
    r"(?P<state>[A-Z]{2})-(?P<seat>SEN|GOV|AL|[0-9]{2})(?:-(?P<extra>[A-Z0-9]{1,4}))?"
)


@functools.lru_cache(maxsize=4096)
def current(text):
    """A contest id as this convention writes it, whichever form ``text`` is in. Documents kept
    from before it (a county's signed review, a certification's pending races) name a race
    ``IL-SEN`` or ``MN-01``; read here, each is the race it named."""
    try:
        return parse(text).id
    except ValueError:
        pass
    from election_pipeline.states import STATES

    state = STATES.get(text[:2])
    number = state.senate_class if state and text[3:6] == "SEN" else None
    return from_legacy(text, number)


def from_legacy(text, senate_class=None):
    """The id of a contest under this convention, from its id before it (``FL-SEN``, ``AK-AL``,
    ``LA-05-R``). A Senate race needs its class: the old id does not say."""
    found = LEGACY.fullmatch(text)
    if found is None:
        raise ValueError(f"Not an id of the earlier form: {text!r}")
    state, seat, extra = found["state"], found["seat"], found["extra"]
    if extra is not None and extra not in EXTRAS:
        raise ValueError(f"No extra {extra!r} is registered ({text})")
    extras = (extra,) if extra else ()
    if seat == "SEN":
        if senate_class is None:
            raise ValueError(f"{text} is a Senate race: say which class")
        return contest_id(state, "US", "SEN", senate_class, extras)
    if senate_class is not None:
        raise ValueError(f"{text} is not a Senate race")
    if seat == "GOV":
        return contest_id(state, "ST", "GOV", None, extras)
    return contest_id(state, "US", "HOU", "00" if seat == "AL" else seat, extras)
