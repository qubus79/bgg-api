# app/jobs.py
"""Rejestr długotrwałych zadań (scrape/update) ze śledzeniem postępu.

Plik jest WSPÓLNY dla games-api / bgg-api / sleeves-api — trzymany jako kopia
w każdym repo (brak infrastruktury pakietowej). Zależy wyłącznie od
`app.database.AsyncSessionLocal`, `app.utils.logging.{log_info, log_error}` oraz
`app.utils.telegram_notify.send_job_failure`, które istnieją w każdym z tych repo.

Idea:
- `register(name, fn)` — rejestruje funkcję aktualizującą,
- `start(name)` — uruchamia ją w tle i NATYCHMIAST wraca (klient nie czeka),
- funkcja dostaje `ctx: JobContext` i raportuje etap/postęp/liczniki
  synchronicznymi metodami (bez await w gorących pętlach),
- `status(name)` / `status_all()` — pełny obraz: etap, ile z ilu, %, ETA,
  liczniki na żywo, wynik lub błąd.

Stan żyje w pamięci (jeden worker uvicorn), a dodatkowo jest zapisywany do
tabeli `job_runs`, żeby przetrwać redeploy Railway.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

from sqlalchemy import text

from app.database import AsyncSessionLocal
from app.utils.logging import log_error, log_info
from app.utils.telegram_notify import SERVICE_NAME, send_job_failure

# Etykiety etapów — serwer wysyła gotowy tekst, aplikacja renderuje go dosłownie,
# więc nowy etap nie wymaga wydania nowej wersji aplikacji.
#
# PO ANGIELSKU, bo trafiają prosto na ekran aplikacji, a ten jest angielski.
# Logi serwera zostają po polsku, jak reszta tego repozytorium.
STAGE_LABELS: dict[str, str] = {
    "queued": "Queued",
    "starting": "Starting",
    "fetch_catalogue": "Fetching catalogue",
    "fetch_details": "Fetching game details",
    "fetch_remote": "Fetching remote data",
    "fetch_private": "Fetching private data",
    "db_sync": "Writing to database",
    "finalizing": "Finalizing",
    "done": "Done",
}

FLUSH_INTERVAL_SECONDS = 5.0
# Dzienne podsumowanie liczy się z `job_runs`, więc historia musi sięgać
# co najmniej doby wstecz. 100 wierszy na zadanie to przy najczęstszym syncu
# (co 3 h) ponad 12 dni zapasu.
KEEP_RUNS_PER_JOB = 100

_CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS job_runs (
    id SERIAL PRIMARY KEY,
    job VARCHAR NOT NULL,
    run_id VARCHAR NOT NULL UNIQUE,
    state VARCHAR NOT NULL,
    trigger VARCHAR,
    stage VARCHAR,
    stage_detail VARCHAR,
    stage_index INTEGER,
    stage_count INTEGER,
    progress_current INTEGER,
    progress_total INTEGER,
    progress_unit VARCHAR,
    counters JSONB,
    started_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ,
    result JSONB,
    error TEXT,
    updated_at TIMESTAMPTZ DEFAULT now()
)
"""

# Trzy serwisy dzielą jedną bazę, a nazwa zadania nie wystarcza do ich
# rozróżnienia: `daily_summary` rejestrują wszystkie trzy. Kolumna dokładana
# idempotentnie, tak samo jak sama tabela — żadne narzędzia migracyjne nie są
# potrzebne, a bgg-api ich nie ma.
_ADD_SERVICE_COLUMN_SQL = "ALTER TABLE job_runs ADD COLUMN IF NOT EXISTS service VARCHAR"

_CREATE_INDEX_SQL = (
    "CREATE INDEX IF NOT EXISTS ix_job_runs_job_started ON job_runs (job, started_at DESC)"
)

