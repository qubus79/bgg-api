"""Akcesoria: szczegóły i dane prywatne wg tej samej reguły co gry,
szczegóły paczkami po 20 zamiast jednego zapytania na akcesorium."""

import xml.etree.ElementTree as ET
from datetime import datetime, timedelta

from app.scraper.bgg_accessory import (
    THING_BATCH_SIZE,
    chunks,
    parse_thing_batch,
    plan_accessory_fetches,
)

NOW = datetime(2026, 12, 18, 12, 0)


def test_plan_matches_games_rule():
    fresh, old = NOW - timedelta(days=1), NOW - timedelta(days=40)
    basics = {
        "1": {"last_modified": "2026-09-01 10:00:00"},   # bez zmian, świeże szczegóły
        "2": {"last_modified": "2026-09-02 10:00:00"},   # zmienione w BGG
        "3": {"last_modified": "2026-09-03 10:00:00"},   # nowe
        "4": {"last_modified": "2026-09-04 10:00:00"},   # szczegóły starsze niż 30 dni
        "5": {"last_modified": "2026-09-05 10:00:00"},   # uzupełnienie: pusta data i brak szczegółów
    }
    known = {
        1: {"last_modified": "2026-09-01 10:00:00", "details_fetched_at": fresh},
        2: {"last_modified": "2026-08-01 10:00:00", "details_fetched_at": fresh},
        4: {"last_modified": "2026-09-04 10:00:00", "details_fetched_at": old},
        5: {"last_modified": None, "details_fetched_at": None},
    }
    details, private = plan_accessory_fetches(basics, known, NOW)
    assert details == ["3", "4", "5"]
    assert private == ["2", "3", "5"]


def test_chunks_of_twenty():
    ids = [str(i) for i in range(45)]
    batches = chunks(ids)
    assert [len(b) for b in batches] == [THING_BATCH_SIZE, THING_BATCH_SIZE, 5]
    assert sum(batches, []) == ids


def test_parse_thing_batch_reads_every_item():
    root = ET.fromstring(
        """<items>
          <item type="boardgameaccessory" id="11">
            <description>Sleeves for cards</description>
            <link type="boardgamepublisher" id="1" value="Mayday Games"/>
            <link type="boardgamepublisher" id="2" value="Other"/>
          </item>
          <item type="boardgameaccessory" id="12">
            <description>Insert</description>
          </item>
        </items>"""
    )
    parsed = parse_thing_batch(root)
    assert parsed["11"] == {
        "description": "Sleeves for cards",
        "publisher": "Mayday Games, Other",
        "designers": [],
        "artists": [],
        "publishers": ["Mayday Games", "Other"],
    }
    assert parsed["12"]["description"] == "Insert" and parsed["12"]["publishers"] == []
