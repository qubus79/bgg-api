"""Bezpieczniki danych (007): awaria źródła nie kasuje ani nie nadpisuje
dobrych danych, a błąd nie zostawia znacznika „zrobione".

Bez sieci i bazy — wszystko, co wychodzi na zewnątrz, jest podmienione.
"""

import asyncio
import xml.etree.ElementTree as ET
from datetime import datetime

import pytest

from app.scraper import bgg_accessory as accessory_scraper
from app.scraper import bgg_game as game_scraper
from app.scraper import bgg_plays as plays_scraper
from app.scraper.bgg_collection_guard import IncompleteCollectionError, check_full_collection


def _item(bgg_id, modified="2026-12-01 10:00:00"):
    return (
        f'<item objecttype="thing" objectid="{bgg_id}" subtype="boardgame" collid="{bgg_id}">'
        f"<name>Gra {bgg_id}</name>"
        f'<status own="1" prevowned="0" fortrade="0" want="0" wanttoplay="0" wanttobuy="0" '
        f'wishlist="0" preordered="0" lastmodified="{modified}"/>'
        "</item>"
    )


def _collection(ids, total=None, modified="2026-12-01 10:00:00"):
    total = len(ids) if total is None else total
    return f'<items totalitems="{total}">' + "".join(_item(i, modified) for i in ids) + "</items>"


# --- Bezpiecznik pełnej listy ------------------------------------------------

@pytest.mark.parametrize(
    "xml, known, fragment",
    [
        ('<errors><error><message>Rate limit exceeded.</message></error></errors>', 5, "<errors>"),
        ('<message>Your request for this collection has been accepted</message>', 5, "<message>"),
        (_collection([1, 2], total=3), 5, "obcięta"),
        ('<items totalitems="0"></items>', 5, "pustą"),
        ("<items>" + _item(1) + "</items>", 5, "totalitems"),
    ],
)
def test_guard_rejects_bad_or_incomplete_list(xml, known, fragment):
    with pytest.raises(IncompleteCollectionError) as error:
        check_full_collection(ET.fromstring(xml), known, "gier")
    assert fragment in str(error.value)


def test_guard_accepts_complete_list():
    check_full_collection(ET.fromstring(_collection([1, 2])), 5, "gier")


def test_guard_accepts_empty_list_when_database_is_empty():
    check_full_collection(ET.fromstring('<items totalitems="0"></items>'), 0, "gier")


# --- Pełny sync kolekcji -----------------------------------------------------

class _Client:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False


def _run_collection(monkeypatch, collection_xml, known, private):
    """`private` — wynik pobrania danych prywatnych per bgg_id (None = błąd)."""
    persisted = {}

    async def fake_fetch_xml(_client, url, on_wait=None):
        if "/collection" in url:
            return ET.fromstring(collection_xml)
        return ET.fromstring("<items></items>")

    async def fake_known():
        return known

    async def fake_private(_client, _auth, bgg_id):
        return private.get(bgg_id)

    async def fake_persist(games_data, collection_ids=None):
        persisted["games"] = {g["bgg_id"]: g for g in games_data}
        persisted["collection_ids"] = collection_ids
        return 0, 0, 0, [], [], []

    async def no_message(*_args, **_kwargs):
        return True

    monkeypatch.setattr(game_scraper, "_make_client", _Client)
    monkeypatch.setattr(game_scraper, "BGGAuthSessionManager", lambda: None)
    monkeypatch.setattr(game_scraper, "fetch_xml", fake_fetch_xml)
    monkeypatch.setattr(game_scraper, "_load_known_games", fake_known)
    monkeypatch.setattr(game_scraper, "fetch_private_collection_item", fake_private)
    monkeypatch.setattr(game_scraper, "_persist_games", fake_persist)
    monkeypatch.setattr(game_scraper, "send_scrape_message", no_message)
    monkeypatch.setattr(game_scraper, "PRIVATE_PAUSE_SECONDS", 0)
    monkeypatch.setattr(game_scraper, "THING_REQUEST_PAUSE_SECONDS", 0)
    asyncio.run(game_scraper.fetch_bgg_collection("qubus"))
    return persisted