_UPSERT_SQL = """
INSERT INTO job_runs (
    job, service, run_id, state, trigger, stage, stage_detail, stage_index, stage_count,
    progress_current, progress_total, progress_unit, counters,
    started_at, finished_at, result, error, updated_at
) VALUES (
    :job, :service, :run_id, :state, :trigger, :stage, :stage_detail, :stage_index, :stage_count,
    :progress_current, :progress_total, :progress_unit, CAST(:counters AS JSONB),
    :started_at, :finished_at, CAST(:result AS JSONB), :error, now()
)
ON CONFLICT (run_id) DO UPDATE SET
    state = EXCLUDED.state,
    stage = EXCLUDED.stage,
    stage_detail = EXCLUDED.stage_detail,
    stage_index = EXCLUDED.stage_index,
    stage_count = EXCLUDED.stage_count,
    progress_current = EXCLUDED.progress_current,
    progress_total = EXCLUDED.progress_total,
    progress_unit = EXCLUDED.progress_unit,
    counters = EXCLUDED.counters,
    finished_at = EXCLUDED.finished_at,
    result = EXCLUDED.result,
    error = EXCLUDED.error,
    updated_at = now()
"""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


@dataclass
class JobRecord:
    """Stan pojedynczego zadania (źródło prawdy trzymane w pamięci procesu)."""

    job: str
    label: str
    state: str = "idle"          # idle | running | succeeded | failed
    run_id: str | None = None
    trigger: str | None = None   # manual | schedule
    stage: str | None = None
    stage_detail: str | None = None
    stage_index: int | None = None
    stage_count: int | None = None
    current: int | None = None
    total: int | None = None
    unit: str | None = None
    counters: dict[str, int] = field(default_factory=dict)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    result: dict | None = None
    error: str | None = None
    last_success_at: datetime | None = None
    persist: bool = True
    cancel_requested: bool = False
    dirty: bool = False
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    task: asyncio.Task | None = None


class JobContext:
    """Uchwyt przekazywany do funkcji aktualizującej.

    WSZYSTKIE metody są synchroniczne — można je wołać w środku ciasnych pętli
    i callbacków `asyncio.gather` bez zamieniania funkcji na async i bez
    dokładania awaitów w gorących ścieżkach.
    """

    def __init__(self, record: JobRecord | None) -> None:
        self._record = record

    @property
    def trigger(self) -> str | None:
        """Skąd przyszło uruchomienie: 'manual' (z aplikacji) albo 'schedule'.

        Bez rekordu (NULL_CTX, wywołanie spoza rejestru) zwraca None, więc
        zadanie zachowa się jak przy harmonogramie — bezpieczniejsza strona.
        """
        return self._record.trigger if self._record else None

    def set_stage(
        self,
        stage: str,
        *,
        total: int | None = None,
        unit: str | None = None,
        detail: str | None = None,
        index: int | None = None,
        count: int | None = None,
    ) -> None:
        record = self._record
        if record is None:
            return
        record.stage = stage
        record.stage_detail = detail
        record.current = 0
        record.total = total
        record.unit = unit
        if index is not None:
            record.stage_index = index
        if count is not None:
            record.stage_count = count
        record.dirty = True
        log_info(f"[job:{record.job}] etap: {STAGE_LABELS.get(stage, stage)}"
                 + (f" (0/{total} {unit or ''})" if total else ""))

    def set_progress(self, current: int, total: int | None = None) -> None:
        record = self._record
        if record is None:
            return
        record.current = current
        if total is not None:
            record.total = total
        record.dirty = True

    def bump(self, n: int = 1) -> None:
        record = self._record
        if record is None:
            return
        record.current = (record.current or 0) + n
        record.dirty = True

    def set_detail(self, text_value: str | None) -> None:
        record = self._record
        if record is None:
            return
        record.stage_detail = text_value
        record.dirty = True

    def set_counters(self, **values: int) -> None:
        """Nadpisuje liczniki na żywo, np. set_counters(added=3, updated=12)."""
        record = self._record
        if record is None:
            return
        record.counters.update({k: v for k, v in values.items() if v is not None})
        record.dirty = True

    def add_counter(self, name: str, n: int = 1) -> None:
        record = self._record
        if record is None:
            return
        record.counters[name] = record.counters.get(name, 0) + n
        record.dirty = True

    @property
    def cancelled(self) -> bool:
        record = self._record
        return bool(record and record.cancel_requested)


NULL_CTX = JobContext(None)

_JOBS: dict[str, JobRecord] = {}
_FUNCS: dict[str, Callable[..., Any]] = {}
_LAST_UPDATE_FNS: dict[str, Callable[[], Any]] = {}


