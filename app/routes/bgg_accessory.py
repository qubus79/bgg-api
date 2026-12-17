# app/routes/bgg_accessory.py

from datetime import datetime

from fastapi import APIRouter
from pydantic import BaseModel
from app import jobs
from app.tasks import bgg_accessory

router = APIRouter(prefix="/bgg_accessories", tags=["BGG Accessories"])

@router.get("/health")
async def health():
    return {"status": "ok"}

@router.get("/stats")
async def stats():
    return await bgg_accessory.get_accessory_stats()

@router.post("/update")
async def update_bgg_accessories():
    return await jobs.run_foreground("bgg_accessories")

@router.get("/")
async def get_bgg_accessories():
    return await bgg_accessory.get_bgg_accessories()


@router.get("/changes")
async def get_bgg_accessories_changes(since: datetime):
    """Same zmiany akcesoriów od `since` — `accessories`, `removed`, `total`, `cursor`."""
    return await bgg_accessory.get_bgg_accessories_changes(since)


class SyncItemsRequest(BaseModel):
    ids: list[int]


@router.post("/sync_items")
async def sync_items(request: SyncItemsRequest):
    """Synchronizacja wybranych akcesoriów z BGG — od razu, po edycji kolekcji
    w aplikacji. Zwraca `accessories` (kształt jak `GET /`), `removed` (zawsze
    puste — niczego nie usuwa) i `skipped_removals` (nieznane prywatnemu API)."""
    return await bgg_accessory.sync_items(request.ids)
