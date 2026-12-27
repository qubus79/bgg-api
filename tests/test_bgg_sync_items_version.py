"""032: `sync_items` — wydanie tylko ze świeżego źródła i pozycje bez statusu.

Te same przypadki dla gier i akcesoriów. Bez sieci i bazy: BGG, prywatne API
i zapis są podmienione. Publiczne XML ma zawsze stare wydanie („Old edition").
"""

import asyncio
import xml.etree.ElementTree as ET
from datetime import datetime

import pytest

from app.scraper import bgg_accessory, bgg_game

MODIFIED = "2026-12-01 10:00:00"
COLLECTION = f"""<items totalitems="1">
  <item objecttype="thing" objectid="10" collid="5">
    <name>Pozycja</name><numplays>0</numplays>
    <status own="0" prevowned="0" fortrade="0" want="0" wanttoplay="0" wanttobuy="0"
            wishlist="0" preordered="0" lastmodified="{MODIFIED}"/>
    <version><item id="111">
      <name type="primary" value="Old edition"/><link type="language" id="1" value="German"/>
    </item></version>
  </item>
</items>"""
# To samo XML, ale ze starym statusem — ma przegrać z prywatnym wpisem.
STALE_STATUS = COLLECTION.replace('own="0"', 'own="1"')
EMPTY_COLLECTION = '<items totalitems="0"></items>'

THING = """<items>
  <item type="boardgameaccessory" id="10">
    <name type="primary" value="Pozycja"/>
    <versions><item id="777">
      <name type="primary" value="New edition"/><link type="language" id="2" value="Polish"/>
    </item></versions>
  </item>
</items>"""
NO_THING = "<items></items>"

OLD = ("Old edition", "German")
NEW = ("New edition", "Polish")
CLEARED = (None, None)

KINDS = [pytest.param(bgg_game, id="gry"), pytest.param(bgg_accessory, id="akcesoria")]


def _entry(**fields):
    return {"collid": "5", "status": {"own": True}, **fields}


class _Client:
    """Klient HTTP; `payload` — odpowiedź prywatnego API kolekcji."""

    payload = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def get(self, _url):
        class _Response:
            status_code = 200

            def json(self):
                return _Client.payload
        return _Response()


class _Auth:
    async def ensure_session(self, _client):
        return None


class _Session:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def execute(self, *_args, **_kwargs):
        class _Result:
            def scalars(self):
                return self

            def all(self):
                return []
        return _Result()


def _patch(monkeypatch, module, collection, thing):
    """Podmienia BGG i zapis; zwraca słownik z tym, co poszło do zapisu."""
    persisted = {}

    async def fake_fetch_xml(_client, url, on_wait=None):
        return ET.fromstring(collection if "/collection" in url else thing)

    async def persist_games(data, collection_ids=None):
        persisted.update(rows={d["bgg_id"]: d for d in data}, collection_ids=collection_ids)
        return 0, 0, 0, [], [], []

    async def persist_accessories(data, collection_ids, _hash_cache):
        persisted.update(rows={d["bgg_id"]: d for d in data}, collection_ids=collection_ids)
        return 0, 0, 0, 0, [], [], [], []

    async def nothing(*_args, **_kwargs):
        return None

    monkeypatch.setattr(module, "_make_client", _Client)
    monkeypatch.setattr(module, "BGGAuthSessionManager", _Auth)
    monkeypatch.setattr(module, "fetch_xml", fake_fetch_xml)
    monkeypatch.setattr(module, "AsyncSessionLocal", _Session)
    monkeypatch.setattr(module, "PRIVATE_PAUSE_SECONDS", 0)
    monkeypatch.setattr(module, "send_scrape_message", nothing)
    if module is bgg_game:
        monkeypatch.setattr(module, "_persist_games", persist_games)
    else:
        monkeypatch.setattr(module, "_persist_accessories", persist_accessories)
        monkeypatch.setattr(module, "build_hash_cache", nothing)
    return persisted


def _sync_items(monkeypatch, module, payload, in_db, collection=COLLECTION, thing=THING):
    """`payload` — surowa odpowiedź prywatnego API (parsuje ją prawdziwy kod)."""
    persisted = _patch(monkeypatch, module, collection, thing)

    async def fake_stored(_model, ids):
        return set(ids) if in_db else set()

    monkeypatch.setattr(module, "stored_ids", fake_stored)
    monkeypatch.setattr(_Client, "payload", payload)
    sync = bgg_game.sync_collection_items if module is bgg_game else bgg_accessory.sync_accessory_items
    result = asyncio.run(sync("qubus", [10]))
    return result, persisted


# Prywatne API bez listy `items` = nie da się sprawdzić (wpis None).
FAILED = {"error": "x"}

