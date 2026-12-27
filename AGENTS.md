# AGENTS.md

## Projekt BGA — zasady wspólne

> Ta sekcja jest **identyczna** w `AGENTS.md` wszystkich 4 repo (BoardGamesApp, games-api, bgg-api,
> sleeves-api) — ten sam wzorzec co identyczne kopie `app/jobs.py`. Przy zmianie zaktualizuj ją
> we wszystkich 4 plikach (skopiuj całą sekcję i sprawdź `diff`). Zasady tego repo są niżej.

### Projekt

| Repo (GitHub) | Ścieżka na Macu | Co to | Technologia | Wdrożenie |
|---|---|---|---|---|
| `qubus79/BoardGamesApp` | `/Users/pawel/Developer/apps/BoardGameApp/xcode/BoardGamesApp` | aplikacja iOS (iPhone + iPad), widget, Live Activity | SwiftUI + Core Data, iOS 26 | Xcode na Macu użytkownika |
| `qubus79/games-api` | `/Users/pawel/Developer/apps/BoardGameApp/games-api` | premiery Znad Planszy, kalendarz Planszeo, The Shelf (Discord), przesyłki Parcel/Ship24, łączenie ocen, ręczne linki BGG | FastAPI, async SQLAlchemy, Postgres | Railway |
| `qubus79/bgg-api` | `/Users/pawel/Developer/apps/BoardGameApp/bgg-api` | kolekcja BGG, akcesoria, Hotness, plays | FastAPI | Railway |
| `qubus79/sleeves-api` | `/Users/pawel/Developer/apps/BoardGameApp/sleeves-api` | rozmiary i paczki koszulek, wymagania koszulek z BGG | FastAPI | Railway |

- Trzy serwery mają **jedną wspólną bazę Postgres** na Railway (`job_runs.service` rozróżnia
  serwisy). `app/jobs.py`, `app/utils/daily_summary.py`, `app/utils/telegram_notify.py` to kopie
  utrzymywane identycznie we wszystkich trzech repo (szczegóły w `games-api/AGENTS.md`).
- Railway wdraża serwery **automatycznie z `main`** — push na `main` repo API to wdrożenie produkcyjne.
- Planszeo pobiera **program na Macu użytkownika** (`games-api/tools/planszeo-mac/`, cron co 6 h),
  bo planszeo.pl wpuszcza bez weryfikacji tylko połączenia z Polski. Telefon pobiera tylko jako zapas.
- Zewnętrzne źródła: BGG (XML API, strona, `api.geekdo.com`), Znad Planszy, Planszeo, The Shelf
  (Discord), Parcel (parcelapp.net), Ship24, Telegram (powiadomienia o błędach).
- Aktualna wersja aplikacji: `MARKETING_VERSION` w `BoardGamesApp.xcodeproj/project.pbxproj`
  i pierwszy wpis `BoardGamesApp/Resources/CHANGELOG.md`.

### Zespół i współpraca z użytkownikiem

- Zespół agentów w Orca albo w Herdr (projekt-folder `BoardGameApp`; każdy zespół ma własne worktree —
  Herdr: `/Users/pawel/Developer/herdr/worktrees/<repo>`, zasady `.zespol/BoardGameApp/zasady-herdr.md`):
  **Lider projektu** i 4 workery, każdy w swoim repo.
  Użytkownik rozmawia tylko z Liderem. Worker zmienia wyłącznie swoje repo; zmiany przekrojowe
  (API ↔ aplikacja) planuje Lider — najpierw kontrakt (endpoint, pola, kody błędów), potem zlecenia.
- Użytkownik pisze po polsku — **odpowiadaj po polsku**. Teksty w UI aplikacji po angielsku,
  komentarze w kodzie po polsku (jak w edytowanym pliku).
- Użytkownik sam sprawdza aplikację na **iPhonie** (Xcode na Macu) — **nie używa symulatora**.
  Testy na telefonie robi według instrukcji i wkleja logi z konsoli Xcode.
- Agent nie ma dostępu do sesji BGG użytkownika w przeglądarce. Adresy zapytań strony BGG (zakładka
  Network) podaje użytkownik — tylko URL i Response.