def register(
    name: str,
    fn: Callable[..., Any],
    *,
    label: str | None = None,
    last_update_fn: Callable[[], Any] | None = None,
    stage_count: int | None = None,
    persist: bool = True,
) -> None:
    """Rejestruje zadanie. `fn` może (ale nie musi) przyjmować argument `ctx`."""
    record = _JOBS.get(name)
    if record is None:
        record = JobRecord(job=name, label=label or name)
        _JOBS[name] = record
    record.label = label or record.label
    record.persist = persist
    if stage_count is not None:
        record.stage_count = stage_count
    _FUNCS[name] = fn
    if last_update_fn is not None:
        _LAST_UPDATE_FNS[name] = last_update_fn


async def _call(fn: Callable[..., Any], ctx: JobContext, kwargs: dict) -> Any:
    """Woła funkcję aktualizującą, przekazując `ctx` tylko gdy go przyjmuje.

    Dzięki temu można rejestrować funkcje jeszcze nieoinstrumentowane —
    zadziałają, po prostu bez raportowania postępu.
    """
    try:
        accepts_ctx = "ctx" in inspect.signature(fn).parameters
    except (TypeError, ValueError):
        accepts_ctx = False
    if accepts_ctx:
        return await fn(ctx=ctx, **kwargs)
    return await fn(**kwargs)


async def start(name: str, trigger: str = "manual", **kwargs: Any) -> tuple[JobRecord, bool]:
    """Uruchamia zadanie w tle. Zwraca (rekord, czy_przyjęto).

    Gdy zadanie już biegnie → (rekord trwającego biegu, False); nie startuje
    drugiego. Sprawdzenie i ustawienie stanu jest synchroniczne (bez await
    pomiędzy), więc na jednowątkowej pętli zdarzeń jest atomowe.
    """
    record = _JOBS.get(name)
    if record is None:
        raise KeyError(name)

    if record.state == "running":
        return record, False

    record.state = "running"
    record.run_id = uuid.uuid4().hex
    record.trigger = trigger
    record.started_at = _utcnow()
    record.finished_at = None
    record.stage = "queued"
    record.stage_detail = None
    record.stage_index = None
    record.current = None
    record.total = None
    record.unit = None
    record.counters = {}
    record.result = None
    record.error = None
    record.cancel_requested = False
    record.dirty = True

    record.task = asyncio.create_task(_runner(name, record, kwargs))
    log_info(f"▶️ Job '{name}' wystartował (trigger={trigger}, run_id={record.run_id})")
    return record, True


async def run_foreground(name: str, trigger: str = "manual", **kwargs: Any) -> dict:
    """Uruchamia zadanie i CZEKA na wynik — dla starych, synchronicznych endpointów.

    Dzięki temu stare ścieżki zachowują dotychczasowe zachowanie i odpowiedź,
    a jednocześnie współdzielą blokadę z nowym mechanizmem (brak równoległych
    scrape'ów).
    """
    record, accepted = await start(name, trigger=trigger, **kwargs)
    if not accepted:
        return {"status": "already_running", "job": name, "run_id": record.run_id}
    if record.task is not None:
        await asyncio.shield(record.task)
    if record.state == "succeeded":
        return record.result or {"status": "ok"}
    if record.result is not None:
        return record.result   # porażka zgłoszona wynikiem — oddajemy go w całości
    return {"status": "failed", "error": record.error}


async def request_cancel(name: str) -> JobRecord:
    """Kooperatywne anulowanie — funkcja sama sprawdza `ctx.cancelled`."""
    record = _JOBS.get(name)
    if record is None:
        raise KeyError(name)
    if record.state == "running":
        record.cancel_requested = True
        record.dirty = True
        log_info(f"⛔ Zgłoszono anulowanie job '{name}'")
    return record


_FAILED_STATUSES = ("failed", "error")


def _reported_failure(result: dict) -> str | None:
    """Opis porażki zgłoszonej wynikiem (`status` = failed/error), inaczej None."""
    if str(result.get("status") or "").lower() not in _FAILED_STATUSES:
        return None
    for key in ("error", "note"):
        if result.get(key):
            return str(result[key])
    return "job reported status=failed"


