# app/scraper/bgg_accessory_scraper.py

import importlib.util
import os
import random
import httpx
import xml.etree.ElementTree as ET
from datetime import datetime
from typing import Dict, Any, List, Optional, cast
import asyncio
from app.database import AsyncSessionLocal
from app.models.bgg_accessory import BGGAccessory
from app import changes as changes_api
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from app.utils.bgg_hash_cache import BGGHashCache, build_hash_cache, compute_payload_hash
from app.utils.convert import to_bool, to_float, to_int
from app.utils.logging import log_info, log_success
from app.utils.telegram_notify import send_scrape_message
from app.scraper.bgg_collection_guard import check_full_collection
from app.utils.model_helpers import apply_model_fields
from app.services.bgg.auth_session import BGGAuthSessionManager
from app.scraper.bgg_game import (
    DETAILS_MAX_AGE_DAYS,
    PRIVATE_PAUSE_SECONDS,
    SYNC_ITEMS_MAX,
    _keep_private_retry,
    apply_private_version,
    extract_owned_version,
    fetch_private_collection_entry,
    fetch_private_collection_item,
    keep_stored_statuses,
    plan_game_fetches,
    private_purchase_fields,
    stored_ids,
)


# =============================================================================
# CONFIGURATION
# =============================================================================

BGG_XML_BASE = "https://boardgamegeek.com/xmlapi2"
BGG_API_TOKEN = os.getenv("BGG_API_TOKEN")
USER_AGENT = os.getenv("BGG_USER_AGENT", "BoardGamesApp-bgg-api/1.0")
THING_URL_TMPL = f"{BGG_XML_BASE}/thing?id={{ids}}&stats=1"
# Z wydaniami — `sync_items` wybiera nazwę i języki wydania z prywatnego wpisu.
THING_VERSIONS_URL_TMPL = f"{BGG_XML_BASE}/thing?id={{ids}}&stats=1&versions=1"
# BGG `thing` przyjmuje do 20 identyfikatorów naraz — jedno zapytanie na
# paczkę zamiast jednego na akcesorium.
THING_BATCH_SIZE = 20
ACCESSORY_THING_PAUSE_SECONDS = float(os.getenv("BGG_ACCESSORY_THING_PAUSE_SECONDS", "1.5"))
FETCH_MAX_ATTEMPTS = int(os.getenv("BGG_FETCH_MAX_ATTEMPTS", "6"))
BGG_REQUEST_PAUSE_SECONDS = float(os.getenv("BGG_REQUEST_PAUSE_SECONDS", "0.3"))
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
    want_http2 = os.getenv("HTTP2", "1") == "1"
    http2_flag = want_http2 and importlib.util.find_spec("h2") is not None

    return httpx.AsyncClient(
        headers=_default_headers(),
        follow_redirects=True,
        http2=http2_flag,
        timeout=httpx.Timeout(30.0),
    )


# =============================================================================
# RETRY / BACKOFF HANDLING
# =============================================================================

class BGGAuthError(RuntimeError):
    """401/403 — ponawianie nic nie da, trzeba poprawić token."""