- „Wytłumacz”, „nic nie zmieniaj na razie” = **nie zmieniaj kodu**, tylko wyjaśnij. Przy pracy
  graficznej i większych decyzjach: najpierw propozycja, wdrożenie po akceptacji.
- **Prawdziwe rozwiązanie zamiast obejścia** — bez dodatkowych pól na obejście problemu (np. `…Minutes`
  zamiast zmiany typu pola) i bez „błędnych, przyciętych danych”.
- Gdy wynik zależy od decyzji (kilka sensownych dróg, ryzyko dla danych), przedstaw opcje
  z rekomendacją i zapytaj — nie zgaduj.
- Raport po każdej zmianie: co zmienione, co **sprawdzone** (i jak), co **niesprawdzone**,
  co użytkownik ma zrobić (krok po kroku). Zawsze jasno, czego nie zbudowano i nie przetestowano.
- Propozycje pominięte na życzenie — nie przypominać (lista w `games-api/docs/to-verify.md`).

### Zasady pracy (obowiązkowe przy każdej zmianie)

- **Weryfikuj, nie zgaduj.** Przed użyciem jakiejkolwiek nazwy (pole, typ, funkcja, etykieta
  parametru, przypadek enuma, asset, klucz, kolumna, endpoint, ustawienie) otwórz deklarację
  i sprawdź pisownię i typ.
- **Najpierw diagnoza, potem poprawka.** Gdy przyczyna nie wynika jednoznacznie z kodu, testu
  albo logu: dodaj tymczasowe logowanie (wyraźnie oznaczone `TYMCZASOWE`), poproś o log, dopiero
  wtedy naprawiaj. Po diagnozie usuń logowanie.
- **API zewnętrzne** sprawdzaj w dokumentacji albo na żywych odpowiedziach. Nie testuj adresów na
  ślepo. Gdy nie znasz adresu — poproś użytkownika o adresy z zakładki Network (tylko URL
  i Response, **nigdy nagłówki ani ciasteczka**). Zewnętrzne API zmieniają się bez zapowiedzi
  (BGG 11–12.2026: nowe endpointy previews, ścieżki mediów w liczbie pojedynczej).
- Kod bazodanowy serwerów sprawdzaj na **tymczasowym Postgresie** (przepis w `games-api/AGENTS.md`)
  i podawaj prawdziwy wynik; gdzie Postgresa nie ma (Mac użytkownika — nie instalować), napisz
  w raporcie „niesprawdzone na prawdziwej bazie”. Czasy zmian dla `/…/changes` zawsze czasem bazy,
  nic nie może się prześlizgnąć (szczegóły w `AGENTS.md` każdego serwera).
- **Dokumentacja:** każda zmiana architektury → aktualizuj `AGENTS.md` danego repo (zwięźle, stan
  obecny, bez historii). Sprawy do sprawdzenia przez użytkownika i propozycje →
  `games-api/docs/to-verify.md` (po sprawdzeniu usuwać).
- **Git:** praca na gałęzi `bga/<NNN>-<opis>` w swoim repo; commit z pierwszą linią po angielsku
  (co i dlaczego), w treści — co zweryfikowano. **Bez merge'a do `main`, pusha i wdrożenia**, dopóki
  Lider nie przekaże zgody użytkownika po kontroli. Nie dodawaj plików hurtem (`git add -A`) —
  tylko te, które zmieniłeś.

### Bezpieczeństwo i granice (bezwzględne)

- **Ciasteczka i sesje:** nigdy nie proś o wartości ciasteczek, sesji ani nagłówków autoryzacji
  i nie używaj ich, nawet gdy użytkownik je wklei. Proś tylko o URL i treść odpowiedzi
  (Payload/Response).
