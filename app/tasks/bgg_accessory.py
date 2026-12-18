from sqlalchemy import select, text
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger
from app import jobs
from app.database import AsyncSessionLocal, engine
from app.models.bgg_accessory import BGGAccessory, Base
from app.models.removed_row import RemovedRow  # noqa: F401 — tabela dla create_all
from app import changes as changes_api
from app.scraper.bgg_accessory import fetch_bgg_accessories, sync_accessory_items
from app.utils.logging import log_info, log_success

USERNAME = "qubus"


# `create_all` nie dokłada kolumn do istniejącej tabeli — nowe dopisujemy
# idempotentnie (jak w `app/tasks/bgg_game.py`).
_ADD_COLUMNS_SQL = [
    "ALTER TABLE bgg_accessories ADD COLUMN IF NOT EXISTS changed_at TIMESTAMPTZ DEFAULT now()",
    "ALTER TABLE bgg_accessories ADD COLUMN IF NOT EXISTS thumbnail VARCHAR",
    "ALTER TABLE bgg_accessories ADD COLUMN IF NOT EXISTS designers JSONB",
    "ALTER TABLE bgg_accessories ADD COLUMN IF NOT EXISTS artists JSONB",
    "ALTER TABLE bgg_accessories ADD COLUMN IF NOT EXISTS publishers JSONB",
    "ALTER TABLE bgg_accessories ADD COLUMN IF NOT EXISTS wishlist_priority INTEGER",
    "ALTER TABLE bgg_accessories ADD COLUMN IF NOT EXISTS version_name VARCHAR",
    "ALTER TABLE bgg_accessories ADD COLUMN IF NOT EXISTS version_languages VARCHAR",
    "ALTER TABLE bgg_accessories ADD COLUMN IF NOT EXISTS details_fetched_at TIMESTAMP",
    "ALTER TABLE bgg_accessories ADD COLUMN IF NOT EXISTS purchase_price_paid DOUBLE PRECISION",
    "ALTER TABLE bgg_accessories ADD COLUMN IF NOT EXISTS purchase_currency VARCHAR",
    "ALTER TABLE bgg_accessories ADD COLUMN IF NOT EXISTS purchase_currency_source VARCHAR",
    "ALTER TABLE bgg_accessories ADD COLUMN IF NOT EXISTS purchase_quantity INTEGER",
    "ALTER TABLE bgg_accessories ADD COLUMN IF NOT EXISTS purchase_acquisition_date TIMESTAMP",
    "ALTER TABLE bgg_accessories ADD COLUMN IF NOT EXISTS purchase_acquired_from VARCHAR",
    "ALTER TABLE bgg_accessories ADD COLUMN IF NOT EXISTS purchase_private_comment TEXT",
]

# Jednorazowe uzupełnienie danych przy dodaniu kolumn zakupu: istniejące
# akcesoria mają niezmienione `lastmodified`, więc plan pobrań nigdy nie
# sięgnąłby po ich dane prywatne. Pusta data zmiany = „pobierz ponownie"
# (ta sama reguła co ponowienie po błędzie, `plan_accessory_fetches`).
# Szczegóły dociągnie pusty `details_fetched_at`.
_BACKFILL_MARKER_SQL = (
    "SELECT 1 FROM information_schema.columns "
    "WHERE table_name = 'bgg_accessories' AND column_name = 'purchase_price_paid'"
)
_BACKFILL_SQL = "UPDATE bgg_accessories SET last_modified = NULL"


async def migrate_accessory_columns(conn) -> bool:
    """Dokłada brakujące kolumny; zwraca True, gdy uruchomiło uzupełnienie danych."""
    had_purchase_columns = (await conn.execute(text(_BACKFILL_MARKER_SQL))).first() is not None
    for statement in _ADD_COLUMNS_SQL:
        await conn.execute(text(statement))
    if had_purchase_columns:
        return False
    await conn.execute(text(_BACKFILL_SQL))
    log_info("🧰 Akcesoria: nowe kolumny zakupu — następny pełny sync pobierze dane prywatne i szczegóły")
    return True


async def init_bgg_accessory_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await migrate_accessory_columns(conn)


async def setup_accessory_scheduler():
    log_info("Scheduler started. Updating BGG accessories every 6 hours.")
    scheduler = AsyncIOScheduler()
    scheduler.add_job(_scheduled_accessories, IntervalTrigger(hours=6), id="update_bgg_accessory_job", replace_existing=True)
    scheduler.start()


async def get_accessory_stats():
    async with AsyncSessionLocal() as session:
        result = await session.execute(text("SELECT COUNT(*) FROM bgg_accessories"))
        count = result.scalar()

        result2 = await session.execute(text("SELECT MAX(last_modified) FROM bgg_accessories"))
        last_update = result2.scalar()

        return {
            "count": count or 0,
            "last_update": str(last_update) if last_update else "n/a"
        }


async def update_bgg_accessories(ctx=jobs.NULL_CTX) -> dict:
    log_info("Inicjalizacja bazy akcesoriów BGG...")
    await init_bgg_accessory_db()

    log_info("Rozpoczynam pobieranie danych z BGG akcesoriów...")
    await fetch_bgg_accessories(USERNAME, ctx=ctx)

    log_success("🎉 Akcesoria BGG zostały zsynchronizowane z bazą danych")
    return {"status": "done"}


async def get_bgg_accessories_changes(since) -> dict:
    """Same zmiany akcesoriów od `since` — patrz `app/changes.py`."""
    return await changes_api.changes(BGGAccessory, "accessory", since, changes_api.row_dict, "accessories")


async def sync_items(ids: list[int]) -> dict:
    """Wybrane akcesoria prosto z BGG do bazy (endpoint `/sync_items`)."""
    return await sync_accessory_items(USERNAME, ids)


async def get_bgg_accessories() -> list:
    async with AsyncSessionLocal() as session:
        result = await session.execute(select(BGGAccessory))
        return [row.__dict__ for row in result.scalars().all()]


async def _scheduled_accessories():
    """Zaplanowany bieg przez rejestr — widoczny w aplikacji, wspólna blokada."""
    await jobs.start("bgg_accessories", trigger="schedule")