async def fetch_xml(client: httpx.AsyncClient, url: str) -> ET.Element:
    """
    Pobiera XML z obsługą:
    - 202 Accepted (kolejka) + Retry-After,
    - 429 Too Many Requests + Retry-After,
    - 5xx z backoffem,
    - 401/403 (błąd autoryzacji).
    """
    log_info(f"➡️ Fetching XML from: {url}")

    base_delay = 1.0
    max_attempts = FETCH_MAX_ATTEMPTS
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
                log_info(f"⏳ 202 Accepted — czekam {delay:.1f}s (attempt {attempt}/{max_attempts})")
                await asyncio.sleep(delay)
                continue

            if resp.status_code == 429:
                delay = base_delay * (BGG_REQUEST_BACKOFF_FACTOR ** (attempt - 1))
                jitter = random.uniform(0, BGG_REQUEST_JITTER_SECONDS)
                log_info(f"🚦 429 Too Many Requests — czekam {delay + jitter:.1f}s (attempt {attempt}/{max_attempts})")
                await asyncio.sleep(delay + jitter)
                continue

            if resp.status_code in (500, 502, 503, 504):
                delay = base_delay * (BGG_REQUEST_BACKOFF_FACTOR ** (attempt - 1))
                log_info(f"🛠 {resp.status_code} — retry za {delay:.1f}s (attempt {attempt}/{max_attempts})")
                await asyncio.sleep(delay)
                continue

            if resp.status_code in (401, 403):
                raise BGGAuthError(
                    f"BGG auth error {resp.status_code}. "
                    "Sprawdź BGG_API_TOKEN i czy aplikacja na BGG jest zatwierdzona."
                )

            resp.raise_for_status()

        except (BGGAuthError, httpx.HTTPStatusError):
            # Błąd autoryzacji i pozostałe 4xx nie mijają same — bez ponawiania.
            raise
        except Exception as e:
            last_exc = e
            sleep_s = base_delay * attempt
            log_info(f"⚠️ Wyjątek {type(e).__name__}: {e} — retry za {sleep_s:.1f}s (attempt {attempt}/{max_attempts})")
            await asyncio.sleep(sleep_s)

    if last_exc:
        raise last_exc
    raise RuntimeError("Niepowodzenie pobierania z BGG bez konkretnego wyjątku.")


# =============================================================================
# PARSING HELPERS
# =============================================================================

def parse_collection_data(root: ET.Element) -> Dict[str, ET.Element]:
    return {item.attrib['objectid']: item for item in root.findall("item")}


def _element_value(element: Optional[ET.Element], attr: str = "value") -> Optional[str]:
    if element is None:
        return None
    return element.attrib.get(attr)


def extract_collection_basics(item: ET.Element) -> Dict[str, Any]:
    status = item.find("status")
    rating_el = item.find("stats/rating")
    average_rating_el = item.find("stats/rating/average")
    rank_el = item.find("stats/rating/ranks/rank")
    return {
        "name": item.findtext("name"),
        "year_published": to_int(item.findtext("yearpublished")),
        "image": item.findtext("image"),
        "thumbnail": item.findtext("thumbnail"),
        "num_plays": to_int(item.findtext("numplays")),
        "my_rating": to_float(_element_value(rating_el)),
        "average_rating": to_float(_element_value(average_rating_el)),
        "bgg_rank": to_int(_element_value(rank_el)),
        "owned": bool(to_bool(_element_value(status, "own"))),
        "preordered": bool(to_bool(_element_value(status, "preordered"))),
        "wishlist": bool(to_bool(_element_value(status, "wishlist"))),
        "want_to_buy": bool(to_bool(_element_value(status, "wanttobuy"))),
        "want_to_play": bool(to_bool(_element_value(status, "wanttoplay"))),
        "want": bool(to_bool(_element_value(status, "want"))),
        "for_trade": bool(to_bool(_element_value(status, "fortrade"))),
        "previously_owned": bool(to_bool(_element_value(status, "prevowned"))),
        "wishlist_priority": to_int(_element_value(status, "wishlistpriority")),
        "last_modified": _element_value(status, "lastmodified"),
        # Wersja posiadanego egzemplarza (`collection&version=1`) — jak w grach.
        **extract_owned_version(item),
    }


def _link_values(detail_item: ET.Element, link_type: str) -> List[str]:
    return [
        value
        for value in (l.attrib.get("value") for l in detail_item.findall("link") if l.attrib.get("type") == link_type)
        if value
    ]


def extract_details(detail_item: ET.Element) -> Dict[str, Any]:
    """Szczegóły z `thing` — te same listy co w grach (designers, artists,
    publishers); `publisher` (po przecinku) zostaje dla starszych aplikacji."""
    publishers = _link_values(detail_item, "boardgamepublisher")
    return {
        "description": detail_item.findtext("description"),
        "publisher": ", ".join(publishers),
        "designers": _link_values(detail_item, "boardgamedesigner"),
        "artists": _link_values(detail_item, "boardgameartist"),
        "publishers": publishers,
    }


