"""Synchronizacja wybranych akcesoriów (`POST /bgg_accessories/sync_items`)
i statusy przy nieudanym prywatnym wpisie — także dla gier.

Bez sieci i bazy: BGG, prywatne API, zapis i sesja są podmienione.
"""

import asyncio
import xml.etree.ElementTree as ET
from datetime import datetime

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.sql.dml import Delete

from app.models.bgg_accessory import BGGAccessory
from app.routes import bgg_accessory as accessory_routes
from app.scraper import bgg_accessory as scraper
from app.scraper import bgg_game as game_scraper

# Publiczne XML jeszcze ze starym stanem: akcesorium nadal „preordered".
STALE_XML = """<items totalitems="1">
  <item objecttype="thing" objectid="10" subtype="boardgameaccessory" collid="5">
    <name>Insert</name><numplays>0</numplays>
    <status own="0" prevowned="0" fortrade="0" want="0" wanttoplay="0" wanttobuy="0"
            wishlist="0" preordered="1" lastmodified="2026-11-02 09:38:57"/>
  </item>
</items>"""

THING = """<items>
  <item type="boardgameaccessory" id="10">
    <name type="primary" value="Insert"/>
    <description>Opis</description>
    <link type="boardgamepublisher" id="1" value="Folded Space"/>
  </item>
  <item type="boardgameaccessory" id="30">
    <name type="primary" value="Nowe koszulki"/>
    <yearpublished value="2026"/>
    <image>https://img/30.jpg</image>
  </item>
  <item type="boardgame" id="40">
    <name type="primary" value="To jest gra"/>
  </item>
</items>"""

OWNED = {"collid": "5", "status": {"own": True, "preordered": False}}


class _Client:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False


class _Session:
    """Sesja odczytu po zapisie — oddaje to, co „zapisał" `_persist_accessories`."""

    rows = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def execute(self, *_args, **_kwargs):
        rows = list(_Session.rows)

        class _Result:
            def scalars(self):
                class _Scalars:
                    def all(self):
                        return rows
                return _Scalars()
        return _Result()


def _run(monkeypatch, entries, ids, in_db=(), xml=STALE_XML, thing=THING):
    persisted = {}

    async def fake_fetch_xml(_client, url):
        return ET.fromstring(xml if "/collection" in url else thing)

    async def fake_entry(_client, _auth, bgg_id):
        return entries.get(bgg_id)

    async def fake_stored(_model, ids_):
        return {i for i in ids_ if i in in_db}

    async def no_cache():
        return None

    async def fake_persist(data, collection_ids, hash_cache):
        persisted["data"] = {d["bgg_id"]: d for d in data}
        persisted["collection_ids"] = collection_ids
        _Session.rows = [BGGAccessory(**{k: v for k, v in d.items()}) for d in data]
        return 0, len(data), 0, 0, [], [], [], []

    monkeypatch.setattr(scraper, "_make_client", _Client)
    monkeypatch.setattr(scraper, "BGGAuthSessionManager", lambda: None)
    monkeypatch.setattr(scraper, "fetch_xml", fake_fetch_xml)
    monkeypatch.setattr(scraper, "fetch_private_collection_entry", fake_entry)
    monkeypatch.setattr(scraper, "stored_ids", fake_stored)
    monkeypatch.setattr(scraper, "build_hash_cache", no_cache)
    monkeypatch.setattr(scraper, "_persist_accessories", fake_persist)
    monkeypatch.setattr(scraper, "AsyncSessionLocal", _Session)
    monkeypatch.setattr(scraper, "PRIVATE_PAUSE_SECONDS", 0)
    monkeypatch.setattr(scraper, "ACCESSORY_THING_PAUSE_SECONDS", 0)
    result = asyncio.run(scraper.sync_accessory_items("qubus", ids))
    return result, persisted


def test_preordered_to_owned_from_private_api(monkeypatch):
    result, persisted = _run(monkeypatch, {10: OWNED}, [10], in_db={10})

    item = persisted["data"][10]
    assert item["owned"] is True and item["preordered"] is False
    assert item["description"] == "Opis" and item["publisher"] == "Folded Space"
    assert persisted["collection_ids"] is None          # tryb bez usuwania
    assert result["removed"] == [] and result["skipped_removals"] == []
    assert result["accessories"][0]["owned"] is True