- **Sekrety tylko w Railway Variables / Keychain:** `PLANSZEO_IMPORT_KEY` (Railway, `config.json`
  programu Planszeo na Macu z chmod 600, Keychain iPhone'a), `PARCEL_API_KEY`, `SHIP24_API_KEY`,
  token Discord (tylko Railway). Nie wklejać do rozmowy, repo, logów, zleceń ani raportów.
  `BGG_AUTH_TOKEN` w games-api pusty w repo. `BGGSecrets` w aplikacji ma zakodowane tokeny —
  świadoma decyzja użytkownika, nie powielać.
- Token BGG `authToken` (oznaczenia previews) — **tylko w pamięci, nigdy w logach**.
- **Bez obchodzenia zabezpieczeń:** żadnego losowania czasu, rotacji tokenów, obchodzenia limitów,
  podszywania się pod przeglądarkę; **nie obchodzić weryfikacji Planszeo** (Turnstile).
  Blokad sieci i odmów systemu uprawnień też nie obchodzić — poprosić o zgodę.
- Wyjątek „zmienne bezpośrednio w kodzie” dotyczy WYŁĄCZNIE osobnego skryptu Notion
  `premiery_import_fixed.py`, nie tych repo.

### Kluczowe decyzje produktowe (obowiązują)

- **BGG id premiery Znad Planszy wyłącznie z sekcji „Linki” strony ZP + ręcznie** (`PUT /bgg-links`:
  „Find on BGG” / „Fix BGG link”) — bez zgadywania z reszty strony (pomiar 2026-12-02: 328 zgadnięć,
  0 trafnych). To samo dla linku do kampanii. Po ręcznym nadaniu id premiera przejmuje ocenę gry
  z Planszeo.
- **BGG id gry Planszeo ze zbiórki** (ten sam klucz kampanii co kampania The Shelf / BGG) dostaje
  **tylko gra podstawowa („Gra podstawowa”), która jest sama w swojej zbiórce** — zbiórka sprzedaje
  też dodatki i akcesoria. Ta sama reguła na serwerze (games-api `match_campaign`) i w aplikacji
  (`BGGConnect.campaignBggId`). Pozostałe gry → „Find on BGG”.
- **Łączenie premier Znad Planszy ↔ Planszeo wyłącznie po BGG id** — tytuły są zawodne. Gra bez BGG
  id to osobna pozycja aż do „Find on BGG” (`PUT /bgg-links`); filtr „Without BGG ID” w trzech
  listach pomaga je znaleźć. Synchronizacja ocen też tylko po BGG id (`app/interest_link.py`,
  nowsza ocena wygrywa). Bez synchronizacji par po tytule.
- Wspólna lista premier: **jedna karta na grę** — BGG id + zgodny tytuł; wszystkie daty sluga
  Planszeo razem; różne tytuły z jednym id → osobne karty „Shared BGG ID” + „Fix BGG link”; różne
  produkty Planszeo osobno. Ocena tylko w obrębie karty (karta pokazuje mocniejszą z ocen członków —
  niezależnie od „Source First”). Pierwszeństwo decyduje o tytule, okładce, dacie/sekcji (najbliższy
  nadchodzący termin), sortowaniu i otwieranych szczegółach. Lista samej Znad Planszy: 1 karta =
  1 premiera.
- Format dat: zawsze angielski, `AppDate` („05 November 2026”).
- Ikony sekcji: gotowe PNG od użytkownika (Sleeving, Packs, Add-ons) w `Assets.xcassets/Section_*`,
  **bez generatorów w repo**; Hotness 🔥, Campaigns „All” 🚀, Backed 📦 — systemowe emoji.
  To wygląd Classic; w nowym wyglądzie ikony sekcji to tylko SF Symbols (bez własnych rysunków i emoji;
  logo źródeł i ikona Sleeve Mode zostają), a ikona przed tytułem ekranu to opcja, domyślnie wyłączona.
  W Classic ikona sekcji jest przed tytułem zawsze. Tytuły: „My Games”, „My Accessories”.
- Brak obrazka gry: zawsze `no_image_placeholder` (także przy błędzie wczytania i dla zastępczego
  obrazka BGG „No image available” — `AppStyle.coverURL`; wzorzec `pic1657689` niezweryfikowany).
- Liczby z serwera w polach Core Data: czas gry `Integer 32` (pełna wartość — BGG ma gry z 60 000 min).
  Pozostałe pola `Int16/Int32(clamping:)` — **użytkownik zdecydował zostawić bez zmian**.
- Przesyłki: Parcel to źródło główne, Ship24 tylko najnowszy status (limit 10 nowych przesyłek
  w miesiącu; odbiór nie zwalnia limitu). Z Parcel numer usuwa się ręcznie.

### Otwarte sprawy

Wszystkie otwarte sprawdzenia i propozycje (aplikacja i serwery) są w `games-api/docs/to-verify.md`
— nie zaczynaj propozycji „do decyzji” bez zgody użytkownika.

---

# Guide for agentic coding assistants in this repo

This repository is a FastAPI backend for BoardGameGeek collection/hotness data.
Use this guide to follow existing conventions and avoid guessing about tooling.

----------------------------------------
Project overview
----------------------------------------
- App entrypoint: app/main.py
- Async stack: FastAPI + SQLAlchemy async + httpx
- Schedulers: APScheduler tasks in app/tasks
- Scrapers: app/scraper (BGG XML/JSON)
- DB: PostgreSQL (SQLAlchemy models in app/models)
- Deploy: Railway (app + Postgres are on Railway)

----------------------------------------
Build, run, lint, test
----------------------------------------
There is no dedicated build step; this is a Python service.

Uruchomienie lokalne: `uv run --python 3.14.7 --no-project --with-requirements requirements.txt uvicorn app.main:app --reload` (wymaga prawdziwego `DATABASE_URL`).

Linting:
- No linter configured in repo (no ruff/flake8/black config found).
- Do not invent lint commands. If you add a linter, document it here.

Testing:
- pytest, tests live in tests/. No pytest.ini or tox.ini. Test deps are in
  requirements-dev.txt (`-r requirements.txt` + pytest); run through uv:
  DATABASE_URL="postgresql+asyncpg://u:p@localhost/db" uv run --python 3.14.7 --no-project --with-requirements requirements-dev.txt python -m pytest -q
- Python 3.14.7 jest już w uv — nie instaluj innego; wersja Pythona na Railway nieprzypięta.
- app/database.py requires DATABASE_URL to be set at import; any dummy URL works.
- requirements.txt pins `==` the versions uv resolves; bump them deliberately.
- Tests here do not touch the network or a real database. BGG is unreachable
  from CI, so scraper tests work on recorded response samples.

Pojedynczy test: to samo polecenie + `tests/test_x.py::test_name` albo `-k name`.

----------------------------------------
Environment and deployment
----------------------------------------
Deployment is on Railway. The PostgreSQL database is also hosted on Railway.
Expect production config to be set via Railway environment variables.

Key environment variables used in code:
- DATABASE_URL (SQLAlchemy async connection string)
- TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID (notifications)
- TELEGRAM_NOTIFY_SUCCESS (default false; true restores a message after every run)
- TELEGRAM_DAILY_SUMMARY (default true) / TELEGRAM_SUMMARY_HOUR (default 23, Europe/Warsaw)
- BGG_USERNAME / BGG_PASSWORD (private collection access)
- BGG_API_TOKEN (optional for BGG XML API)
- BGG_PRIVATE_USER_ID
- BGG_SESSION_CACHE_TTL_SECONDS
- BGG_LOGIN_URL
- REDIS_URL (optional, enables Redis-backed session cache)
- BGG_HASH_REDIS_URL / BGG_HASH_REDIS_PASSWORD / BGG_HASH_REDIS_DB (dedicated Redis instance for collection/detail hashes; keeps the hash cache separate from `session_store`)
- USER_AGENT (plays scraper)
- BGG_USER_AGENT (collection/accessory/hotness scrapers; default neutral app name, no e-mail)
- BGG_PLAYS_DELAY_SECONDS
- BGG_PLAYS_SHOWCOUNT
- BGG_PLAYS_SYNC_HOURS
- HTTP2 (hotness/accessory scrapers)

----------------------------------------
Code style and conventions
----------------------------------------
Imports and structure:
- Group imports as: standard library, third-party, then app-local.
- Prefer explicit imports over wildcard imports.
- Keep router modules thin; move heavy logic to app/tasks or app/scraper.

Formatting:
- The repo does not enforce an auto-formatter. Keep formatting consistent
  with existing files (PEP 8-ish, 4 spaces, readable line lengths).
- Use blank lines to separate logical blocks and top-level sections.

Typing and annotations:
- Use type hints where practical; most code uses Optional, Dict, Any.
- Prefer `Optional[T]` or `T | None` in new code, matching nearby style.
- Use precise types for function signatures in services/scrapers.

Naming:
- snake_case for functions, variables, and module names.
- PascalCase for classes (SQLAlchemy models, helpers).
- UPPER_SNAKE_CASE for constants (URLs, defaults).

Async patterns:
- Use async functions end-to-end (FastAPI, SQLAlchemy async sessions).
- Use `AsyncSessionLocal()` context managers for DB access.
- The only engine/pool is `app/database.py`; it uses `pool_pre_ping=True`, so connections
  left dead by a Postgres restart on Railway are replaced instead of failing the first query.
- Ensure commits are explicit after DB writes.

Database access:
- Models live in app/models; keep schema changes consistent with models.
- When updating many fields, iterate dict and setattr (as done in scrapers).
- Avoid blocking I/O in request handlers.

HTTP and scraping:
- Use httpx.AsyncClient with explicit headers and timeouts.
- Handle BGG rate limiting with retries/backoff (see app/scraper/bgg_game.py).
- Use authenticated session manager for private endpoints
  (app/services/bgg/auth_session.py).
- Persist collection/detail hashes in Redis (see app/utils/bgg_hash_cache.py) so that `bgg_game` only fetches `/thing` when either collection metadata or detail payload changed. The hash uses the dedicated `BGG_HASH_REDIS_*` instance, not the session store.

Error handling:
- Use explicit RuntimeError for hard failures (e.g., missing credentials).
- For external HTTP, check status codes and add backoff or retries.
- Log errors via app.utils.logging helpers or standard logging.

Logging:
- Prefer app.utils.logging.log_info/log_success/log_warning/log_error
  for user-visible console logs.
- For library-like modules, use logging.getLogger(__name__).

Schedulers:
- Schedulers are initialized on startup in app/main.py.
- Intervals are configured in app/tasks and often rely on env vars.
- Current cadence: collection every 3h, accessories every 6h, hotness (games and
  persons) every 6h, plays every BGG_PLAYS_SYNC_HOURS (default 6).
- A daily summary job fires at 23:00 Europe/Warsaw and sends one Telegram message
  per sync, built from the job_runs table (app/tasks/daily_summary.py).

Telegram notifications:
- Success messages are silent by default; only failures are sent, one per failure,
  with no throttling. TELEGRAM_NOTIFY_SUCCESS=true restores the old behaviour.
- Every job failure is notified from a single place: _notify_failure in app/jobs.py,
  covering scheduled and manual runs alike.
- A job fails when it raises OR returns a dict with `status` "failed"/"error"
  (`_runner` in app/jobs.py): state "failed", error from `result["error"]`/`["note"]`,
  last_success_at untouched, result kept. A job that catches its own errors must return
  such a status, or /jobs shows "succeeded".
- Data safeguards (a source failure must never delete or overwrite good data; a failed item must
  never leave a "done" marker):
  - full collection/accessory syncs delete rows missing from BGG's answer only after
    `app/scraper/bgg_collection_guard.py` accepts it (`<items>` root, item count == `totalitems`,
    not empty while the table has rows); otherwise an exception, the table stays as is. sleeves-api
    deletes sleeves of games missing from `bgg_collection`, so this protects user data there too;
  - nothing else deletes games or accessories: `/bgg_games/sync_items` and
    `/bgg_accessories/sync_items` never delete (an empty private-API entry only lands in
    `skipped_removals`; `removed` stays in the reply, always empty);
  - both `sync_items` take statuses from the private collection API; when that entry could not be
    fetched (None), a row already in the DB keeps its statuses — the public collection XML can lag
    behind an edit made in the app. The full syncs still take statuses from the public XML;
  - the edition (`version_name`/`version_languages`) in both `sync_items` follows the same rule
    (`apply_private_version`): `versionid` 0/empty clears it; when it cannot be resolved (no private
    entry, no `thing`, unknown `versionid`), a stored row keeps its edition, a new one takes the XML;
  - hotness tables are cleared and re-inserted only on a non-empty list with details for at least
    one game; otherwise status "failed" and the previous ranking stays;
  - a failed private-data fetch keeps the stored `last_modified` (a new game gets none), so
    `plan_game_fetches` retries it next run; private fields are written only when fetched
    (games and accessories alike);
  - Redis payload hashes (accessories, plays per game) are written only after the DB commit.
- Partial failures: a job that catches per-item errors fails (`status: "failed"` + `error`)
  only when EVERY processed item failed (and there was at least one); then its own Telegram
  message has a "⚠️ FAILED" header and `severity="error"`. Here: plays in `game` mode (games)
  and hotness games (per-game details). Collection private data per game is an add-on, not an
  item: game rows are saved from the public collection either way.
- app/jobs.py and app/utils/daily_summary.py are shared copies kept byte-identical
  across games-api / bgg-api / sleeves-api (except SUMMARY_JOBS); change them in one
  repo and copy the file to the others.
- The three services share ONE Postgres on Railway, so job_runs holds every service's
  runs. job_runs.service (added idempotently by app/jobs.py) identifies the writer;
  the summary query, its repeat guard, _prune and init_jobs_table() are all scoped by
  it. Without that scoping each service reported the others' jobs, pruned their
  history, and a redeploy here marked their running jobs as interrupted.
- app/utils/telegram_notify.py is a third shared copy, byte-identical except
  SERVICE_NAME. Its icon maps are the union of all three services' keys.
- SUMMARY_JOBS is the only source of truth for what this service reports: a registered
  job that is missing from it goes silent. Add every new job to the list.
- The hotness scrapers re-raise on failure instead of returning []; update_hot_games
  clears the table before inserting, so swallowing the error used to wipe the data
  and still record a success.
- Runtime dependency added for the summary: tzdata (zoneinfo needs a timezone database).

Data integrity:
- Be careful with migration-like changes; this repo does not include
  Alembic or migration tooling. Avoid adding fields without a plan.

----------------------------------------
Repository map (key paths)
----------------------------------------
- app/main.py: FastAPI app + startup + routers
- app/database.py: SQLAlchemy async engine/session
- app/models/: SQLAlchemy models
- app/routes/: API routes (thin)
- app/tasks/: scheduler jobs and DB aggregation
- app/scraper/: BGG fetch and parse logic
- app/services/: supporting services (auth/session cache)
- app/utils/logging.py: console logging helpers

----------------------------------------
Cursor/Copilot rules
----------------------------------------
No Cursor rules or Copilot instructions were found in this repo.

----------------------------------------
Notes for agents
----------------------------------------
- Do not add new tooling without updating this file.
- Keep changes focused; avoid refactors unless required.
- Respect Railway deployment assumptions (env vars, Postgres on Railway).

## Accessories = games (same scheme)
- `bgg_accessories` mirrors the game data: the 7 `purchase_*` columns (same names/types as
  `bgg_collection`), `wishlist_priority`, `version_name`/`version_languages`
  (`collection&version=1`), `designers`/`artists`/`publishers` (JSONB lists; the old `publisher`
  string stays for older app versions), `thumbnail`, `details_fetched_at`. Column names for
  statuses stay accessory-style (`name`, `owned`, `for_trade`…), the app decodes them.
- Full accessory sync plans fetches with the game rule (`plan_accessory_fetches` =
  `plan_game_fetches`): details when new/missing/older than 30 days, private data when new or
  `lastmodified` differs; same 007 retry. `/bgg_accessories/sync_items` writes purchase data and
  the edition from the private entry, like games.
- New columns are added at startup (`init_bgg_accessory_db` from `create_tables`) with
  `ADD COLUMN IF NOT EXISTS`. When the purchase columns are created, every accessory's
  `last_modified` is set to NULL once, so the next full sync fetches all private data and details.
- Purchases endpoints (`/bgg_games/purchases*`) still cover games only (decision pending).

## Changes for the app (`/…/changes?since=`)
- `GET /bgg_games/bgg_collection/changes` and `GET /bgg_accessories/changes` return rows changed
  after `since` (the server's `cursor` from the previous answer, minus a 5 min overlap),
  `removed` (bgg_ids) and `total` for the app's count check (`app/changes.py`).
- Nothing may slip through: `cursor` is the start of the oldest running transaction (not "now")
  and change/removal times are database time (`changes_api.db_now()`), compared with `>=` —
  a row written in a long transaction still comes with the next pull.
- `changed_at` is set where the rows are written (`_persist_games`, `_persist_accessories`), only
  on a real change; deletions leave a tombstone in `removed_rows` (kept 60 days). A new write
  path must set `changed_at` and record removals the same way, or the app misses the change
  until its daily full pull.