# =============================================================================
# CO POBRAĆ: SZCZEGÓŁY I DANE PRYWATNE — TA SAMA REGUŁA CO W GRACH
# =============================================================================

def plan_accessory_fetches(
    basics: Dict[str, Dict[str, Any]],
    known: Dict[int, Dict[str, Any]],
    now: datetime,
    max_age_days: int = DETAILS_MAX_AGE_DAYS,
) -> tuple[List[str], List[str]]:
    """Akcesoria, dla których trzeba pobrać szczegóły (`thing`) i dane prywatne.

    Dokładnie reguła gier (`bgg_game.plan_game_fetches`): szczegóły dla nowych,
    bez szczegółów i starszych niż `max_age_days`; dane prywatne dla nowych
    i tych, których `lastmodified` w BGG różni się od zapisanego (także pusty
    zapisany — po nieudanym pobraniu albo jednorazowym uzupełnieniu danych).
    """
    return plan_game_fetches(basics, known, now, max_age_days)


def chunks(ids: List[str], size: int = THING_BATCH_SIZE) -> List[List[str]]:
    return [ids[i:i + size] for i in range(0, len(ids), size)]


def parse_thing_batch(root: ET.Element) -> Dict[str, Dict[str, Any]]:
    """Odpowiedź `thing` dla wielu id → szczegóły po id."""
    return {
        item.attrib["id"]: extract_details(item)
        for item in root.findall("item")
        if item.attrib.get("id")
    }


async def _load_known_accessories() -> Dict[int, Dict[str, Any]]:
    """Akcesoria z bazy: data zmiany pozycji i kiedy pobrano szczegóły."""
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(BGGAccessory.bgg_id, BGGAccessory.last_modified, BGGAccessory.details_fetched_at)
        )
        return {
            row.bgg_id: {
                "last_modified": row.last_modified,
                "details_fetched_at": row.details_fetched_at,
            }
            for row in result.all()
        }


# =============================================================================
# DATA PERSISTENCE
# =============================================================================

