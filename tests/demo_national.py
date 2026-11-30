"""The demo dashboard's national response, computed once for every test that reads it.

``/api/national`` builds a demo payload for all 50 states on each request (about 35 seconds), and
two tests read the same response, so the first to ask computes it and the rest share it.
"""

from functools import lru_cache
from types import SimpleNamespace

from fastapi.testclient import TestClient

from election_pipeline.dashboard.server import create_app


@lru_cache
def demo_national():
    response = TestClient(create_app(demo=True)).get("/api/national")
    return SimpleNamespace(
        status_code=response.status_code,
        content=response.content,
        headers=response.headers,
        json=response.json,
    )
