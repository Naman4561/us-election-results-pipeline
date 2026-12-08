"""A race's ballot candidates, and the split of a printed contest into them and its write-ins.

Illinois, New Jersey and Wisconsin each reviewed a table of their races' candidates and the
spellings their reports print (``tables/<state>-contests.json``). How a report's printed names
are compared is that table's ``names`` entry, so the three states share this code and differ only
in data:

- ``drop``: patterns removed from a printed name (after its spaces are collapsed, before it is
  upper-cased) before only its letters are compared: party marks, a note in parentheses.
- ``write_in``: a pattern a printed name matches when it is a write-in line.
- ``unknown``: what a printed name that is neither a ballot candidate nor a write-in is:
  ``refuse`` (the table must be extended and reviewed) or ``write_in`` (counted as one).
"""

import json
import re

from election_pipeline import elections

NAMES = {"drop", "write_in", "unknown"}


def table(filename):
    """A reviewed contest table (``config/elections/<election>/tables/<filename>``)."""
    return json.loads(elections.table(filename).decode("utf-8"))


class Rules:
    """How a state's reports print candidate names (a table's ``names``)."""

    def __init__(self, spec):
        if set(spec) - NAMES or spec.get("unknown") not in ("refuse", "write_in"):
            raise ValueError("A table's names are drop, write_in and unknown (refuse or write_in)")
        self.drop = [re.compile(pattern) for pattern in spec.get("drop", [])]
        self.write_in = re.compile(spec["write_in"]) if spec.get("write_in") else None
        self.unknown = spec["unknown"]

    def key(self, name):
        """A spelling's comparison key: dropped parts removed, letters only, upper case."""
        name = " ".join(str(name).split())
        for pattern in self.drop:
            name = pattern.sub("", name)
        return re.sub(r"[^A-Z]", "", name.upper())

    def is_write_in(self, printed):
        return bool(self.write_in and self.write_in.search(printed))


class Race:
    """One race's ballot candidates: ``names`` is {spelling key: (name, party)}."""

    def __init__(self, race, entry, rules):
        self.race, self.rules, self.names = race, rules, {}
        for candidate in entry["candidates"]:
            for spelling in [candidate["name"], *candidate.get("spellings", [])]:
                key = rules.key(spelling)
                if self.names.get(key, (candidate["name"],))[0] != candidate["name"]:
                    raise ValueError(f"{race}: spelling {spelling!r} names two candidates")
                self.names[key] = (candidate["name"], candidate["party"])
        self.ballot = {name for name, _ in self.names.values()}
        self.party = dict(self.names.values())
        # Declared write-in candidates, as reports print them without saying so.
        self.written = {rules.key(name) for name in entry.get("write_ins", [])}
        if self.written & set(self.names):
            raise ValueError(f"{race}: a write-in spelling names a ballot candidate")

    def split(self, lines, label):
        """{name: votes} for the ballot candidates and the write-in total from a contest's
        (printed name, votes) lines, each ballot candidate found once."""
        found, write_in = {}, 0
        for printed, votes in lines:
            written = self.rules.is_write_in(printed) or self.rules.key(printed) in self.written
            candidate = None if written else self.names.get(self.rules.key(printed))
            if candidate is None:
                if not written and self.rules.unknown == "refuse":
                    raise ValueError(f"{self.race} {label}: unknown candidate {printed!r}")
                write_in += votes
                continue
            if candidate[0] in found:
                raise ValueError(f"{self.race} {label}: {candidate[0]} printed twice")
            found[candidate[0]] = votes
        if set(found) != self.ballot:
            missing = sorted(self.ballot - set(found))
            raise ValueError(f"{self.race} {label}: ballot candidate missing: {missing}")
        return found, write_in