async def _persist_accessories(
    accessories_data: List[Dict[str, Any]],
    collection_ids: Optional[set[int]],
    hash_cache: BGGHashCache | None,
) -> tuple[int, int, int, int, List[str], List[str], List[str], List[str]]:
    """Zapis do bazy. Usuwamy WYŁĄCZNIE przy pełnej liście (`collection_ids`,
    sprawdzonej przez `bgg_collection_guard`); synchronizacja wybranych
    akcesoriów (`collection_ids=None`) niczego nie usuwa."""

    inserted = 0
    updated = 0
    deleted = 0
    inserted_titles: List[str] = []
    updated_titles: List[str] = []
    deleted_titles: List[str] = []
    skipped = 0
    skipped_titles: List[str] = []
    # Hashe zapisujemy dopiero PO commicie. Zapisane wcześniej, przy nieudanym
    # commicie (np. zerwane połączenie z bazą) oznaczałyby „już zapisane"
    # i zmiana akcesorium byłaby pomijana aż do kolejnej zmiany w BGG.
    pending_hashes: Dict[int, str] = {}

    session = AsyncSessionLocal()
    session = cast(AsyncSession, session)
    try:
        new_ids = {item["bgg_id"] for item in accessories_data}
        existing = {}
        if new_ids:
            result = await session.execute(select(BGGAccessory).where(BGGAccessory.bgg_id.in_(new_ids)))
            existing = {item.bgg_id: item for item in result.scalars().all()}

        for data in accessories_data:
            bgg_id = data["bgg_id"]
            title = data.get("name") or f"ID={bgg_id}"
            model = existing.get(bgg_id)
            payload_hash: str | None = None
            if hash_cache:
                payload_hash = compute_payload_hash(data)
                cached_hash = await hash_cache.get_hash("accessory", bgg_id)
                if cached_hash == payload_hash and model:
                    skipped += 1
                    skipped_titles.append(title)
                    log_info(f"🛡️ {title} (ID={bgg_id}) — hash niezmieniony, pomijam zapis")
                    continue

            if model:
                apply_model_fields(model, data)
                # Data zmiany dla telefonu pobierającego same zmiany (`app/changes.py`).
                model.changed_at = changes_api.db_now()
                log_info(f"♻️ Zaktualizowano dane akcesorium: {title}")
                updated += 1
                updated_titles.append(title)
                if hash_cache and payload_hash:
                    pending_hashes[bgg_id] = payload_hash
            else:
                session.add(BGGAccessory(**data, changed_at=changes_api.db_now()))
                await changes_api.forget_removed(session, "accessory", [bgg_id])
                log_info(f"➕ Dodano nowe akcesorium: {title}")
                inserted += 1
                inserted_titles.append(title)
                if hash_cache and payload_hash:
                    pending_hashes[bgg_id] = payload_hash

        to_delete: set[int] = set()
        if collection_ids is not None:
            result = await session.execute(select(BGGAccessory.bgg_id))
            to_delete = set(result.scalars().all()) - collection_ids
        if to_delete:
            result = await session.execute(select(BGGAccessory.bgg_id, BGGAccessory.name).where(BGGAccessory.bgg_id.in_(to_delete)))
            deleted_titles.extend([row[1] or f"BGG ID {row[0]}" for row in result.all()])
            await session.execute(delete(BGGAccessory).where(BGGAccessory.bgg_id.in_(to_delete)))
            await changes_api.record_removed(session, "accessory", to_delete)
            deleted = len(to_delete)

        await session.commit()
    finally:
        await session.close()

    if hash_cache:
        for bgg_id, payload_hash in pending_hashes.items():
            await hash_cache.set_hash("accessory", bgg_id, payload_hash)
        for removed_id in to_delete:
            await hash_cache.delete_hash("accessory", removed_id)

    return inserted, updated, deleted, skipped, inserted_titles, updated_titles, deleted_titles, skipped_titles


# =============================================================================
# PUBLIC ENTRY POINT
# =============================================================================