FRESH = datetime.utcnow()
KNOWN = {
    1: {"last_modified": "2026-11-01 10:00:00", "details_fetched_at": FRESH},
    2: {"last_modified": "2026-11-01 10:00:00", "details_fetched_at": FRESH},
}


@pytest.mark.parametrize(
    "xml",
    [
        _collection([1], total=2),                       # obcięta
        '<items totalitems="0"></items>',               # pusta przy niepustej bazie
        "<errors><error><message>x</message></error></errors>",
    ],
)
def test_collection_sync_leaves_table_untouched_on_bad_list(monkeypatch, xml):
    with pytest.raises(IncompleteCollectionError):
        _run_collection(monkeypatch, xml, KNOWN, {})


def test_failed_private_fetch_keeps_old_date_for_retry(monkeypatch):
    # Obie gry zmienione w BGG; dane prywatne gry 1 się nie pobrały.
    persisted = _run_collection(
        monkeypatch,
        _collection([1, 2]),
        KNOWN,
        {1: None, 2: {"purchase_price_paid": 100.0}},
    )

    game1, game2 = persisted["games"][1], persisted["games"][2]
    assert "last_modified" not in game1           # w bazie zostaje stara data → ponowienie
    assert "purchase_price_paid" not in game1     # dane prywatne w bazie nietknięte
    assert game1["status_owned"] is True          # dane publiczne zapisane jak dotąd
    assert game2["last_modified"] == "2026-12-01 10:00:00"
    assert game2["purchase_price_paid"] == 100.0
    # Następny przebieg znów zaplanuje dane prywatne gry 1.
    basics = {"1": {"last_modified": "2026-12-01 10:00:00"}}
    assert game_scraper.plan_game_fetches(basics, KNOWN, FRESH)[1] == ["1"]


def test_game_without_private_entry_is_not_retried(monkeypatch):
    persisted = _run_collection(monkeypatch, _collection([1, 2]), KNOWN, {1: {}, 2: {}})

    assert persisted["games"][1]["last_modified"] == "2026-12-01 10:00:00"


# --- Synchronizacja wybranych gier (z aplikacji) ---------------------------------

def test_sync_items_unknown_private_entry_keeps_old_date(monkeypatch):
    persisted = {}

    async def fake_fetch_xml(_client, url, on_wait=None):
        return ET.fromstring(_collection([1]) if "/collection" in url else "<items></items>")

    async def unknown_entry(_client, _auth, _bgg_id):
        return None   # błąd prywatnego API

    async def fake_persist(games_data, collection_ids=None):
        persisted["games"] = {g["bgg_id"]: g for g in games_data}
        return 0, 0, 0, [], [], []

    class _Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return False

        async def execute(self, *_args, **_kwargs):
            class _Result:
                def scalars(self):
                    class _Scalars:
                        def all(self):
                            return []
                    return _Scalars()
            return _Result()

    monkeypatch.setattr(game_scraper, "_make_client", _Client)
    monkeypatch.setattr(game_scraper, "BGGAuthSessionManager", lambda: None)
    monkeypatch.setattr(game_scraper, "fetch_xml", fake_fetch_xml)
    monkeypatch.setattr(game_scraper, "fetch_private_collection_entry", unknown_entry)
    monkeypatch.setattr(game_scraper, "_persist_games", fake_persist)
    monkeypatch.setattr(game_scraper, "AsyncSessionLocal", _Session)
    monkeypatch.setattr(game_scraper, "PRIVATE_PAUSE_SECONDS", 0)
    asyncio.run(game_scraper.sync_collection_items("qubus", [1]))

    assert "last_modified" not in persisted["games"][1]


# --- Akcesoria -------------------------------------------------------------------

def test_accessory_sync_leaves_table_untouched_on_truncated_list(monkeypatch):
    async def fake_fetch_xml(_client, _url):
        return ET.fromstring(_collection([1], total=4))

    async def fake_known():
        return {1: {}, 2: {}, 3: {}, 4: {}}

    async def must_not_persist(*_args, **_kwargs):
        raise AssertionError("zapis nie powinien się wykonać")

    monkeypatch.setattr(accessory_scraper, "_make_client", _Client)
    monkeypatch.setattr(accessory_scraper, "fetch_xml", fake_fetch_xml)
    monkeypatch.setattr(accessory_scraper, "_load_known_accessories", fake_known)
    monkeypatch.setattr(accessory_scraper, "_persist_accessories", must_not_persist)
    with pytest.raises(IncompleteCollectionError):
        asyncio.run(accessory_scraper.fetch_bgg_accessories("qubus"))


