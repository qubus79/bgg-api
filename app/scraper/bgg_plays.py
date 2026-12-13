import os
import asyncio
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple, cast

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import AsyncSessionLocal
from app.models.bgg_game import BGGGame
from app.models.bgg_plays import BGGPlay
from app.services.bgg.auth_session import BGGAuthSessionManager
from app.utils.bgg_hash_cache import BGGHashCache, build_hash_cache, compute_payload_hash
from app.utils.logging import log_info, log_success
from app.utils.convert import to_bool, to_int
from app.utils.telegram_notify import send_scrape_message

USER_AGENT = os.getenv("USER_AGENT", "bgg-api/1.0 (+https://railway.app)")
BGG_PLAYS_URL = "https://boardgamegeek.com/geekplay.php"


# =============================================================================
# CONFIGURATION
# =============================================================================

# BGG can rate-limit; keep it gentle
DEFAULT_DELAY_SECONDS = float(os.getenv("BGG_PLAYS_DELAY_SECONDS", "1.2"))
DEFAULT_SHOWCOUNT = int(os.getenv("BGG_PLAYS_SHOWCOUNT", "600"))
PLAY_CONCURRENCY = int(os.getenv("BGG_PLAYS_CONCURRENCY", "1"))

# Gry, którym BGG liczy zero rozgrywek, pomijamy zamiast pytać o nie serwis.
# `num_plays` to licznik samego BGG, spisywany przy każdym syncu kolekcji (co
# 3 h), więc „zero" znaczy „na pewno nie ma czego pobierać" — odpowiedź i tak
# byłaby pusta, a kosztuje zapytanie plus pauzę.
#
# Cena: rozgrywka dopisana do gry dotąd niegranej wchodzi dopiero po najbliższym
# syncu kolekcji, czyli najwyżej 3 h później niż dotąd. Wyłącza się ustawieniem
# BGG_PLAYS_SKIP_UNPLAYED=0.
SKIP_UNPLAYED = os.getenv("BGG_PLAYS_SKIP_UNPLAYED", "1") not in ("0", "false", "False")


# =============================================================================
# HTTP HELPERS
# =============================================================================

def _default_headers() -> Dict[str, str]:
    return {
        "User-Agent": USER_AGENT,
        "Accept": "application/json, text/plain, */*",
    }


def _make_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        headers=_default_headers(),
        follow_redirects=True,
        http2=True,
        timeout=httpx.Timeout(30.0),
    )


# =============================================================================
# COMMENT HELPERS
# =============================================================================

def _extract_comments(play: Dict[str, Any]) -> tuple[Optional[str], Optional[str]]:
    c = play.get("comments")
    if isinstance(c, dict):
        return c.get("value"), c.get("rendered")
    if isinstance(c, str):
        return c, c
    return None, None


# =============================================================================
# PLAYS FETCHING HELPERS
# =============================================================================

async def fetch_bgg_plays_page(
    client: httpx.AsyncClient,
    auth: BGGAuthSessionManager,
    bgg_id: int,
    page_id: int,
    showcount: int = DEFAULT_SHOWCOUNT,
) -> Dict[str, Any]:
    """
    Fetch a single plays JSON page for a given game (objectid).
    Requires authenticated cookies.
    """
    await auth.ensure_session(client)

    params = {
        "action": "getplays",
        "ajax": "1",
        "currentUser": "true",
        "objectid": str(bgg_id),
        "objecttype": "thing",
        "pageID": str(page_id),
        "showcount": str(showcount),
    }

    resp = await client.get(BGG_PLAYS_URL, params=params)
    resp.raise_for_status()
    return resp.json()


# =============================================================================
# PLAYS TRANSFORMATION HELPERS
# =============================================================================

def _play_to_model_data(play: Dict[str, Any]) -> Dict[str, Any]:
    comments_value, comments_rendered = _extract_comments(play)

    data: Dict[str, Any] = {
        "play_id": to_int(play.get("playid")),
        "user_id": to_int(play.get("userid")),
        "object_type": play.get("objecttype"),
        "object_id": to_int(play.get("objectid")),
        "tstamp": play.get("tstamp"),
        "play_date": play.get("playdate"),
        "quantity": to_int(play.get("quantity")),
        "length": to_int(play.get("length")),
        "location": play.get("location"),
        "num_players": to_int(play.get("numplayers")),
        "length_ms": to_int(play.get("length_ms")),
        "comments_value": comments_value,
        "comments_rendered": comments_rendered,
        "incomplete": to_bool(play.get("incomplete")),
        "now_in_stats": to_bool(play.get("nowinstats")),
        "win_state": play.get("winstate"),
        "online": to_bool(play.get("online")),
        "game_name": play.get("name"),
        "players": play.get("players"),
        "subtypes": play.get("subtypes"),
        "raw": play,
    }

    return data


# =============================================================================
# DATA PERSISTENCE
# =============================================================================

