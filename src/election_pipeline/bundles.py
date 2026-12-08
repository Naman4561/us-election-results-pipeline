"""Pin a multi-file source in one deterministic, compressed, replayable archive.

This is the one place a collection takes its backend: a state whose adapter names a
``collection_backend`` (``collectors/<backend>.py``) is collected by it, and every other bundle
is its source's files fetched in order.
"""

from importlib import import_module

from election_pipeline.collectors.common import Bundle
from election_pipeline.states import STATES


def kept_archive(store, state, source):
    """The archive a county-bundle collection builds on, read before a changed source setting
    clears the state: a county bundle keeps its accepted counties when its address changes. None
    for any other source."""
    adapter = STATES.get(source.state)
    if adapter and adapter.collection_backend == "county_files":
        return store.cached_archive(state)
    return None


def fetch_bundle(source, settings, destination, *, previous=None, store=None, force_download=False):
    adapter = STATES.get(source.state)
    if adapter and adapter.collection_backend:
        backend = import_module("election_pipeline.collectors." + adapter.collection_backend)
        return backend.fetch_bundle(
            source,
            settings,
            destination,
            previous=previous,
            store=store,
            force_download=force_download,
        )
    with Bundle(source, settings, destination) as bundle:
        for name, url in (*source.files, (source.primary_filename, source.url)):
            if stopped := bundle.get(name, url):
                return stopped
        return bundle.finish()
