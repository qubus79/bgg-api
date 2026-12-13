# app/scraper/bgg_hotness.py

import importlib.util
import os
import random
import asyncio
import httpx
import xml.etree.ElementTree as ET
from datetime import datetime
from typing import List, Dict, Any, Optional, Tuple

from app.database import AsyncSessionLocal  # pomocnicze, jeżeli kiedyś zapiszesz dane do DB
from app.models.bgg_hotness import BGGHotGame, BGGHotPerson
from sqlalchemy import select  # nadal dostępne dla ewentualnych zapytań
from app.utils.convert import to_float, to_int
from app.utils.logging import log_info, log_success, log_error, log_warning
from app.utils.telegram_notify import send_scrape_message


# =============================================================================
# CONFIGURATION
# =============================================================================

BGG_XML_BASE = "https://boardgamegeek.com/xmlapi2"
HOT_GAMES_URL = f"{BGG_XML_BASE}/hot?type=boardgame"
HOT_PERSONS_URL = f"{BGG_XML_BASE}/hot?type=boardgameperson"
THING_URL_TMPL = f"{BGG_XML_BASE}/thing?id={{bgg_id}}&stats=1"

BGG_API_TOKEN = os.getenv("BGG_API_TOKEN")
USER_AGENT = os.getenv("BGG_USER_AGENT", "BoardGamesApp-bgg-api/1.0")
HOTNESS_DETAIL_CONCURRENCY = int(os.getenv("BGG_HOTNESS_DETAIL_CONCURRENCY", "1"))
HOTNESS_DETAIL_PAUSE_SECONDS = float(os.getenv("BGG_HOTNESS_DETAIL_PAUSE_SECONDS", "1.5"))
BGG_REQUEST_PAUSE_SECONDS = float(os.getenv("BGG_REQUEST_PAUSE_SECONDS", "0.8"))
BGG_REQUEST_JITTER_SECONDS = float(os.getenv("BGG_REQUEST_JITTER_SECONDS", "0.2"))
BGG_REQUEST_BACKOFF_FACTOR = float(os.getenv("BGG_REQUEST_BACKOFF_FACTOR", "1.5"))


# =============================================================================
# HTTP HELPERS
# =============================================================================

def _default_headers() -> Dict[str, str]:
    headers = {"User-Agent": USER_AGENT}
    if BGG_API_TOKEN:
        headers["Authorization"] = f"Bearer {BGG_API_TOKEN}"
    return headers


def _make_client() -> httpx.AsyncClient:
    http2_flag = os.getenv("HTTP2", "1") == "1"

    return httpx.AsyncClient(
        headers=_default_headers(),
        follow_redirects=True,
        http2=http2_flag,
        timeout=httpx.Timeout(30.0),
    )


# =============================================================================
# RETRY / BACKOFF HANDLING
# =============================================================================