async def fetch_bgg_accessories(username: str, ctx=None) -> None:
    if ctx is None:
        from app import jobs
        ctx = jobs.NULL_CTX

    log_info("📅 Rozpoczynam pobieranie akcesorii BGG")
    start_time = datetime.utcnow()
    stage_count = 4

    collection_url = f"{BGG_XML_BASE}/collection?username={username}&subtype=boardgameaccessory&stats=1&version=1"

    async with _make_client() as client:
        auth = BGGAuthSessionManager()

        ctx.set_stage("fetch_remote", detail=f"kolekcja {username}", index=1, count=stage_count)
        collection_root = await fetch_xml(client, collection_url)
        known = await _load_known_accessories()
        # Pełny sync kasuje akcesoria spoza odpowiedzi — tylko na kompletnej liście.
        check_full_collection(collection_root, len(known), "akcesoriów")
        collection_data = parse_collection_data(collection_root)

        log_info(f"🔍 Znaleziono {len(collection_data)} akcesorii")

        collection_ids = {int(bgg_id) for bgg_id in collection_data.keys() if bgg_id is not None}
        basics = {bgg_id: extract_collection_basics(item) for bgg_id, item in collection_data.items()}
        now = datetime.utcnow()
        details_ids, private_ids = plan_accessory_fetches(basics, known, now)
        log_info(
            f"🧰 Do pobrania: szczegóły {len(details_ids)}, dane prywatne {len(private_ids)} "
            f"z {len(basics)} (reszta tylko dane z kolekcji)"
        )

        # Szczegóły paczkami po 20 — postęp po każdej paczce.
        ctx.set_stage("fetch_details", total=len(details_ids), unit="accessories", index=2, count=stage_count)
        details: Dict[str, Dict[str, Any]] = {}
        batches = chunks(details_ids)
        for number, batch in enumerate(batches, start=1):
            root = await fetch_xml(client, THING_URL_TMPL.format(ids=",".join(batch)))
            details.update(parse_thing_batch(root))
            ctx.set_progress(min(number * THING_BATCH_SIZE, len(details_ids)))
            if number < len(batches):
                await asyncio.sleep(ACCESSORY_THING_PAUSE_SECONDS)

        # Dane prywatne (zakup) — jedno zapytanie na akcesorium, jak w grach.
        private: Dict[str, Dict[str, Any]] = {}
        private_failed: set[str] = set()
        ctx.set_stage("fetch_private", total=len(private_ids), unit="accessories", index=3, count=stage_count)
        for number, bgg_id in enumerate(private_ids, start=1):
            title = basics[bgg_id].get("name") or f"ID={bgg_id}"
            ctx.set_detail(title)
            data = await fetch_private_collection_item(client, auth, int(bgg_id))
            if data is None:
                private_failed.add(bgg_id)
            elif data:
                private[bgg_id] = data
            ctx.set_progress(number)
            outcome = (
                "błąd — ponowię przy następnym przebiegu" if data is None
                else "dane prywatne" if data else "brak danych prywatnych"
            )
            log_info(f"🔒 [{number}/{len(private_ids)}] {title} — {outcome}")
            if number < len(private_ids):
                await asyncio.sleep(PRIVATE_PAUSE_SECONDS)

        # Zapis: dane z kolekcji dla wszystkich, szczegóły i dane prywatne
        # tylko tam, gdzie je pobraliśmy (reszta zostaje w bazie).
        accessories_data: List[Dict[str, Any]] = []
        for bgg_id, basic in basics.items():
            data: Dict[str, Any] = {"bgg_id": int(bgg_id), **basic}
            if bgg_id in details:
                data.update(details[bgg_id])
                data["details_fetched_at"] = now
            elif int(bgg_id) not in known:
                log_info(f"⚠️ {basic.get('name') or bgg_id} (ID={bgg_id}) — brak szczegółów, zapisuję dane z kolekcji")
            if bgg_id in private:
                data.update(private[bgg_id])
            elif bgg_id in private_failed:
                _keep_private_retry(data)
            accessories_data.append(data)

        hash_cache = await build_hash_cache()
        if hash_cache is None:
            log_info("🗂️ Hash cache Redis nie został skonfigurowany; każdy rekord będzie zapisywany.")
        ctx.set_stage("db_sync", total=len(accessories_data), unit="accessories", index=4, count=stage_count)
        inserted, updated, deleted, skipped, inserted_titles, updated_titles, deleted_titles, skipped_titles = await _persist_accessories(
            accessories_data, collection_ids, hash_cache
        )
        ctx.set_progress(len(accessories_data))
        ctx.set_counters(
            total=len(accessories_data),
            inserted=inserted,
            updated=updated,
            removed=deleted,
            skipped=skipped,
            details=len(details_ids),
            private=len(private_ids),
        )

    log_success(
        f"🎉 Akcesoria BGG zostały zsynchronizowane z bazą danych (inserted={inserted}, updated={updated}, removed={deleted}) "
        f"| szczegóły={len(details)}/{len(details_ids)}, prywatne={len(private)}/{len(private_ids)}"
    )
    end_time = datetime.utcnow()
    stats = {
        "Total accessories": len(accessories_data),
        "Added": inserted,
        "Updated": updated,
        "Removed": deleted,
        "Unchanged accessories": skipped,
        "Details fetched": len(details),
        "Private data fetched": len(private),
    }
    details_summary = {
        "Added accessories": inserted_titles,
        "Updated accessories": updated_titles,
        "Removed accessories": deleted_titles,
    }
    await send_scrape_message("BGG accessories sync", "✅ SUCCESS", start_time, end_time, stats, details_summary)


