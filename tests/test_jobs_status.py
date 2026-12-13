"""Status zadania w rejestrze: porażka zgłoszona w wyniku i odporność puli.

Bez prawdziwej bazy i bez sieci: zapis do `job_runs`, sprzątanie historii
i Telegram są podmienione.
"""

import asyncio
from datetime import datetime, timezone

import pytest

from app import jobs
from app.database import engine

LAST_SUCCESS = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def run_job(monkeypatch):
    """Uruchamia zarejestrowaną funkcję przez `_runner` i zwraca (rekord, powiadomienia)."""
    notified = []

    async def no_flush(record):
        record.dirty = False

    async def no_prune(name):
        return None

    async def fake_notify(record):
        notified.append(record.error)

    monkeypatch.setattr(jobs, "_flush", no_flush)
    monkeypatch.setattr(jobs, "_prune", no_prune)
    monkeypatch.setattr(jobs, "_notify_failure", fake_notify)

    def _run(fn):
        name = "test_job"
        jobs.register(name, fn, persist=False)
        record = jobs._JOBS[name]
        record.state = "idle"
        record.last_success_at = LAST_SUCCESS

        async def go():
            started, accepted = await jobs.start(name, trigger="manual")
            assert accepted
            await started.task
            return started

        try:
            return asyncio.run(go()), notified
        finally:
            jobs._JOBS.pop(name, None)
            jobs._FUNCS.pop(name, None)

    return _run


def test_reported_failure_marks_job_failed(run_job):
    async def fn():
        return {"status": "failed"}

    record, notified = run_job(fn)

    assert record.state == "failed"
    assert record.last_success_at == LAST_SUCCESS
    assert record.error == "job reported status=failed"
    assert record.result == {"status": "failed"}
    assert notified == ["job reported status=failed"]
    assert record.stage == "done"


def test_reported_error_uses_message_from_result(run_job):
    async def fn():
        return {"status": "error", "error": "BGG niedostępne", "note": "inne"}

    record, _ = run_job(fn)

    assert record.state == "failed"
    assert record.error == "BGG niedostępne"
    assert record.last_success_at == LAST_SUCCESS


def test_reported_failure_falls_back_to_note(run_job):
    async def fn():
        return {"status": "failed", "note": "0 rekordów"}

    record, _ = run_job(fn)

    assert record.error == "0 rekordów"


def test_ok_result_succeeds(run_job):
    async def fn():
        return {"status": "ok", "total": 3}

    record, notified = run_job(fn)

    assert record.state == "succeeded"
    assert record.last_success_at > LAST_SUCCESS
    assert record.result == {"status": "ok", "total": 3}
    assert record.error is None
    assert notified == []


def test_result_without_status_succeeds(run_job):
    async def fn():
        return None

    record, _ = run_job(fn)

    assert record.state == "succeeded"
    assert record.result == {"status": "ok"}


def test_exception_still_fails(run_job):
    async def fn():
        raise RuntimeError("connection is closed")

    record, notified = run_job(fn)

    assert record.state == "failed"
    assert record.error == "RuntimeError: connection is closed"
    assert record.last_success_at == LAST_SUCCESS
    assert notified == ["RuntimeError: connection is closed"]


def test_run_foreground_returns_reported_result(monkeypatch, run_job):
    """Stare synchroniczne endpointy oddają wynik funkcji jak dotąd."""
    async def no_flush(record):
        record.dirty = False

    async def nothing(*_args, **_kwargs):
        return None

    monkeypatch.setattr(jobs, "_flush", no_flush)
    monkeypatch.setattr(jobs, "_prune", nothing)
    monkeypatch.setattr(jobs, "_notify_failure", nothing)

    async def fn():
        return {"status": "failed", "error": "x", "games": 2}

    jobs.register("test_fg", fn, persist=False)
    try:
        assert asyncio.run(jobs.run_foreground("test_fg")) == {
            "status": "failed", "error": "x", "games": 2,
        }
    finally:
        jobs._JOBS.pop("test_fg", None)
        jobs._FUNCS.pop("test_fg", None)


class _Rows:
    def __init__(self, rows):
        self._rows = rows

    def mappings(self):
        return self

    def all(self):
        return self._rows


class _RestoreSession:
    rows = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def execute(self, *_args, **_kwargs):
        return _Rows(self.rows)

    async def commit(self):
        return None


def _row(state, result):
    finished = datetime(2026, 12, 13, 10, 0, tzinfo=timezone.utc)
    return {
        "job": "test_restore", "run_id": "r1", "state": state, "trigger": "schedule",
        "stage": "done", "stage_detail": None, "stage_index": None, "stage_count": None,
        "progress_current": None, "progress_total": None, "progress_unit": None,
        "counters": {}, "started_at": finished, "finished_at": finished,
        "result": result, "error": None,
    }


@pytest.mark.parametrize(
    "state, result, counted",
    [
        ("succeeded", {"status": "done"}, True),
        # Wiersz sprzed poprawki: porażka zgłoszona wynikiem zapisana jako sukces.
        ("succeeded", {"status": "failed"}, False),
        ("failed", None, False),
    ],
)
def test_restore_counts_only_real_successes(monkeypatch, state, result, counted):
    async def fn():
        return None

    jobs.register("test_restore", fn)
    _RestoreSession.rows = [_row(state, result)]
    monkeypatch.setattr(jobs, "AsyncSessionLocal", _RestoreSession)
    try:
        asyncio.run(jobs.init_jobs_table())
        record = jobs._JOBS["test_restore"]
        assert record.state == state
        assert (record.last_success_at is not None) is counted
    finally:
        jobs._JOBS.pop("test_restore", None)
        jobs._FUNCS.pop("test_restore", None)


def test_engine_pings_pooled_connections():
    """Martwe połączenie po restarcie Postgresa ma być wykryte przed użyciem."""
    assert engine.sync_engine.pool._pre_ping is True