class _HashCache:
    def __init__(self):
        self.set = []

    async def get_hash(self, *_args):
        return None

    async def set_hash(self, suffix, identifier, value):
        self.set.append((suffix, identifier))

    async def delete_hash(self, *_args):
        return None


class _FailingCommitSession:
    """Sesja, której commit pada (np. zerwane połączenie z bazą)."""

    async def execute(self, *_args, **_kwargs):
        class _Result:
            def scalars(self):
                class _Scalars:
                    def all(self):
                        return []
                return _Scalars()

            def all(self):
                return []
        return _Result()

    def add(self, _obj):
        return None

    async def commit(self):
        raise RuntimeError("connection is closed")

    async def close(self):
        return None


def test_accessory_hash_not_saved_when_commit_fails(monkeypatch):
    cache = _HashCache()

    async def nothing(*_args, **_kwargs):
        return None

    monkeypatch.setattr(accessory_scraper, "AsyncSessionLocal", _FailingCommitSession)
    monkeypatch.setattr(accessory_scraper.changes_api, "forget_removed", nothing)
    with pytest.raises(RuntimeError, match="connection is closed"):
        asyncio.run(accessory_scraper._persist_accessories(
            [{"bgg_id": 1, "name": "Koszulki"}], {1}, cache,
        ))
    assert cache.set == []


# --- Plays (tryb per gra) ------------------------------------------------------------

class _Transaction:
    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, *_exc):
        if exc_type is not None:
            return False   # błąd w środku — nie zasłaniamy go
        raise RuntimeError("connection is closed")   # commit transakcji pada


class _FailingPlaysSession:
    def begin(self):
        return _Transaction()

    async def execute(self, *_args, **_kwargs):
        class _Result:
            def scalar_one_or_none(self):
                return None
        return _Result()

    def add(self, _obj):
        return None

    async def close(self):
        return None


def test_play_hash_not_saved_when_commit_fails(monkeypatch):
    cache = _HashCache()

    async def one_play(*_args, **_kwargs):
        return [{"id": 99}]

    monkeypatch.setattr(plays_scraper, "fetch_all_plays_for_game", one_play)
    monkeypatch.setattr(plays_scraper, "_play_to_model_data", lambda _p: {"play_id": 99})
    monkeypatch.setattr(plays_scraper, "AsyncSessionLocal", _FailingPlaysSession)
    monkeypatch.setattr(plays_scraper, "DEFAULT_DELAY_SECONDS", 0)
    with pytest.raises(RuntimeError, match="connection is closed"):
        asyncio.run(plays_scraper._sync_game_plays(
            None, None, asyncio.Semaphore(1), 1, 1, 10, "Gra", cache,
        ))
    assert cache.set == []


# --- Zapis gier bez pełnej listy nigdy nie usuwa (008) ------------------------------

class _RecordingSession:
    statements = []

    async def execute(self, statement, *_args, **_kwargs):
        _RecordingSession.statements.append(statement)

        class _Result:
            def scalars(self):
                class _Scalars:
                    def all(self):
                        return []
                return _Scalars()

            def all(self):
                return []
        return _Result()

    def add(self, _obj):
        return None

    async def commit(self):
        return None

    async def close(self):
        return None


def test_persist_games_without_full_list_never_deletes(monkeypatch):
    from sqlalchemy.sql.dml import Delete

    async def nothing(*_args, **_kwargs):
        return None

    _RecordingSession.statements = []
    monkeypatch.setattr(game_scraper, "AsyncSessionLocal", _RecordingSession)
    monkeypatch.setattr(game_scraper.changes_api, "forget_removed", nothing)
    asyncio.run(game_scraper._persist_games([{"bgg_id": 1, "title": "Gra 1"}]))

    assert not any(isinstance(s, Delete) for s in _RecordingSession.statements)
