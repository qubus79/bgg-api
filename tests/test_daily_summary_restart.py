"""Podsumowanie dnia: przebieg przerwany restartem serwera nie jest awarią."""

from datetime import datetime, timedelta, timezone

import pytest

from app.utils.daily_summary import build_note

START = datetime(2026, 12, 13, 10, 0, tzinfo=timezone.utc)


def _run(state="succeeded", error=None):
    return {
        "job": "bgg_collection",
        "state": state,
        "error": error,
        "counters": {},
        "result": None,
        "started_at": START,
        "finished_at": START + timedelta(minutes=5),
    }


@pytest.mark.parametrize("error", ["interrupted: server restart", "przerwane: restart serwera"])
def test_restart_counts_as_restart_not_failure(error):
    # jobs.init_jobs_table zapisuje tekst angielski, starsze wiersze mają polski.
    note = build_note([_run(), _run(state="failed", error=error)])

    assert "wszystkie udane" in note
    assert "nieudany" not in note
    assert "1 restart serwera" in note


def test_real_failure_still_counts():
    note = build_note([_run(), _run(state="failed", error="RuntimeError: boom")])

    assert "1 nieudany" in note
    assert "restart" not in note
