"""Tryb plays per gra (BGG_PLAYS_SOURCE=game): porażka wszystkich gier = porażka zadania."""

import asyncio

from app.scraper import bgg_plays as scraper


class _Rows:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows


class _Session:
    rows = []

    async def execute(self, *_args, **_kwargs):
        return _Rows(self.rows)

    async def close(self):
        return None


class _Client:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False


def _run(monkeypatch, outcomes):
    """`outcomes` — wynik `_sync_game_plays` dla kolejnych gier."""
    _Session.rows = [(bgg_id, f"Gra {bgg_id}", 5) for bgg_id in range(1, len(outcomes) + 1)]
    by_id = dict(zip(range(1, len(outcomes) + 1), outcomes))

    async def fake_sync(_client, _auth, _sem, _idx, _total, bgg_id, _title, _cache):
        return by_id[bgg_id]

    async def no_cache():
        return None

    messages.clear()

    async def record_message(name, status, *_args, severity="success", **_kwargs):
        messages.append((status, severity))

    monkeypatch.setattr(scraper, "AsyncSessionLocal", _Session)
    monkeypatch.setattr(scraper, "_make_client", _Client)
    monkeypatch.setattr(scraper, "BGGAuthSessionManager", lambda: None)
    monkeypatch.setattr(scraper, "build_hash_cache", no_cache)
    monkeypatch.setattr(scraper, "_sync_game_plays", fake_sync)
    monkeypatch.setattr(scraper, "send_scrape_message", record_message)
    return asyncio.run(scraper.update_bgg_plays_from_collection())


messages = []

ERROR = {"inserted": 0, "updated": 0, "errors": 1}
OK = {"inserted": 2, "updated": 0, "skipped": 1}


def test_every_game_failed_reports_failure(monkeypatch):
    result = _run(monkeypatch, [ERROR, ERROR])

    assert result["status"] == "failed"
    assert result["errors"] == 2
    assert "2" in result["error"]
    assert messages == [("⚠️ FAILED", "error")]


def test_some_games_failed_is_still_success(monkeypatch):
    result = _run(monkeypatch, [ERROR, OK])

    assert "status" not in result
    assert result["errors"] == 1
    assert result["inserted"] == 2
    assert messages == [("✅ SUCCESS", "success")]


def test_no_games_is_not_a_failure(monkeypatch):
    result = _run(monkeypatch, [])

    assert "status" not in result
    assert result["errors"] == 0