def test_unknown_private_entry_keeps_stored_statuses(monkeypatch):
    # Prywatne API nie odpowiedziało (None) — statusy w bazie bez zmian,
    # stary „preordered" z publicznego XML ich nie nadpisuje.
    _result, persisted = _run(monkeypatch, {10: None}, [10], in_db={10})

    item = persisted["data"][10]
    assert not set(scraper.STATUS_COLUMNS) & set(item)
    assert item["name"] == "Insert"                     # reszta danych jak dotąd


def test_unknown_private_entry_for_new_accessory_uses_xml(monkeypatch):
    # Nowe akcesorium nie ma stanu w bazie — jedynym źródłem jest XML.
    _result, persisted = _run(monkeypatch, {10: None}, [10], in_db=set())

    assert persisted["data"][10]["preordered"] is True


def test_empty_private_entry_never_deletes(monkeypatch):
    result, persisted = _run(monkeypatch, {10: {}}, [10], in_db={10})

    assert result["removed"] == [] and result["skipped_removals"] == [10]
    assert persisted["data"] == {} and persisted["collection_ids"] is None


def test_added_on_bgg_but_not_yet_in_xml(monkeypatch):
    entry = {"status": {"own": True}}
    _result, persisted = _run(monkeypatch, {30: entry, 40: entry}, [30, 40])

    new = persisted["data"][30]
    assert new["name"] == "Nowe koszulki" and new["year_published"] == 2026 and new["owned"] is True
    assert 40 not in persisted["data"]                  # `thing` to gra, nie akcesorium


def test_bgg_error_saves_nothing(monkeypatch):
    try:
        _run(monkeypatch, {10: {}}, [10], xml="<errors><error><message>x</message></error></errors>")
    except RuntimeError:
        return
    raise AssertionError("błąd BGG powinien przerwać synchronizację")


def test_endpoint_response_shape(monkeypatch):
    # Wynik prawdziwej synchronizacji (podmienione BGG) — przez endpoint idzie
    # z wierszami modelu, jak na produkcji (`row.__dict__`).
    result, _ = _run(monkeypatch, {10: OWNED}, [10], in_db={10})
    calls = []

    async def fake_sync(ids):
        calls.append(ids)
        return result

    app = FastAPI()
    app.include_router(accessory_routes.router)
    monkeypatch.setattr(accessory_routes.bgg_accessory, "sync_items", fake_sync)

    response = TestClient(app).post("/bgg_accessories/sync_items", json={"ids": [10]})

    assert response.status_code == 200
    body = response.json()
    print("\nprzykładowa odpowiedź:", body)
    assert set(body) == {"accessories", "removed", "skipped_removals"}
    item = body["accessories"][0]
    assert item["bgg_id"] == 10 and item["owned"] is True and item["preordered"] is False
    assert body["removed"] == [] and body["skipped_removals"] == []


# --- Zapis akcesoriów bez pełnej listy nigdy nie usuwa --------------------------------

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


def test_persist_accessories_without_full_list_never_deletes(monkeypatch):
    async def nothing(*_args, **_kwargs):
        return None

    _RecordingSession.statements = []
    monkeypatch.setattr(scraper, "AsyncSessionLocal", _RecordingSession)
    monkeypatch.setattr(scraper.changes_api, "forget_removed", nothing)
    asyncio.run(scraper._persist_accessories([{"bgg_id": 1, "name": "Insert"}], None, None))

    assert not any(isinstance(s, Delete) for s in _RecordingSession.statements)


# --- Gry: ta sama reguła statusów przy nieudanym prywatnym wpisie ---------------------

GAME_XML = """<items totalitems="1">
  <item objecttype="thing" objectid="10" subtype="boardgame" collid="5">
    <name>Gra</name><numplays>0</numplays>
    <status own="0" prevowned="0" fortrade="0" want="0" wanttoplay="0" wanttobuy="0"
            wishlist="0" preordered="1" lastmodified="2026-11-02 09:38:57"/>
  </item>
</items>"""