async def fetch_xml(client: httpx.AsyncClient, url: str) -> ET.Element:
    log_info(f"➡️ Fetching XML from: {url}")

    base_delay = 1.0
    max_attempts = 12
    last_exc: Exception | None = None

    for attempt in range(1, max_attempts + 1):
        try:
            resp = await client.get(url)

            if resp.status_code == 200:
                root = ET.fromstring(resp.text)
                await asyncio.sleep(BGG_REQUEST_PAUSE_SECONDS + random.uniform(0, BGG_REQUEST_JITTER_SECONDS))
                return root

            if resp.status_code == 202:
                delay = float(resp.headers.get("Retry-After", base_delay * (BGG_REQUEST_BACKOFF_FACTOR ** (attempt - 1))))
                log_warning(f"⏳ 202 Accepted — czekam {delay:.1f}s (attempt {attempt}/{max_attempts})")
                await asyncio.sleep(delay)
                continue

            if resp.status_code == 429:
                delay = base_delay * (BGG_REQUEST_BACKOFF_FACTOR ** (attempt - 1))
                jitter = random.uniform(0, BGG_REQUEST_JITTER_SECONDS)
                log_warning(f"🚦 429 Too Many Requests — retry za {delay + jitter:.1f}s (attempt {attempt}/{max_attempts})")
                await asyncio.sleep(delay + jitter)
                continue

            if resp.status_code in (500, 502, 503, 504):
                delay = base_delay * (BGG_REQUEST_BACKOFF_FACTOR ** (attempt - 1))
                log_warning(f"🛠 {resp.status_code} — retry za {delay:.1f}s (attempt {attempt}/{max_attempts})")
                await asyncio.sleep(delay)
                continue

            if resp.status_code in (401, 403):
                raise RuntimeError(
                    f"BGG auth error {resp.status_code}. Sprawdź BGG_API_TOKEN i zatwierdzenie aplikacji."
                )

            resp.raise_for_status()
        except Exception as exc:
            last_exc = exc
            delay = base_delay * attempt
            log_warning(f"⚠️ {type(exc).__name__}: {exc} — retry za {delay:.1f}s (attempt {attempt}/{max_attempts})")
            await asyncio.sleep(delay)

    if last_exc:
        raise last_exc
    raise RuntimeError("Niepowodzenie pobierania z BGG bez konkretnego wyjątku.")


# =============================================================================
# PARSING HELPERS
# =============================================================================

def _link_values(item: ET.Element, link_type: str) -> List[str]:
    values: List[str] = []
    for link in item.findall("link"):
        if link.get("type") == link_type:
            value = link.get("value")
            if value:
                values.append(value)
    return values


def _child_attrib(element: Optional[ET.Element], path: str, attr: str = "value") -> Optional[str]:
    if element is None:
        return None
    child = element.find(path)
    if child is None:
        return None
    return child.attrib.get(attr)


def _child_text(element: Optional[ET.Element], path: str) -> Optional[str]:
    if element is None:
        return None
    child = element.find(path)
    if child is None or child.text is None:
        return None
    return child.text.strip()


# =============================================================================
# HOTNESS GAMES
# =============================================================================

def extract_hot_game(item: ET.Element) -> Dict[str, Any]:
    return {
        "bgg_id": to_int(item.get("id")),
        "rank": to_int(item.get("rank")),
        "name": _child_attrib(item, "name") or "",
        "year_published": to_int(_child_attrib(item, "yearpublished")),
        "bgg_url": f"https://boardgamegeek.com/boardgame/{item.get('id')}",
        "last_modified": datetime.utcnow(),
    }


def extract_hot_game_details(item: ET.Element) -> Dict[str, Any]:
    stats_el = item.find("statistics/ratings")
    average_weight = to_float(_child_attrib(stats_el, "averageweight")) if stats_el is not None else None
    bgg_rating = to_float(_child_attrib(stats_el, "average")) if stats_el is not None else None

    name = None
    for name_el in item.findall("name"):
        if name_el.get("type") == "primary":
            name = name_el.get("value")
            break

    return {
        "original_title": name,
        "description": item.findtext("description"),
        "image": _child_text(item, "image"),
        "mechanics": _link_values(item, "boardgamemechanic"),
        "designers": _link_values(item, "boardgamedesigner"),
        "artists": _link_values(item, "boardgameartist"),
        "min_players": to_int(_child_attrib(item, "minplayers")),
        "max_players": to_int(_child_attrib(item, "maxplayers")),
        "min_playtime": to_int(_child_attrib(item, "minplaytime")),
        "max_playtime": to_int(_child_attrib(item, "maxplaytime")),
        "play_time": to_int(_child_attrib(item, "playingtime")),
        "min_age": to_int(_child_attrib(item, "minage")),
        "type": item.get("type"),
        "weight": average_weight,
        "bgg_rating": bgg_rating,
    }


