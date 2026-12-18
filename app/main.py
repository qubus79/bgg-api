# app/main.py

from fastapi import FastAPI, Request, Depends
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app import jobs
from app.database import engine, Base, get_db
from app.job_routes import router as jobs_router
from app.jobs_registry import register_jobs
from app.routes.bgg_game import router as games_router
from app.routes.bgg_accessory import router as accessories_router
from app.routes.bgg_hotness import router as hotness_router
from app.routes.bgg_plays import router as plays_router
from app.models.bgg_game import BGGGame
from app.models.bgg_accessory import BGGAccessory
from app.models.bgg_hotness import BGGHotGame
from app.models.bgg_hotness import BGGHotPerson
from app.tasks.bgg_game import init_bgg_db, setup_scheduler
from app.tasks.bgg_accessory import init_bgg_accessory_db, setup_accessory_scheduler
from app.tasks.bgg_hotness import setup_hotness_scheduler
from app.tasks.daily_summary import setup_daily_summary_scheduler
from app.tasks.bgg_plays import setup_plays_scheduler
from app.utils.logging import log_info

app = FastAPI()

# Tworzenie tabel w bazie danych. Nowe kolumny kolekcji dokładamy od razu
# przy starcie — `/bgg_collection` czyta je wszystkie, więc bez nich odpowiadał
# 500 aż do pierwszej aktualizacji kolekcji.
async def create_tables():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await init_bgg_db()
    # Nowe kolumny akcesoriów też od razu — `/bgg_accessories/` czyta wszystkie.
    await init_bgg_accessory_db()

# Inicjalizacja aplikacji i schedulerów
@app.on_event("startup")
async def startup_event():
    await create_tables()
    register_jobs()
    await jobs.init_jobs_table()
    await setup_scheduler()
    await setup_accessory_scheduler()
    await setup_hotness_scheduler()
    await setup_plays_scheduler()
    await setup_daily_summary_scheduler()
    log_info("✅ Application started and all schedulers initialized.")

# Rejestracja routerów
app.include_router(games_router)
app.include_router(accessories_router)
app.include_router(hotness_router)
app.include_router(plays_router)
app.include_router(jobs_router)

# Główny endpoint z podsumowaniem
@app.get("/")
async def read_root(db: AsyncSession = Depends(get_db)):
    games = (await db.execute(select(BGGGame))).scalars().all()
    accessories = (await db.execute(select(BGGAccessory))).scalars().all()
    hotness_games = (await db.execute(select(BGGHotGame))).scalars().all()
    hotness_people = (await db.execute(select(BGGHotPerson))).scalars().all()

    return {
        "message": "BGG API is running!",
        "status": "ok",
        "bgg_games_count": len(games),
        "bgg_accessories_count": len(accessories),
        "hotness_games_count": len(hotness_games),
        "hotness_people_count": len(hotness_people),
    }

# Własny handler 404
@app.exception_handler(404)
async def not_found_handler(request: Request, exc):
    return JSONResponse(
        status_code=404,
        content={"error": "Resource not found", "status": "fail"}
    )