UNRESOLVED = [
    pytest.param(FAILED, THING, id="brak-prywatnego-wpisu"),
    pytest.param({"items": [_entry(versionid="999")]}, THING, id="versionid-spoza-thing"),
    pytest.param({"items": [_entry(versionid="777")]}, NO_THING, id="brak-thing"),
]


# --- Punkt 1: pozycja w bazie, wydania nie da się ustalić -----------------------------

@pytest.mark.parametrize("module", KINDS)
@pytest.mark.parametrize("payload, thing", UNRESOLVED)
def test_unresolved_version_keeps_stored(monkeypatch, module, payload, thing):
    _result, persisted = _sync_items(monkeypatch, module, payload, in_db=True, thing=thing)
    row = persisted["rows"][10]
    assert "version_name" not in row and "version_languages" not in row
    assert row["num_plays"] == 0                        # reszta danych z XML jak dotąd


# --- Punkt 2: nowa pozycja bierze XML -------------------------------------------------

@pytest.mark.parametrize("module", KINDS)
@pytest.mark.parametrize("payload, thing", UNRESOLVED)
def test_unresolved_version_of_new_item_uses_xml(monkeypatch, module, payload, thing):
    _result, persisted = _sync_items(monkeypatch, module, payload, in_db=False, thing=thing)
    row = persisted["rows"][10]
    assert (row["version_name"], row["version_languages"]) == OLD


# --- Punkt 3: odznaczone wydanie; świeże wydanie wygrywa ---------------------------------

@pytest.mark.parametrize("module", KINDS)
@pytest.mark.parametrize("in_db", [True, False])
@pytest.mark.parametrize("thing", [THING, NO_THING], ids=["thing", "brak-thing"])
@pytest.mark.parametrize("version", [{"versionid": 0}, {"versionid": "0"}, {"versionid": ""}, {"versionid": None}, {}])
def test_unset_version_clears_both_fields(monkeypatch, module, in_db, thing, version):
    payload = {"items": [_entry(**version)]}
    _result, persisted = _sync_items(monkeypatch, module, payload, in_db=in_db, thing=thing)
    row = persisted["rows"][10]
    assert (row["version_name"], row["version_languages"]) == CLEARED


@pytest.mark.parametrize("module", KINDS)
def test_resolved_version_wins_over_stale_xml(monkeypatch, module):
    payload = {"items": [_entry(versionid="777")]}
    _result, persisted = _sync_items(monkeypatch, module, payload, in_db=True)
    row = persisted["rows"][10]
    assert (row["version_name"], row["version_languages"]) == NEW


# --- Pozycja w kolekcji bez żadnego statusu (dla 033) --------------------------------------

NO_STATUS = [
    pytest.param({}, id="pusty-slownik"),
    pytest.param([], id="pusta-lista"),
    pytest.param({"own": False, "wishlist": False, "preordered": False}, id="same-false"),
]


def _assert_all_statuses_false(module, row):
    flags = [column for column in module.STATUS_COLUMNS if not column.endswith("wishlist_priority")]
    assert flags and all(row[column] is False for column in flags)


@pytest.mark.parametrize("module", KINDS)
@pytest.mark.parametrize("status", NO_STATUS)
@pytest.mark.parametrize("collection", [STALE_STATUS, EMPTY_COLLECTION], ids=["stare-xml", "brak-w-xml"])
def test_item_without_status_is_in_collection(monkeypatch, module, status, collection):
    payload = {"items": [{"collid": "5", "status": status}]}
    result, persisted = _sync_items(monkeypatch, module, payload, in_db=True, collection=collection)
    assert result["skipped_removals"] == [] and result["removed"] == []
    _assert_all_statuses_false(module, persisted["rows"][10])


@pytest.mark.parametrize("module", KINDS)
@pytest.mark.parametrize("known", [True, False], ids=["w-bazie", "nowa"])
@pytest.mark.parametrize("status", NO_STATUS)
def test_full_sync_keeps_item_without_status(monkeypatch, module, known, status):
    persisted = _patch(monkeypatch, module, COLLECTION, NO_THING)
    rows = {10: {"last_modified": "2026-11-01 10:00:00", "details_fetched_at": datetime.utcnow()}} if known else {}

    async def fake_known():
        return rows

    monkeypatch.setattr(module, "_load_known_games" if module is bgg_game else "_load_known_accessories", fake_known)
    monkeypatch.setattr(_Client, "payload", {"items": [{"collid": "5", "status": status}]})
    sync = bgg_game.fetch_bgg_collection if module is bgg_game else bgg_accessory.fetch_bgg_accessories
    asyncio.run(sync("qubus"))

    assert persisted["collection_ids"] == {10}          # pełny sync jej nie usunie
    _assert_all_statuses_false(module, persisted["rows"][10])
    assert persisted["rows"][10]["last_modified"] == MODIFIED