# =============================================================================
# SYNCHRONIZACJA WYBRANYCH AKCESORIÓW (z aplikacji, po edycji kolekcji)
# =============================================================================

# Statusy z prywatnego API kolekcji → kolumny `bgg_accessories`.
_PRIVATE_STATUS_COLUMNS = {
    "own": "owned",
    "preordered": "preordered",
    "wishlist": "wishlist",
    "wanttobuy": "want_to_buy",
    "wanttoplay": "want_to_play",
    "want": "want",
    "fortrade": "for_trade",
    "prevowned": "previously_owned",
}
STATUS_COLUMNS = (*_PRIVATE_STATUS_COLUMNS.values(), "wishlist_priority")


def private_status_fields(entry: Dict[str, Any]) -> Dict[str, Any]:
    """Statusy akcesorium z prywatnego wpisu — świeższe niż publiczne XML."""
    status = entry.get("status") if isinstance(entry.get("status"), dict) else {}
    fields: Dict[str, Any] = {
        column: bool(to_bool(status.get(key))) for key, column in _PRIVATE_STATUS_COLUMNS.items()
    }
    fields["wishlist_priority"] = to_int(entry.get("wishlistpriority"))
    return fields


def basics_from_thing(item: ET.Element) -> Dict[str, Any]:
    """Dane akcesorium z `thing` — gdy prywatne API ma je już w kolekcji,
    a publiczne XML kolekcji jeszcze nie (np. tuż po dodaniu z aplikacji)."""
    name = None
    for name_el in item.findall("name"):
        if name_el.attrib.get("type") == "primary":
            name = name_el.attrib.get("value")
            break
    return {
        "name": name,
        "year_published": to_int(_element_value(item.find("yearpublished"))),
        "image": item.findtext("image"),
        "thumbnail": item.findtext("thumbnail"),
    }


