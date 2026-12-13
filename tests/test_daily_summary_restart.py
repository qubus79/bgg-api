"""Podsumowanie dnia: przebieg przerwany restartem serwera nie jest awarią."""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from app.utils import daily_summary as summary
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


# --- Niedostarczone podsumowanie ------------------------------------------------


def _summary(monkeypatch, delivered_for):
    """Uruchamia podsumowanie; Telegram przyjmuje tylko etykiety z `delivered_for`."""
    texts = []

    async def no_lock():
        return False

    async def fake_runs(_since):
        return [{**_run(), "job": "bgg_collection"}]

    async def fake_scrape(label, *_args, **_kwargs):
        return label in delivered_for

    async def fake_text(text):
        texts.append(text)
        return True

    monkeypatch.setattr(summary, "SUMMARY_ENABLED", True)
    monkeypatch.setattr(summary, "already_sent", no_lock)
    monkeypatch.setattr(summary, "_fetch_runs", fake_runs)
    monkeypatch.setattr(summary, "send_scrape_message", fake_scrape)
    monkeypatch.setattr(summary, "send_text_message", fake_text)
    return asyncio.run(summary.run_daily_summary()), texts


ALL_LABELS = {label for label, _daily in summary.SUMMARY_JOBS.values()}


def test_undelivered_summary_reports_failure(monkeypatch):
    result, texts = _summary(monkeypatch, ALL_LABELS - {"BGG collection sync"})

    assert result["status"] == "failed"
    assert "bgg_collection" in result["error"]
    assert result["undelivered"] == 1
    assert result["messages"] == len(ALL_LABELS) - 1
    # Własna, krótka wiadomość o porażce (ogólnej _runner już nie wysyła).
    assert len(texts) == 1 and "podsumowanie dnia niepełne" in texts[0]


def test_delivered_summary_is_ok(monkeypatch):
    result, texts = _summary(monkeypatch, ALL_LABELS)

    assert result["status"] == "ok"
    assert result["messages"] == len(ALL_LABELS)
    assert texts == []