async def upsert_play(
    session,
    data: Dict[str, Any],
    hash_cache: BGGHashCache | None,
    pending_hashes: Dict[int, str] | None = None,
) -> str:
    """
    Upsert by unique play_id. Zwraca "inserted" / "updated" / "skipped".

    Hash trafia do `pending_hashes`, a wywołujący zapisuje go do Redis dopiero
    PO commicie — zapisany wcześniej, przy nieudanym commicie oznaczałby
    „już zapisane" i zmiana rozgrywki byłaby pomijana.
    """
    play_id = data.get("play_id")
    if not play_id:
        return "skipped"  # skip invalid

    payload_hash: str | None = None
    if hash_cache:
        payload_hash = compute_payload_hash(data)

    res = await session.execute(select(BGGPlay).where(BGGPlay.play_id == play_id))
    existing = res.scalar_one_or_none()

    if existing:
        if hash_cache and payload_hash:
            cached_hash = await hash_cache.get_hash("play", play_id)
            if cached_hash == payload_hash:
                return "skipped"
        # update fields (do not touch primary key)
        for k, v in data.items():
            if k in ("id",):
                continue
            setattr(existing, k, v)
        if pending_hashes is not None and payload_hash:
            pending_hashes[play_id] = payload_hash
        return "updated"

    session.add(BGGPlay(**data))
    if pending_hashes is not None and payload_hash:
        pending_hashes[play_id] = payload_hash
    return "inserted"


async def fetch_all_plays_for_game(
    client: httpx.AsyncClient,
    auth: BGGAuthSessionManager,
    bgg_id: int,
    showcount: int = DEFAULT_SHOWCOUNT,
    max_pages: int = 200,
) -> List[Dict[str, Any]]:
    """
    Fetch all pages of plays for a game until empty page is reached.
    """
    all_plays: List[Dict[str, Any]] = []
    page = 1

    while page <= max_pages:
        payload = await fetch_bgg_plays_page(client, auth, bgg_id=bgg_id, page_id=page, showcount=showcount)
        plays = payload.get("plays") or []
        if not plays:
            break

        all_plays.extend(plays)

        # if returned fewer than showcount, likely last page
        if len(plays) < showcount:
            break

        page += 1
        await asyncio.sleep(DEFAULT_DELAY_SECONDS)

    return all_plays


# =============================================================================
# SYNC HELPERS
# =============================================================================

async def _sync_game_plays(
    client: httpx.AsyncClient,
    auth: BGGAuthSessionManager,
    sem: asyncio.Semaphore,
    idx: int,
    total: int,
    bgg_id: int,
    title: str | None,
    hash_cache: BGGHashCache | None,
) -> Dict[str, Any]:
    game_label = title or f"bgg_id={bgg_id}"
    inserted = 0
    updated = 0
    skipped = 0
    inserted_titles: List[str] = []
    updated_titles: List[str] = []
    skipped_titles: List[str] = []

    async with sem:
        log_info(f"[{idx}/{total}] 🎲 Plays: pobieram dla gry: {game_label}")
        try:
            plays = await fetch_all_plays_for_game(client, auth, bgg_id=bgg_id, showcount=DEFAULT_SHOWCOUNT)
        except httpx.HTTPStatusError as e:
            log_info(f"⚠️ Plays HTTP error for bgg_id={bgg_id}: {e.response.status_code}")
            await asyncio.sleep(DEFAULT_DELAY_SECONDS * 2)
            return {"inserted": 0, "updated": 0, "errors": 1}
        except Exception as e:
            log_info(f"⚠️ Plays error for bgg_id={bgg_id}: {type(e).__name__}: {e}")
            await asyncio.sleep(DEFAULT_DELAY_SECONDS * 2)
            return {"inserted": 0, "updated": 0, "errors": 1}

        if not plays:
            await asyncio.sleep(DEFAULT_DELAY_SECONDS)
            return {"inserted": 0, "updated": 0}

        pending_hashes: Dict[int, str] = {}
        session = AsyncSessionLocal()
        session = cast(AsyncSession, session)
        try:
            async with session.begin():
                for p in plays:
                    data = _play_to_model_data(p)
                    data["object_id"] = bgg_id
                    result = await upsert_play(session, data, hash_cache, pending_hashes)
                    if result == "inserted":
                        inserted += 1
                    elif result == "updated":
                        updated += 1
                    else:
                        skipped += 1
        finally:
            await session.close()

        # Transakcja zatwierdzona (wyjątek przerwałby wyżej) — dopiero teraz hashe.
        if hash_cache:
            for play_id, payload_hash in pending_hashes.items():
                await hash_cache.set_hash("play", play_id, payload_hash)

        # Tytuł raz na grę, nie raz na rozgrywkę. Dotąd gra z pięćdziesięcioma
        # partiami wpisywała się do listy pięćdziesiąt razy i wypychała z niej
        # wszystkie pozostałe.
        if inserted:
            inserted_titles.append(game_label)
        if updated:
            updated_titles.append(game_label)
        if skipped:
            skipped_titles.append(game_label)

        await asyncio.sleep(DEFAULT_DELAY_SECONDS)
        return {
            "inserted": inserted,
            "updated": updated,
            "skipped": skipped,
            "inserted_titles": inserted_titles,
            "updated_titles": updated_titles,
            "skipped_titles": skipped_titles,
        }


