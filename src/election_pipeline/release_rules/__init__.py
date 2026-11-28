"""A state's own rules for ordering and reusing releases (R-002).

Almost every state's results are ordered by the generic rule in ``publication``: a release is
older than the live one by its report time, else by when its bytes were first collected. A state
whose source needs more says so here, in a module named for its slug (``fl.py``, ``ia.py``) that
defines ``RULES``, an instance of a ``Rules`` subclass. ``publication`` asks only these hooks, so
it holds no state's facts and a new election's source IDs keep the rules in force.
"""

from importlib import import_module


class Rules:
    """What every state without rules of its own does: nothing beyond the generic ordering."""

    # A source whose byte-different copies of one version are never accepted as the live data
    # (they must be an equivalent release, or an explicit restore).
    strict_copies = False

    def describe(self, conn, row):
        """Add what the rules need to the release metadata read from the database."""

    def forward(self, conn, current, metadata):
        """Judge an incoming release against the live one before the generic ordering. Raise
        ``ValueError`` to refuse it, return True to accept it outright, False to go on."""
        return False

    def equivalent(self, conn, current, metadata):
        """Whether the incoming release is the live one under another snapshot, so there is
        nothing to publish."""
        return False


DEFAULT = Rules()


def for_source(source_id):
    """The rules of the state whose results source is ``source_id`` in the election in force."""
    from election_pipeline.states import STATES

    for state in STATES.values():
        if state.source_id == source_id:
            name = f"election_pipeline.release_rules.{state.parser_module or state.slug}"
            try:
                return import_module(name).RULES
            except ModuleNotFoundError as error:
                if error.name != name:
                    raise
    return DEFAULT