async def sync_accessory_items(username: str, ids: List[int]) -> Dict[str, Any]:
    """Synchronizuje z BGG tylko wybrane akcesoria — wołane przez aplikację
    po zapisie z edytora kolekcji (`POST /bgg_accessories/sync_items`).

    Źródła jak dla gier (`bgg_game.sync_collection_items`):
    - prywatne API kolekcji — czy akcesorium jest w kolekcji, statusy,
      wybrane wydanie i dane zakupu,
    - `thing&versions=1` — szczegóły i nazwa / języki wydania (oraz nazwa
      akcesorium, gdy XML kolekcji go jeszcze nie ma),
    - publiczne XML kolekcji (`subtype=boardgameaccessory&id=…`) — reszta.

    Gdy prywatny wpis się nie pobrał (None), statusy w bazie zostają bez
    zmian (publiczne XML bywa nieświeże), dane zakupu też, a `last_modified`
    się nie zapisuje — pełny sync spróbuje ponownie. Wydanie, którego nie da
    się ustalić, też zostaje z bazy (`apply_private_version`). Niczego nie usuwa: akcesorium,
    którego prywatne API nie zna, trafia do `skipped_removals` — usunięcie
    zrobi pełny sync z bezpiecznikiem. `removed` zawsze puste (kontrakt).
    """
    wanted = sorted({int(i) for i in ids if int(i) > 0})[:SYNC_ITEMS_MAX]
    if not wanted:
        return {"accessories": [], "removed": [], "skipped_removals": []}

    id_list = ",".join(str(i) for i in wanted)
    collection_url = (
        f"{BGG_XML_BASE}/collection?username={username}&subtype=boardgameaccessory&id={id_list}&stats=1&version=1"
    )
    log_info(f"🎯 Synchronizacja wybranych akcesoriów: {id_list}")

    async with _make_client() as client:
        auth = BGGAuthSessionManager()

        collection_root = await fetch_xml(client, collection_url)
        # Tylko prawdziwa lista kolekcji — przy błędzie BGG niczego nie zapisujemy.
        if collection_root.tag != "items":
            raise RuntimeError(f"BGG nie oddał kolekcji (<{collection_root.tag}>) — spróbuj później.")
        basics = {
            int(bgg_id): extract_collection_basics(item)
            for bgg_id, item in parse_collection_data(collection_root).items()
        }

        # {} — nie ma go w kolekcji, None — nie wiadomo (błąd sieci/sesji).
        entries: Dict[int, Optional[Dict[str, Any]]] = {}
        for number, bgg_id in enumerate(wanted, start=1):
            entries[bgg_id] = await fetch_private_collection_entry(client, auth, bgg_id)
            if number < len(wanted):
                await asyncio.sleep(PRIVATE_PAUSE_SECONDS)

        in_collection = [
            bgg_id for bgg_id in wanted
            if entries[bgg_id] or (entries[bgg_id] is None and bgg_id in basics)
        ]
        skipped_removals = sorted(bgg_id for bgg_id in wanted if entries[bgg_id] == {})
        for bgg_id in skipped_removals:
            log_info(f"🛡️ {bgg_id}: prywatne API nie zna akcesorium — usunięcie pominięte, zrobi je pełny sync")

        things: Dict[int, ET.Element] = {}
        batches = chunks([str(i) for i in in_collection])
        for number, batch in enumerate(batches, start=1):
            root = await fetch_xml(client, THING_VERSIONS_URL_TMPL.format(ids=",".join(batch)))
            for item in root.findall("item"):
                if item.attrib.get("id"):
                    things[int(item.attrib["id"])] = item
            if number < len(batches):
                await asyncio.sleep(ACCESSORY_THING_PAUSE_SECONDS)

    in_db = await stored_ids(BGGAccessory, in_collection)
    now = datetime.utcnow()
    accessories_data: List[Dict[str, Any]] = []
    for bgg_id in in_collection:
        thing = things.get(bgg_id)
        data: Dict[str, Any] = {"bgg_id": bgg_id}
        if bgg_id in basics:
            data.update(basics[bgg_id])
        elif thing is not None and thing.attrib.get("type") == "boardgameaccessory":
            data.update(basics_from_thing(thing))
        else:
            # Brak w XML akcesoriów i `thing` nie jest akcesorium (np. gra) —
            # nie zapisujemy go jako akcesorium.
            log_info(f"⚠️ {bgg_id}: brak danych akcesorium z BGG — pomijam")
            continue
        if thing is not None:
            data.update(extract_details(thing))
            data["details_fetched_at"] = now
        entry = entries.get(bgg_id)
        if entry:
            data.update(private_status_fields(entry))
            data.update(private_purchase_fields(entry))
        elif entry is None:
            _keep_private_retry(data)
            if bgg_id in in_db:
                keep_stored_statuses(data, STATUS_COLUMNS)
        apply_private_version(data, entry, thing, stored=bgg_id in in_db)
        accessories_data.append(data)

    hash_cache = await build_hash_cache()
    inserted, updated, _deleted, skipped, inserted_titles, updated_titles, _d, _s = await _persist_accessories(
        accessories_data, None, hash_cache
    )
    log_success(
        f"🎯 Wybrane akcesoria zsynchronizowane: dodane {inserted}, zmienione {updated}, "
        f"bez zmian {skipped}, pominięte usunięcia {len(skipped_removals)}"
        + (f" — {', '.join(inserted_titles + updated_titles)}" if inserted + updated else "")
    )

    saved = {data["bgg_id"] for data in accessories_data}
    accessories: List[Dict[str, Any]] = []
    if saved:
        async with AsyncSessionLocal() as session:
            result = await session.execute(select(BGGAccessory).where(BGGAccessory.bgg_id.in_(saved)))
            accessories = [row.__dict__ for row in result.scalars().all()]
    return {"accessories": accessories, "removed": [], "skipped_removals": skipped_removals}