def _run_game(monkeypatch, entry, in_db):
    persisted = {}

    async def fake_fetch_xml(_client, url, on_wait=None):
        return ET.fromstring(GAME_XML if "/collection" in url else "<items></items>")

    async def fake_entry(_client, _auth, _bgg_id):
        return entry

    async def fake_stored(_model, ids_):
        return {i for i in ids_ if i in in_db}

    async def fake_persist(games_data, collection_ids=None):
        persisted.update({g["bgg_id"]: g for g in games_data})
        return 0, 0, 0, [], [], []

    monkeypatch.setattr(game_scraper, "_make_client", _Client)
    monkeypatch.setattr(game_scraper, "BGGAuthSessionManager", lambda: None)
    monkeypatch.setattr(game_scraper, "fetch_xml", fake_fetch_xml)
    monkeypatch.setattr(game_scraper, "fetch_private_collection_entry", fake_entry)
    monkeypatch.setattr(game_scraper, "stored_ids", fake_stored)
    monkeypatch.setattr(game_scraper, "_persist_games", fake_persist)
    monkeypatch.setattr(game_scraper, "AsyncSessionLocal", _Session)
    monkeypatch.setattr(game_scraper, "PRIVATE_PAUSE_SECONDS", 0)
    asyncio.run(game_scraper.sync_collection_items("qubus", [10]))
    return persisted[10]


def test_game_unknown_private_entry_keeps_stored_statuses(monkeypatch):
    game = _run_game(monkeypatch, None, in_db={10})

    assert not set(game_scraper.STATUS_COLUMNS) & set(game)
    assert game["title"] == "Gra"


def test_game_unknown_private_entry_new_game_uses_xml(monkeypatch):
    game = _run_game(monkeypatch, None, in_db=set())

    assert game["status_preordered"] is True


def test_game_private_owned_still_wins(monkeypatch):
    game = _run_game(monkeypatch, OWNED, in_db={10})

    assert game["status_owned"] is True and game["status_preordered"] is False


# --- 013: dane zakupu, wersja, szczegóły jak w grach -----------------------------------

PURCHASE_ENTRY = {
    "collid": "5", "status": {"own": True}, "wishlistpriority": 3, "versionid": "777",
    "pricepaid": 49.0, "pp_currency": "EUR", "quantity": 1, "acquisitiondate": "2026-12-01",
    "acquiredfrom": "Sklep", "privatecomment": "prezent",
}

THING_WITH_VERSION = """<items>
  <item type="boardgameaccessory" id="10">
    <name type="primary" value="Insert"/>
    <description>Opis</description>
    <link type="boardgamedesigner" id="2" value="Projektant"/>
    <link type="boardgameartist" id="3" value="Grafik"/>
    <link type="boardgamepublisher" id="1" value="Folded Space"/>
    <versions>
      <item type="boardgameaccessoryversion" id="777">
        <name type="primary" value="English edition"/>
        <link type="language" id="2184" value="English"/>
      </item>
    </versions>
  </item>
</items>"""


def test_sync_items_saves_purchase_version_and_details(monkeypatch):
    result, persisted = _run(monkeypatch, {10: PURCHASE_ENTRY}, [10], in_db={10}, thing=THING_WITH_VERSION)
    item = persisted["data"][10]
    assert item["purchase_price_paid"] == 49.0 and item["purchase_currency"] == "EUR"
    assert item["purchase_acquired_from"] == "Sklep" and item["purchase_private_comment"] == "prezent"
    assert item["wishlist_priority"] == 3
    assert item["version_name"] == "English edition" and item["version_languages"] == "English"
    assert item["designers"] == ["Projektant"] and item["artists"] == ["Grafik"]
    assert item["publishers"] == ["Folded Space"] and item["publisher"] == "Folded Space"
    assert item["details_fetched_at"] is not None
    print("\nprzykładowe akcesorium (sync_items, 013):", {
        k: v for k, v in result["accessories"][0].items() if not k.startswith("_")
    })


def test_sync_items_unknown_private_entry_keeps_purchase_and_retries(monkeypatch):
    _result, persisted = _run(monkeypatch, {10: None}, [10], in_db={10})
    item = persisted["data"][10]
    assert "last_modified" not in item                  # pełny sync ponowi dane prywatne
    assert not [k for k in item if k.startswith("purchase_")]


# --- Pełny sync akcesoriów: etap danych prywatnych z ponowieniem 007 ---------------------

FULL_XML = """<items totalitems="2">
  <item objecttype="thing" objectid="1" subtype="boardgameaccessory" collid="1">
    <name>Koszulki</name><thumbnail>https://img/t1.jpg</thumbnail>
    <status own="1" prevowned="0" fortrade="0" want="0" wanttoplay="0" wanttobuy="0"
            wishlist="0" preordered="0" lastmodified="2026-12-10 10:00:00"/>
    <version><item type="boardgameaccessoryversion" id="9">
      <name type="primary" value="Polish edition"/><link type="language" id="1" value="Polish"/>
    </item></version>
  </item>
  <item objecttype="thing" objectid="2" subtype="boardgameaccessory" collid="2">
    <name>Insert</name>
    <status own="1" prevowned="0" fortrade="0" want="0" wanttoplay="0" wanttobuy="0"
            wishlist="0" preordered="0" lastmodified="2026-12-10 10:00:00"/>
  </item>
</items>"""


