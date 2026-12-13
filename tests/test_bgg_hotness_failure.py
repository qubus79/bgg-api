"""Hotness gier: porażka szczegółów WSZYSTKICH gier = porażka zadania.

Bez sieci i bazy: `fetch_xml`, klient HTTP, Telegram i sesja są podmienione.
"""

import asyncio
import xml.etree.ElementTree as ET

import httpx

from app.scraper import bgg_hotness as scraper
from app.tasks import bgg_hotness as task

HOT_LIST = ET.fromstring(
    '<items>'
    '<item id="1" rank="1"><name value="Gra 1"/></item>'
    '<item id="2" rank="2"><name value="Gra 2"/></item>'
    '</items>'
)
THING = ET.fromstring('<items><item id="1"><description>Opis</description></item></items>')


class _Client:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False


def _fetch(monkeypatch, failing_ids):
    """Uruchamia scraper; szczegóły gier z `failing_ids` rzucają błąd HTTP."""
    messages = []

    async def fake_fetch_xml(_client, url):
        if url == scraper.HOT_GAMES_URL:
            return HOT_LIST
        if any(f"id={bgg_id}" in url for bgg_id in failing_ids):
            raise httpx.ConnectError("BGG niedostępne")
        return THING

    async def record_message(_name, status, *_args, severity="success", **_kwargs):
        messages.append((status, severity))

    monkeypatch.setattr(scraper, "fetch_xml", fake_fetch_xml)
    monkeypatch.setattr(scraper, "_make_client", _Client)
    monkeypatch.setattr(scraper, "send_scrape_message", record_message)
    monkeypatch.setattr(scraper, "HOTNESS_DETAIL_PAUSE_SECONDS", 0)
    games, errors = asyncio.run(scraper.fetch_bgg_hotness_games())
    return games, errors, messages


def test_all_details_failed_sends_failure_message(monkeypatch):
    games, errors, messages = _fetch(monkeypatch, failing_ids=[1, 2])

    assert len(games) == 2
    assert errors == 2
    assert messages == [("⚠️ FAILED", "error")]


def test_some_details_failed_is_success(monkeypatch):
    games, errors, messages = _fetch(monkeypatch, failing_ids=[2])

    assert errors == 1
    assert messages == [("✅ SUCCESS", "success")]


def test_no_details_failed(monkeypatch):
    _games, errors, messages = _fetch(monkeypatch, failing_ids=[])

    assert errors == 0
    assert messages == [("✅ SUCCESS", "success")]


class _Session:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    def add_all(self, _rows):
        return None

    async def commit(self):
        return None


def _update(monkeypatch, games, errors):
    async def fake_fetch(ctx=None):
        return games, errors

    async def no_clear(_session):
        return None

    monkeypatch.setattr(task, "fetch_bgg_hotness_games", fake_fetch)
    monkeypatch.setattr(task, "AsyncSessionLocal", _Session)
    monkeypatch.setattr(task, "clear_hot_games", no_clear)
    monkeypatch.setattr(task, "BGGHotGame", lambda **kw: kw)
    return asyncio.run(task.update_hot_games())


GAMES = [{"bgg_id": 1, "name": "Gra 1"}, {"bgg_id": 2, "name": "Gra 2"}]


def test_task_reports_failure_when_all_details_failed(monkeypatch):
    result = _update(monkeypatch, GAMES, 2)

    assert result["status"] == "failed"
    assert "2" in result["error"]


def test_task_succeeds_when_some_details_failed(monkeypatch):
    result = _update(monkeypatch, GAMES, 1)

    assert result == {"status": "done", "total": 2, "errors": 1}


def test_task_empty_list_is_not_a_failure(monkeypatch):
    result = _update(monkeypatch, [], 0)

    assert result["status"] == "done"
