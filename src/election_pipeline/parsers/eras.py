"""Format eras: how a state's older raw files stay readable after its feed changes.

A state's current format is what its parser (``parse`` and its source definition) reads. When the
state's files change, the reader of the format that went out stays beside the new one as an
``Era`` in the parser module's ``ERAS``: how to tell an archive is in it (``detect``, from its
contents only), the definition it was collected under (``source``) and, if the format needs its
own reader, ``parse``. Nothing else changes: the archive is checked and read as it was when it
was collected, and the parse report says which era read it (``format_era``).

Who may use an era (docs/architecture/format-eras.md):

* **Live collection reads the current format only.** A state that goes back to an old format, or
  serves a broken file, fails loudly instead of being read by an old reader.
* **Re-reading a stored snapshot** (a replay, a reproduction, an adoption: ``rereading()``) may use
  any era, because the snapshot was accepted when it was collected.
* **An era that lacks contests** (``absent``: the feed did not carry them yet) is used only when
  adopting history (``scope.earlier_snapshot()``): its publication is never a live one, and says
  which contests it lacks.
"""

from __future__ import annotations

import zipfile
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Callable

from election_pipeline.parsers.scope import earlier

_rereading = ContextVar("rereading_stored_snapshot", default=False)
_current = ContextVar("current_era", default=None)


@dataclass(frozen=True)
class Era:
    name: str  # "before-governor": what this era was, in the words of the state's feed
    detect: Callable  # (archive_path) -> bool, from the archive's contents only
    source: Callable  # (source) -> the definition the archive was collected under
    parse: Callable | None = None  # (archive, source, settings, output, stats, reference)
    absent: frozenset = frozenset()  # contests this era's archives never carried

    def __post_init__(self):
        if not self.name or not all(isinstance(c, str) for c in self.absent):
            raise ValueError("An era needs a name and contest IDs")


@contextmanager
def rereading():
    """A stored snapshot, accepted when it was collected, is being read again."""
    token = _rereading.set(True)
    try:
        yield
    finally:
        _rereading.reset(token)


def is_rereading():
    return _rereading.get() or earlier()


def declared(parser_module):
    """The eras a state's parser module keeps, newest first."""
    return tuple(getattr(parser_module, "ERAS", ()))


def resolve(parser_module, archive_path):
    """The era ``archive_path`` is in and may be read as here, or None (read it as the current
    format: a live archive, or one that is in no declared era)."""
    if not is_rereading():
        return None
    for era in declared(parser_module):
        try:
            found = era.detect(archive_path)
        except (OSError, KeyError, ValueError, zipfile.BadZipFile):
            found = False  # not an archive of the shape the era's detector reads
        if found:
            return era if earlier() or not era.absent else None
    return None


@contextmanager
def reading_as(era):
    token = _current.set(era)
    try:
        yield
    finally:
        _current.reset(token)


def absent():
    """The contests the era being read never carried (empty for the current format)."""
    era = _current.get()
    return set(era.absent) if era else set()