# =============================================================================
# PUBLIC ENTRY POINT
# =============================================================================

async def update_bgg_plays_from_collection(ctx=None) -> Dict[str, Any]:
    if ctx is None:
        from app import jobs
        ctx = jobs.NULL_CTX

    log_info("📅 Rozpoczynam pobieranie plays z BGG (per gra z kolekcji w DB)")
    start_time = datetime.utcnow()

    auth = BGGAuthSessionManager()
    inserted_total = 0
    updated_total = 0
    skipped_total = 0
    errors_total = 0
    inserted_titles: List[str] = []
    updated_titles: List[str] = []
    skipped_titles: List[str] = []

    hash_cache = await build_hash_cache()
    if hash_cache is None:
        log_info("🗂️ Hash cache Redis nie został skonfigurowany; każdy zapis zostanie wykonany.")

    async with _make_client() as client:
        session = AsyncSessionLocal()
        session = cast(AsyncSession, session)
        try:
            res = await session.execute(
                select(BGGGame.bgg_id, BGGGame.title, BGGGame.num_plays)
                .order_by(BGGGame.bgg_id.asc())
            )
            rows = [row for row in res.all() if row[0] is not None]
        finally:
            await session.close()

        # NULL zostaje w grze: brak informacji to nie to samo co zero, a nie
        # chcemy cicho przestać synchronizować gry, których kolekcja jeszcze
        # nie opisała.
        if SKIP_UNPLAYED:
            games = [(r[0], r[1]) for r in rows if r[2] is None or r[2] > 0]
        else:
            games = [(r[0], r[1]) for r in rows]
        unplayed = len(rows) - len(games)
        games_total = len(games)
        if unplayed:
            log_info(
                f"⏭️ Pomijam {unplayed} gier bez ani jednej rozgrywki w BGG "
                f"(zostaje {games_total} z {len(rows)})."
            )
        ctx.set_counters(skipped_games=unplayed)
        sem = asyncio.Semaphore(PLAY_CONCURRENCY)

        # Postęp per gra — to najdłuższy etap (pauza ~1,2 s na grę i na stronę),
        # więc aplikacja musi widzieć „312 z 847" i nazwę aktualnej gry.
        ctx.set_stage("fetch_remote", total=games_total, unit="games", index=1, count=2)

        async def _tracked(idx: int, bgg_id: int, title: str) -> Dict[str, Any]:
            result = await _sync_game_plays(
                client, auth, sem, idx, games_total, bgg_id, title, hash_cache
            )
            ctx.bump()
            ctx.set_detail(title)
            ctx.add_counter("inserted", result.get("inserted", 0))
            ctx.add_counter("updated", result.get("updated", 0))
            ctx.add_counter("skipped", result.get("skipped", 0))
            return result

        tasks = [
            _tracked(idx, bgg_id, title)
            for idx, (bgg_id, title) in enumerate(games, start=1)
        ]

        results = await asyncio.gather(*tasks)
        ctx.set_stage("finalizing", index=2, count=2)
        for result in results:
            inserted_total += result.get("inserted", 0)
            updated_total += result.get("updated", 0)
            skipped_total += result.get("skipped", 0)
            errors_total += result.get("errors", 0)
            inserted_titles.extend(result.get("inserted_titles", []))
            updated_titles.extend(result.get("updated_titles", []))
            skipped_titles.extend(result.get("skipped_titles", []))

    log_success(
        f"✅ Plays import zakończony. Games: {games_total}, Inserted: {inserted_total}, Updated: {updated_total}, Skipped: {skipped_total}"
    )
    end_time = datetime.utcnow()
    total_plays = inserted_total + updated_total + skipped_total
    stats = {
        "Total games": games_total,
        "Skipped games (no plays in BGG)": unplayed,
        "Plays processed": total_plays,
        "New plays": inserted_total,
        "Updated plays": updated_total,
        "Skipped plays": skipped_total,
    }
    details = {
        "New plays": inserted_titles,
        "Updated plays": updated_titles,
    }
    # Błąd pojedynczej gry jest łapany, żeby jedna gra nie przerwała reszty.
    # Gdy jednak padły WSZYSTKIE, nic się nie odświeżyło — to porażka zadania,
    # a nie sukces z zerami (np. BGG niedostępne).
    all_failed = bool(games_total) and errors_total >= games_total
    await send_scrape_message(
        "BGG plays sync",
        "⚠️ FAILED" if all_failed else "✅ SUCCESS",
        start_time,
        end_time,
        stats,
        details,
        severity="error" if all_failed else "success",
    )
    result = {
        "games": games_total,
        "skipped_games": unplayed,
        "inserted": inserted_total,
        "updated": updated_total,
        "skipped": skipped_total,
        "errors": errors_total,
    }
    if all_failed:
        result["status"] = "failed"
        result["error"] = f"Pobieranie plays nie powiodło się dla żadnej z {games_total} gier"
    return result