async def _runner(name: str, record: JobRecord, kwargs: dict) -> None:
    ctx = JobContext(record)
    flusher = asyncio.create_task(_flush_loop(record))
    reported_error: str | None = None
    try:
        async with record.lock:
            ctx.set_stage("starting")
            result = await _call(_FUNCS[name], ctx, kwargs)
        if isinstance(result, dict):
            record.result = result
        elif result is not None:
            record.result = {"result": str(result)}
        else:
            record.result = {"status": "ok"}
        reported_error = _reported_failure(record.result)
        if reported_error is not None:
            # Funkcja złapała błąd sama i zwróciła wynik zamiast rzucić — to
            # nadal porażka: bez zmiany last_success_at. Powiadomienie wysłało
            # samo zadanie, więc ogólnego o awarii już nie dokładamy.
            record.state = "failed"
            record.error = reported_error
            record.stage = "done"
            record.stage_detail = None
            log_error(f"❌ Job '{name}' zgłosił porażkę: {record.error}")
        else:
            record.state = "succeeded"
            record.last_success_at = _utcnow()
            record.stage = "done"
            record.stage_detail = None
            if record.total:
                record.current = record.total   # domknij pasek na 100%
            log_info(f"✅ Job '{name}' zakończony: {record.result}")
    except asyncio.CancelledError:
        record.state = "failed"
        record.error = "cancelled"
        log_error(f"⛔ Job '{name}' anulowany")
    except Exception as exc:  # noqa: BLE001 — awaria zawsze ma wylądować jako 'failed'
        record.state = "failed"
        record.error = f"{type(exc).__name__}: {exc}"
        log_error(f"❌ Job '{name}' nie powiódł się: {record.error}")
    finally:
        record.finished_at = _utcnow()
        record.dirty = True
        flusher.cancel()
        await _flush(record)
        if record.state == "failed" and reported_error is None:
            await _notify_failure(record)
        await _prune(name)


# --- Serializacja -----------------------------------------------------------

def _serialize(record: JobRecord) -> dict:
    """Buduje JobStatus. Pola pochodne (%, tempo, ETA) liczone są TUTAJ,
    a nie trzymane w rekordzie — zero kosztu w pętli, zawsze aktualne."""
    now = _utcnow()

    elapsed = None
    if record.started_at:
        end = record.finished_at or now
        elapsed = round(max(0.0, (end - record.started_at).total_seconds()), 1)

    percent = None
    if record.total and record.total > 0 and record.current is not None:
        percent = round(min(100.0, record.current / record.total * 100), 1)

    rate = None
    eta = None
    if record.state == "running" and elapsed and elapsed > 1 and record.current:
        rate = round(record.current / elapsed, 2)
        if rate > 0 and record.total and record.total > record.current:
            eta = int((record.total - record.current) / rate)

    progress = None
    if record.current is not None or record.total is not None:
        progress = {
            "current": record.current or 0,
            "total": record.total,
            "unit": record.unit,
            "percent": percent,
        }

    return {
        "job": record.job,
        "label": record.label,
        "state": record.state,
        "run_id": record.run_id,
        "trigger": record.trigger,
        "stage": record.stage,
        "stage_label": STAGE_LABELS.get(record.stage or "", record.stage),
        "stage_detail": record.stage_detail,
        "stage_index": record.stage_index,
        "stage_count": record.stage_count,
        "progress": progress,
        "counters": record.counters or None,
        "elapsed_seconds": elapsed,
        "rate_per_second": rate,
        "eta_seconds": eta,
        "started_at": _iso(record.started_at),
        "finished_at": _iso(record.finished_at),
        "duration_seconds": elapsed if record.finished_at else None,
        "result": record.result,
        "error": record.error,
        "last_success_at": _iso(record.last_success_at),
        "cancel_requested": record.cancel_requested,
    }


async def _data_last_update(name: str) -> str | None:
    fn = _LAST_UPDATE_FNS.get(name)
    if fn is None:
        return None
    try:
        value = await fn()
        if isinstance(value, dict):
            value = value.get("last_update")
        if value in (None, "", "n/a"):
            return None
        return str(value)
    except Exception as exc:  # noqa: BLE001 — świeżość danych to dodatek, nie może wywalić statusu
        log_error(f"⚠️ Nie udało się odczytać last_update dla '{name}': {exc}")
        return None