def hotness_failed(total: int, detail_errors: int = 0) -> bool:
    """Czy pobranie hotness jest porażką: pusta lista albo szczegóły żadnej gry.

    Wtedy tabela w bazie zostaje nietknięta — „wyczyść i wstaw" na takich
    danych skasowałoby dobry ranking z poprzedniego przebiegu.
    """
    return total == 0 or detail_errors >= total


async def _build_hot_game_payload(
    client: httpx.AsyncClient,
    sem: asyncio.Semaphore,
    idx: int,
    total: int,
    base_game: Dict[str, Any],
) -> Tuple[Dict[str, Any], bool]:
    """Gra uzupełniona o szczegóły i czy pobranie szczegółów się udało."""
    bgg_id = base_game["bgg_id"]
    ok = True
    detail_url = THING_URL_TMPL.format(bgg_id=bgg_id)
    async with sem:
        log_info(f"[{idx}/{total}] 🔥 {base_game.get('name')} (rank {base_game.get('rank')})")
        try:
            detail_root = await fetch_xml(client, detail_url)
            detail_item = detail_root.find("item")
            if detail_item is not None:
                base_game.update(extract_hot_game_details(detail_item))
        except Exception as exc:
            ok = False
            log_warning(f"⚠️ Szczegóły gry {bgg_id} nie zostały pobrane: {exc}")

    await asyncio.sleep(HOTNESS_DETAIL_PAUSE_SECONDS)
    return base_game, ok


async def fetch_bgg_hotness_games(ctx=None) -> Tuple[List[Dict[str, Any]], int]:
    """Lista hot games i liczba gier, dla których szczegóły się nie pobrały."""
    if ctx is None:
        from app import jobs
        ctx = jobs.NULL_CTX

    start_time = datetime.utcnow()
    log_info("🎲 Rozpoczynam pobieranie Hotness Games z BGG")
    try:
        async with _make_client() as client:
            ctx.set_stage("fetch_remote", detail="lista hot games", index=1, count=3)
            root = await fetch_xml(client, HOT_GAMES_URL)
            items = root.findall("item")
            base_games = [extract_hot_game(item) for item in items]
            sem = asyncio.Semaphore(HOTNESS_DETAIL_CONCURRENCY)

            # Szczegóły pobierane sekwencyjnie (HOTNESS_DETAIL_CONCURRENCY=1,
            # pauza ~1,5 s na grę) — to tutaj mija większość czasu, więc
            # raportujemy każdą grę osobno.
            ctx.set_stage("fetch_details", total=len(base_games), unit="games", index=2, count=3)

            async def _tracked(idx: int, game: Dict[str, Any]) -> Tuple[Dict[str, Any], bool]:
                result, ok = await _build_hot_game_payload(client, sem, idx, len(base_games), game)
                ctx.bump()
                ctx.set_detail(str(result.get("name") or result.get("title") or ""))
                return result, ok

            tasks = [
                _tracked(idx, game)
                for idx, game in enumerate(base_games, start=1)
            ]

            outcomes = await asyncio.gather(*tasks)
            games = [game for game, _ok in outcomes]
            detail_errors = sum(1 for _game, ok in outcomes if not ok)
            ctx.set_counters(errors=detail_errors)
            log_success(f"🎲 Zakończono przetwarzanie {len(games)} hotness gier")
            top_games: List[str] = [str(game.get("name") or game.get("title") or "Untitled") for game in games[:10]]
            top_game_note = None
            if games:
                head_game = games[0]
                head_title = head_game.get("name") or head_game.get("title") or "Untitled"
                head_rank = head_game.get("rank")
                rank_text = f"rank {head_rank}" if head_rank is not None else "rank unknown"
                top_game_note = f"🏅 {head_title} utrzymuje pozycję ({rank_text})"
            details = {"Top games": top_games}
            stats = {"Hot games": len(games)}
            if detail_errors:
                stats["Details not fetched"] = detail_errors
            # Błąd szczegółów jednej gry nie przerywa reszty. Gdy padły
            # WSZYSTKIE albo BGG oddało pustą listę, to porażka zadania — ta
            # wiadomość jest wtedy jedyną o awarii, więc ma nagłówek porażki.
            all_failed = hotness_failed(len(games), detail_errors)
            end_time = datetime.utcnow()
            await send_scrape_message(
                "BGG hotness games",
                "⚠️ FAILED" if all_failed else "✅ SUCCESS",
                start_time,
                end_time,
                stats,
                details,
                notes=top_game_note,
                severity="error" if all_failed else "success",
            )
            return games, detail_errors
    # Błąd musi POLECIEĆ dalej, a nie skończyć się pustą listą: `update_hot_games`
    # kasuje tabelę przed zapisem, więc zwrócenie [] przy awarii BGG czyściło dane
    # i zapisywało zadanie jako udane.
    except (httpx.HTTPError, ET.ParseError) as exc:
        log_error(f"❌ Błąd podczas pobierania hotness gier: {exc}")
        raise
    except Exception as exc:
        log_error(f"❌ Nieoczekiwany błąd przy hotness games: {exc}")
        raise


