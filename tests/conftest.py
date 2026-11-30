from __future__ import annotations

import pytest

from harness.store.db import Database


def gotcha(handle: str, detail: str) -> str:
    """Failure prefix for gotcha-pin tests: the detail carries the trap's why (full history:
    grep .claude/learnings-archive.md for the handle or the test name)."""
    return f"GOTCHA REGRESSION [{handle}] {detail}"


@pytest.fixture(autouse=True)
def _pin_served_model_probe(monkeypatch, request):
    """Unit tests must not hit the live server for the served model. The
    `live` tier exercises the real probe (it drives the actual server), so
    it is exempt; everything else gets the probe pinned to None — composition
    then falls back to HARNESS_LOCAL_MODEL / the default, which is exactly
    what the offline tests assert."""
    if request.node.get_closest_marker("live"):
        return
    import harness.providers.served as served

    monkeypatch.setattr(served, "_probe_served_model", lambda *a, **k: None)


@pytest.fixture
async def db(tmp_path):
    """A migrated, throwaway SQLite database on a local disk (pytest tmp dir)."""
    database = await Database.open(tmp_path / "test.db")
    yield database
    await database.close()