def _run_full(monkeypatch, known, private):
    persisted = {}

    async def fake_fetch_xml(_client, url):
        return ET.fromstring(FULL_XML if "/collection" in url else THING_WITH_VERSION)

    async def fake_known():
        return known

    async def fake_private(_client, _auth, bgg_id):
        return private.get(bgg_id)

    async def fake_persist(data, collection_ids, hash_cache):
        persisted["data"] = {d["bgg_id"]: d for d in data}
        persisted["collection_ids"] = collection_ids
        return 0, 0, 0, 0, [], [], [], []

    async def no_cache():
        return None

    async def no_message(*_a, **_k):
        return True

    monkeypatch.setattr(scraper, "_make_client", _Client)
    monkeypatch.setattr(scraper, "BGGAuthSessionManager", lambda: None)
    monkeypatch.setattr(scraper, "fetch_xml", fake_fetch_xml)
    monkeypatch.setattr(scraper, "_load_known_accessories", fake_known)
    monkeypatch.setattr(scraper, "fetch_private_collection_item", fake_private)
    monkeypatch.setattr(scraper, "_persist_accessories", fake_persist)
    monkeypatch.setattr(scraper, "build_hash_cache", no_cache)
    monkeypatch.setattr(scraper, "send_scrape_message", no_message)
    monkeypatch.setattr(scraper, "PRIVATE_PAUSE_SECONDS", 0)
    monkeypatch.setattr(scraper, "ACCESSORY_THING_PAUSE_SECONDS", 0)
    asyncio.run(scraper.fetch_bgg_accessories("qubus"))
    return persisted


def test_full_sync_private_data_and_retry(monkeypatch):
    # Stan po jednorazowym uzupełnieniu: pusta data zmiany, bez szczegółów.
    known = {
        1: {"last_modified": None, "details_fetched_at": None},
        2: {"last_modified": None, "details_fetched_at": None},
    }
    persisted = _run_full(monkeypatch, known, {1: {"purchase_price_paid": 30.0}, 2: None})

    first, second = persisted["data"][1], persisted["data"][2]
    assert first["purchase_price_paid"] == 30.0
    assert first["last_modified"] == "2026-12-10 10:00:00"
    assert first["thumbnail"] == "https://img/t1.jpg"
    assert first["version_name"] == "Polish edition" and first["version_languages"] == "Polish"
    assert "last_modified" not in second                # błąd → ponowienie w następnym przebiegu
    assert not [k for k in second if k.startswith("purchase_")]
    assert persisted["collection_ids"] == {1, 2}       # pełny sync (z bezpiecznikiem) jak dotąd


def test_full_sync_unchanged_fetches_nothing(monkeypatch):
    known = {
        1: {"last_modified": "2026-12-10 10:00:00", "details_fetched_at": datetime.utcnow()},
        2: {"last_modified": "2026-12-10 10:00:00", "details_fetched_at": datetime.utcnow()},
    }

    persisted = _run_full(monkeypatch, known, {})
    first = persisted["data"][1]
    assert "description" not in first and "details_fetched_at" not in first   # szczegóły zostają w bazie
    assert not [k for k in first if k.startswith("purchase_")]


# --- Migracja kolumn + jednorazowe uzupełnienie ---------------------------------------

class _Conn:
    def __init__(self, has_purchase_columns):
        self.has = has_purchase_columns
        self.sql = []

    async def execute(self, statement):
        self.sql.append(str(statement))
        has = self.has

        class _Result:
            def first(self):
                return (1,) if has else None
        return _Result()


def test_migration_backfills_once():
    from app.tasks import bgg_accessory as tasks

    fresh = _Conn(has_purchase_columns=False)
    assert asyncio.run(tasks.migrate_accessory_columns(fresh)) is True
    assert any("SET last_modified = NULL" in s for s in fresh.sql)

    again = _Conn(has_purchase_columns=True)
    assert asyncio.run(tasks.migrate_accessory_columns(again)) is False
    assert not any("UPDATE" in s for s in again.sql)
    assert sum("ADD COLUMN IF NOT EXISTS" in s for s in again.sql) == len(tasks._ADD_COLUMNS_SQL)