async def status(name: str) -> dict:
    record = _JOBS.get(name)
    if record is None:
        raise KeyError(name)
    data = _serialize(record)
    data["data_last_update"] = await _data_last_update(name)
    return data


async def status_all() -> list[dict]:
    out = []
    for name in _JOBS:
        out.append(await status(name))
    return out


# --- Trwałość ---------------------------------------------------------------

async def _notify_failure(record: JobRecord) -> None:
    """Wysyła powiadomienie o nieudanym zadaniu.

    To JEDYNE miejsce, w którym awaria trafia na Telegram — łapie zadania
    wszystkich trzech serwisów, tak samo z harmonogramu jak z aplikacji.
    Bez dławienia: każda awaria to osobna wiadomość.

    Nieudana wysyłka nie może wywrócić zadania ani nadpisać pierwotnego błędu,
    stąd własny `except`.
    """
    try:
        await send_job_failure(
            record.job,
            record.error or "brak szczegółów",
            trigger=record.trigger or "?",
            started_at=record.started_at,
            finished_at=record.finished_at,
        )
    except Exception as exc:  # noqa: BLE001 — powiadomienie jest dodatkiem, nie zadaniem
        log_error(f"⚠️ Nie udało się powiadomić o awarii job '{record.job}': {exc}")


async def _flush_loop(record: JobRecord) -> None:
    """Zapisuje stan do bazy najwyżej co FLUSH_INTERVAL_SECONDS (nie co grę)."""
    try:
        while True:
            await asyncio.sleep(FLUSH_INTERVAL_SECONDS)
            if record.dirty:
                await _flush(record)
    except asyncio.CancelledError:
        return


async def _flush(record: JobRecord) -> None:
    if not record.persist or not record.run_id:
        record.dirty = False
        return
    record.dirty = False
    params = {
        "job": record.job,
        "service": SERVICE_NAME,
        "run_id": record.run_id,
        "state": record.state,
        "trigger": record.trigger,
        "stage": record.stage,
        "stage_detail": (record.stage_detail or "")[:500] or None,
        "stage_index": record.stage_index,
        "stage_count": record.stage_count,
        "progress_current": record.current,
        "progress_total": record.total,
        "progress_unit": record.unit,
        "counters": json.dumps(record.counters or {}, default=str),
        "started_at": record.started_at,
        "finished_at": record.finished_at,
        "result": json.dumps(record.result, default=str) if record.result is not None else None,
        "error": record.error,
    }
    try:
        async with AsyncSessionLocal() as session:
            await session.execute(text(_UPSERT_SQL), params)
            await session.commit()
    except Exception as exc:  # noqa: BLE001 — zapis stanu nie może przerwać samego zadania
        log_error(f"⚠️ Nie udało się zapisać stanu job '{record.job}': {exc}")


async def _prune(name: str) -> None:
    """Zostawia najnowsze `KEEP_RUNS_PER_JOB` przebiegów tego zadania.

    Zawężone do serwisu, bo nazwa zadania nie zawsze go identyfikuje:
    `daily_summary` rejestrują wszystkie trzy usługi, więc bez tego budżet stu
    wierszy dzieliłby się na trzy i historia byłaby krótsza, niż zakłada
    dzienne podsumowanie.
    """
    record = _JOBS.get(name)
    if record is None or not record.persist:
        return
    try:
        async with AsyncSessionLocal() as session:
            await session.execute(
                text(
                    "DELETE FROM job_runs WHERE job = :job "
                    "  AND coalesce(service, :service) = :service AND id NOT IN ("
                    "  SELECT id FROM job_runs WHERE job = :job "
                    "    AND coalesce(service, :service) = :service "
                    "  ORDER BY started_at DESC NULLS LAST LIMIT :keep)"
                ),
                {"job": name, "service": SERVICE_NAME, "keep": KEEP_RUNS_PER_JOB},
            )
            await session.commit()
    except Exception as exc:  # noqa: BLE001
        log_error(f"⚠️ Nie udało się wyczyścić historii job '{name}': {exc}")


