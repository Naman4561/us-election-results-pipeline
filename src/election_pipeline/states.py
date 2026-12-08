"""Every covered state: its races, vote methods and parser, shared by jobs and the dashboard.

The registry is built from the election in force (``config/elections/current``), whose
definition says each state's races, source and policies; ``State`` is in ``state_model``.
"""

from election_pipeline import elections
from election_pipeline.state_model import State

__all__ = ["ELECTION", "STATES", "State", "parser_for", "state_adapter"]

ELECTION = elections.load()
STATES = ELECTION.states


def state_adapter(code):
    if code not in STATES:
        raise ValueError(f"No state adapter registered for {code}")
    return STATES[code]


def parser_for(source):
    adapter = state_adapter(source.state)
    return adapter.parser.parse
