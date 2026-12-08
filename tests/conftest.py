"""Shared test setup."""
import pytest


@pytest.fixture(scope="session", autouse=True)
def runs_db(tmp_path_factory):
    """Point runs/chs.db at a temp folder for the whole session, so module-scoped fixtures that
    ingest data never touch the real runs/ folder. Tests that need a fresh database override it."""
    mp = pytest.MonkeyPatch()
    mp.setenv("CHS_RUNS_DIR", str(tmp_path_factory.mktemp("runs")))
    yield
    mp.undo()