# =============================================================================
# HOTNESS PERSONS
# =============================================================================

def extract_hot_person(item: ET.Element) -> Dict[str, Any]:
    return {
        "bgg_id": to_int(item.get("id")),
        "rank": to_int(item.get("rank")),
        "name": _child_attrib(item, "name") or "",
        "image": _child_attrib(item, "thumbnail"),
        "bgg_url": f"https://boardgamegeek.com/boardgamedesigner/{item.get('id')}",
        "last_modified": datetime.utcnow(),
    }


async def fetch_bgg_hotness_persons(ctx=None) -> List[Dict[str, Any]]:
    if ctx is None:
        from app import jobs
        ctx = jobs.NULL_CTX

    start_time = datetime.utcnow()
    log_info("👤 Rozpoczynam pobieranie Hotness Persons z BGG")
    try:
        async with _make_client() as client:
            # Osoby to jedno zapytanie XML (bez szczegółów per osoba),
            # więc etap jest krótki i raportujemy tylko jego zakończenie.
            ctx.set_stage("fetch_remote", detail="lista hot persons", index=1, count=2)
            root = await fetch_xml(client, HOT_PERSONS_URL)
            items = root.findall("item")
            persons = [extract_hot_person(item) for item in items]
            ctx.set_progress(len(persons), total=len(persons))
            log_success(f"👤 Zakończono przetwarzanie {len(persons)} hotness osób")
            top_persons: List[str] = [str(person.get("name") or "Unknown") for person in persons[:10]]
            top_person_note = None
            if persons:
                head_person = persons[0]
                head_name = head_person.get("name") or "Unknown"
                head_rank = head_person.get("rank")
                rank_text = f"rank {head_rank}" if head_rank is not None else "rank unknown"
                top_person_note = f"🏅 {head_name} prowadzi w rankingu ({rank_text})"
            details = {"Top persons": top_persons}
            stats = {"Hot persons": len(persons)}
            # Pusta lista to awaria źródła (BGG zawsze ma ranking), nie brak osób.
            failed = hotness_failed(len(persons))
            end_time = datetime.utcnow()
            await send_scrape_message(
                "BGG hotness persons",
                "⚠️ FAILED" if failed else "✅ SUCCESS",
                start_time,
                end_time,
                stats,
                details,
                notes=top_person_note,
                severity="error" if failed else "success",
            )
            return persons
    # Błąd musi POLECIEĆ dalej, a nie skończyć się pustą listą: `update_hot_persons`
    # kasuje tabelę przed zapisem, więc zwrócenie [] przy awarii BGG czyściło dane
    # i zapisywało zadanie jako udane.
    except (httpx.HTTPError, ET.ParseError) as exc:
        log_error(f"❌ Błąd podczas pobierania hotness osób: {exc}")
        raise
    except Exception as exc:
        log_error(f"❌ Nieoczekiwany błąd przy hotness persons: {exc}")
        raise