async def init_jobs_table() -> None:
    """Tworzy tabelę i porządkuje stan po restarcie procesu.

    Każdy wiersz zostawiony w stanie 'running' oznacza, że proces padł w trakcie
    (redeploy Railway) — przepisujemy go na 'failed', inaczej aplikacja
    odpytywałaby w nieskończoność o zadanie, które już nie istnieje.

    WYŁĄCZNIE własne zadania. Trzy serwisy dzielą jedną bazę, więc bez tego
    ograniczenia redeploy jednego oznaczałby jako „przerwane" zadania dwóch
    pozostałych — także te, które w tej chwili spokojnie biegną.
    """
    # Rejestr jest wypełniony, bo `register_jobs()` woła się przed tą funkcją
    # we wszystkich trzech repo. Gdyby jednak był pusty, tabela i tak ma powstać
    # — samo porządkowanie zostaje wtedy pominięte.
    known = list(_JOBS)

    try:
        async with AsyncSessionLocal() as session:
            await session.execute(text(_CREATE_TABLE_SQL))
            await session.execute(text(_ADD_SERVICE_COLUMN_SQL))
            await session.execute(text(_CREATE_INDEX_SQL))
            await session.commit()

            if not known:
                log_error("⚠️ init_jobs_table(): brak zarejestrowanych zadań, pomijam porządki.")
                return

            await session.execute(
                text(
                    "UPDATE job_runs SET state = 'failed', "
                    "error = 'interrupted: server restart', finished_at = now() "
                    "WHERE state = 'running' AND job = ANY(:jobs) "
                    "  AND coalesce(service, :service) = :service"
                ),
                {"jobs": known, "service": SERVICE_NAME},
            )
            await session.commit()

            rows = (
                await session.execute(
                    text(
                        "SELECT DISTINCT ON (job) job, run_id, state, trigger, stage, "
                        "stage_detail, stage_index, stage_count, progress_current, "
                        "progress_total, progress_unit, counters, started_at, finished_at, "
                        "result, error FROM job_runs "
                        "WHERE job = ANY(:jobs) AND coalesce(service, :service) = :service "
                        "ORDER BY job, started_at DESC NULLS LAST"
                    ),
                    {"jobs": known, "service": SERVICE_NAME},
                )
            ).mappings().all()

            # Ostatni UDANY przebieg każdego zadania — osobno, bo najnowszy
            # wiersz bywa nieudany. Starsze wiersze mogły zapisać porażkę
            # zgłoszoną wynikiem jako 'succeeded' — tych nie liczymy.
            success_rows = (
                await session.execute(
                    text(
                        "SELECT DISTINCT ON (job) job, finished_at FROM job_runs "
                        "WHERE job = ANY(:jobs) AND coalesce(service, :service) = :service "
                        "  AND state = 'succeeded' AND finished_at IS NOT NULL "
                        "  AND lower(coalesce(result->>'status', '')) <> ALL(:failed) "
                        "ORDER BY job, finished_at DESC"
                    ),
                    {"jobs": known, "service": SERVICE_NAME, "failed": list(_FAILED_STATUSES)},
                )
            ).mappings().all()
        last_success = {row["job"]: row["finished_at"] for row in success_rows}

        for row in rows:
            record = _JOBS.get(row["job"])
            if record is None:
                continue
            record.state = row["state"]
            record.run_id = row["run_id"]
            record.trigger = row["trigger"]
            record.stage = row["stage"]
            record.stage_detail = row["stage_detail"]
            record.stage_index = row["stage_index"]
            record.stage_count = row["stage_count"] or record.stage_count
            record.current = row["progress_current"]
            record.total = row["progress_total"]
            record.unit = row["progress_unit"]
            record.counters = dict(row["counters"] or {})
            record.started_at = row["started_at"]
            record.finished_at = row["finished_at"]
            record.result = row["result"]
            record.error = row["error"]
            record.last_success_at = last_success.get(row["job"])

        log_info(f"🗂️ Rejestr zadań gotowy ({len(_JOBS)} zadań, {len(rows)} wpisów historii).")
    except Exception as exc:  # noqa: BLE001 — brak trwałości nie może zablokować startu API
        log_error(f"⚠️ Nie udało się zainicjalizować tabeli job_runs: {exc}")
