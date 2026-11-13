# ffdrive architecture

ffdrive frees up storage while preserving information and keeping content searchable. It scans folders and shared sites, detects duplicate files and document revisions, converts recordings and documents into compact `.ffdrive` packages of text and slides, computes file importance from modification age and recent openings, proposes clean-up deletions and downgrades, and maps how files relate across storage. This document describes the package layers, data flows, database tables, interfaces, and recipes for extending the system.

## Layers

```mermaid
flowchart TB
    browser["Browser"] --> frontend
    subgraph frontend["frontend/ — React single-page app (built into frontend/dist/)"]
        views["views/"] --> client["api/client.ts + schema.d.ts"]
    end
    client -->|"HTTP /api/…"| web
    subgraph backend["src/ffdrive/ — Python backend"]
        cli["cli/ — ffdrive command"] --> web["web/ — FastAPI app, routers, schemas, queues"]
        cli --> stages
        web --> stages
        subgraph stages["Stage packages"]
            direction LR
            storage["storage/"]
            processing["processing/"]
            search["search/"]
            cleanup["cleanup/"]
            relations["relations/"]
            extraction["extraction/ (reserved)"]
        end
        stages --> db["db/ — connection, migrations, all SQL"]
        stages --> engines["engines/ — one subfolder per swappable engine"]
        db --> core["core/ — config, kinds, shared models"]
        engines --> core
    end
    db --> postgres[("PostgreSQL 18")]
    engines --> opensearch[("OpenSearch")]
    engines --> ollama[("Ollama / local models")]
```

Five structural rules keep the layers separate and are checked on every test run by `tests/test_structure.py`, `tests/web/test_api_schema.py`, and `tests/web/test_ui_build.py`:

1. **All SQL lives in `db/`.** Every `SELECT`, `INSERT`, `UPDATE`, `DELETE`, DDL statement, cursor call, and `psycopg` import resides inside `src/ffdrive/db/`. `db/` imports only `core/` and `db/`.
2. **Engines stay isolated.** Each engine implementation under `src/ffdrive/engines/<kind>/<impl>/` imports only `core/`, the engine interfaces, and its own folder. Engines never import `db/` or stage packages.
3. **Stage packages hold domain rules.** `storage/`, `processing/`, `search/`, `cleanup/`, `relations/`, and `extraction/` call `db/` and `engines/`. Neither `web/` nor `cli/` is imported by any stage package, keeping web routes and CLI commands consistent.
4. **Importing the CLI loads zero heavy libraries.** Heavy media and ML libraries (`cv2`, `torch`, `pymupdf`, `pytesseract`, `scenedetect`, `faster_whisper`, `sentence_transformers`) load lazily inside engine or processing calls so `ffdrive --help` starts immediately.
5. **The frontend shares the API contract.** `frontend/openapi.json` is exported from FastAPI and compiled into `frontend/src/api/schema.d.ts`, and `frontend/dist/` is verified against a SHA-256 hash of `frontend/` source files.

## Backend packages

| Package | Responsibility | Main modules |
|---|---|---|
| `core/` | Configuration (`ffdrive.toml`), file kinds, content fingerprints, shared dataclasses, size formatting | `settings.py`, `kinds.py`, `fingerprint.py`, `models.py`, `probe.py`, `readable.py` |
| `db/` | PostgreSQL connection pool, numbered SQL migrations (`001`–`019`), and all queries grouped by table domain | `connection.py`, `migrations/`, `catalogue.py`, `inventory.py`, `marks.py`, `rules.py`, `accesses.py`, `pieces.py`, `outbox.py`, `questions.py`, `relations.py` |
| `engines/` | Pluggable implementations for speech-to-text, OCR, slide scene detection, document conversion, file shrinking, embeddings, search indexing, and answer generation | `speech/`, `ocr/`, `slides/`, `converter/`, `shrink/`, `embeddings/`, `search_index/`, `answers/` |
| `storage/` | Scanning places, duplicate detection, savings reports, folder space trees, importance from use, skip/important rules, uploads into places, and scheduled scans | `scan.py`, `duplicates.py`, `savings.py`, `tree.py`, `importance.py`, `rules.py`, `upload.py`, `schedule.py` |
| `processing/` | Turning recordings, PDFs, decks, documents, and pictures into `.ffdrive` packages, slide matching, version ordering, and slide-by-slide diffs | `recordings.py`, `pdfs.py`, `decks.py`, `documents.py`, `package.py`, `match.py`, `versions.py`, `library.py` |
| `search/` | Search pieces, outbox worker for OpenSearch, hybrid word + code + vector search with permission checks, grounded answers with citations, and question traces | `pieces.py`, `vectors.py`, `outbox.py`, `search.py`, `ask.py` |
| `cleanup/` | Proposing deletions and downgrades, snoozing or suppressing proposals, grouping marks for review, and carrying out approved marks once their waiting window passes | `propose.py`, `carry.py`, `groups.py`, `stats.py` |
| `relations/` | Managing per-place viewer lists, recording pairwise file relations from automatic and external sources, and building two-step neighbourhood graphs | `access.py`, `relations.py`, `graph.py` |
| `extraction/` | Reserved package for exporting structured file inventories to external AI pipelines | `__init__.py` |
| `web/` | Local-only FastAPI server, background runners (`JobQueue`, `IndexWorker`, `CleanupRunner`, `AutoScanRunner`), routers, and OpenAPI exporter | `app.py`, `cleanup.py`, `settings.py`, `jobs.py`, `schemas.py`, `openapi.py` |
| `cli/` | Command-line entry point (`uv run ffdrive …`) | `__init__.py`, `cleanup.py` |

## Data flow

```mermaid
flowchart LR
    folder[("Place folder on disk")] -->|"storage/scan.py"| files[("files, contents")]
    upload["Browser upload"] -->|"storage/upload.py"| folder
    files -->|"processing/"| packages[("slides, sentences, .ffdrive packages")]
    packages -->|"search/pieces.py + outbox.py"| index[("OpenSearch pieces")]
    accesses[("file_accesses")] -->|"storage/importance.py"| imp[("files.importance")]
    files --> imp
    imp -->|"cleanup/propose.py"| marks[("cleanup_marks")]
    files -->|"storage/duplicates.py"| marks
    marks -->|"admin approval + cleanup/carry.py"| folder
    files -->|"relations/relations.py"| rels[("relations")]
    rels -->|"relations/graph.py"| map["Search map"]
    index -->|"search/search.py + ask.py"| passages["Search passages & answers"]
```

- **Scanning** (`storage/scan.py`) acquires the place's scan lock, walks the folder while skipping paths matched by `skip_rules`, computes byte SHA-256 and content fingerprints, records newer access timestamps into `file_accesses`, flags `important_rule` matches, sets `relations_due = TRUE` on new or changed files, and marks missing files as `removed`.
- **Processing** (`processing/`, queued through `web/jobs.py`) processes documents and pictures ahead of recordings so recordings match deck and PDF pages. Output packages live in `data/out/<name>.ffdrive` and feed `pieces` and `index_outbox` for search.
- **Importance and clean-up** (`storage/importance.py`, `cleanup/propose.py`, `cleanup/carry.py`) combine modification age (`180`-day half-life) and openings over the last `21` days into `importance` in `[0, 1]`. Proposals skip files covered by `cleanup_suppressions`, start unticked when a file is marked important or matches `important_rules`, wait `7` days for deletions and `30` days for downgrades after approval, and execute permanently without a bin.
- **Automatic scans** (`storage/schedule.py`, `AutoScanRunner`) check each place's `scan_every_hours` and `scan_when_full_percent` limits while no processing job is running, refresh clean-up proposals, and update file relations.
- **Relations and Search** (`relations/`, `search/`) enforce place viewer lists (`places.acl_principals`, where `*` grants access to everyone) across both passage search and the two-step relation map (`FIRST_RING = 8`, `SECOND_RING = 4`), with `View as` allowing local preview of another viewer's access list.

## Database schema and migrations

PostgreSQL 18 runs on `127.0.0.1:5433` (`compose.yaml`). `db/connection.py` applies every SQL file in `src/ffdrive/db/migrations/` in numerical order and records applied versions in `schema_migrations`. Existing migrations are immutable; schema changes always add a new numbered file.

| Tables | Module in `db/` | Migrations |
|---|---|---|
| `places`, `files` | `db/inventory.py` | `001`–`002`, `008`, `011`, `013`–`015`, `017`–`019` |
| `contents`, `slides`, `spans`, `sentences`, `steps`, `content_versions`, `process_log`, `figures` | `db/catalogue.py` | `001`–`008`, `013` |
| `cleanup_marks`, `cleanup_history`, `cleanup_suppressions` | `db/marks.py` | `009`–`012`, `014`–`015`, `017` |
| `settings` | `db/rules.py` | `009`, `014`, `016` |
| `file_accesses` | `db/accesses.py` | `015` |
| `pieces`, `content_access`, `index_outbox`, `question_log` | `db/pieces.py`, `db/outbox.py`, `db/questions.py` | `013` |
| `relations`, `relation_runs` | `db/relations.py` | `019` |

## Interfaces

### Web API

`create_app` in `src/ffdrive/web/app.py` binds to `127.0.0.1` / `localhost` via `TrustedHostMiddleware` and rejects state-changing browser requests from external origins.

| Module | Endpoints |
|---|---|
| `web/app.py` (Library & files) | `GET /api/health`, `POST /api/add`, `GET /api/fs/browse`, `GET /api/fs/inspect`, `POST /api/upload`, `GET /api/jobs`, `GET /api/items`, `GET /api/items/{id}`, `DELETE /api/items/{id}`, `GET /api/items/{id}/audio`, `GET /api/items/{id}/related`, `GET /api/items/{id}/diff/{other_id}`, `GET /api/items/{id}/log`, `GET /api/slides/{id}/image`, `GET /api/thumbnails/{name}` |
| `web/app.py` (Search & relations) | `POST /api/search`, `POST /api/ask`, `GET /api/questions/{trace_id}`, `GET /api/viewer`, `GET /api/relations/files`, `GET /api/relations/graph`, `POST /api/relations/run` |
| `web/app.py` (Storage) | `POST /api/scan`, `GET /api/places`, `DELETE /api/places/{name}`, `GET /api/tree`, `GET /api/tree/files`, `GET /api/duplicates`, `GET /api/savings` |
| `web/cleanup.py` (`/api/cleanup`) | `GET /stats`, `GET /marks`, `GET /proposals`, `GET /marks/{id}/choices`, `POST /marks/{id}/change`, `GET /marks/{id}/history`, `POST /propose`, `POST /marks`, `POST /approve`, `POST /decline`, `POST /cancel`, `POST /suppress`, `POST /run` |
| `web/settings.py` (`/api/settings`) | `GET` / `PUT` `/api/settings`, `POST /access-log`, `GET` / `PUT` `/access/{name}`, `GET` / `PUT` `/scans/{name}` |

### Frontend

`frontend/src/` is organized by view and hash route (`#/library`, `#/search`, `#/storage`, `#/cleanup`, `#/settings`):

- `views/LibraryView.tsx` and `views/ViewerView.tsx`: path picker (`components/PathInput.tsx`), upload destination selector (`UploadForm.tsx`), processing queue, and recording/document viewers.
- `views/SearchView.tsx` and `views/search/`: unified query box with `View as`, **Passages** tab (`AnswerCard`, `PassageList`, `HowFound`), and **Map** tab (`RelationGraph`, `lib/graphLayout.ts`).
- `views/StorageView.tsx` and `views/storage/`: scanning places, folder space treemap, duplicate groups, and storage savings.
- `views/CleanupView.tsx` and `views/cleanup/`: grouped duplicate, downgrade, and empty-file proposals, important-file indicators, snooze controls (`Keep forever` / `Ask again in 30 days`), and scheduled marks.
- `views/SettingsView.tsx`: large-file thresholds, importance cut-off and formula, skip/important rules, CSV access-log import, per-place viewer lists, and automatic scan schedules.

## Adding new functionality

```mermaid
flowchart TD
    start["New feature"] --> needSql{"Needs a table or SQL query?"}
    needSql -->|"Yes"| addDb["Add 0NN_<name>.sql in db/migrations/ and functions in db/"]
    needSql -->|"No"| stage["Implement logic in storage/, processing/, search/, cleanup/, or relations/"]
    addDb --> stage
    stage --> needEngine{"Needs an external tool or model?"}
    needEngine -->|"Yes"| engine["Add interface and implementation under engines/"]
    needEngine -->|"No"| surface{"Where is it exposed?"}
    engine --> surface
    surface -->|"Web UI"| webFlow["Add route + schema in web/, export openapi.json, run npm run build"]
    surface -->|"CLI"| cliFlow["Add subcommand in cli/ with lazy imports"]
    surface -->|"Background timer"| runnerFlow["Add background runner started in create_app lifespan"]
```

### Recipes

- **New database table or column**: add `src/ffdrive/db/migrations/0NN_<name>.sql`, register any new table in `db/catalogue.py` (`TABLES`), write all queries in a `db/` module, and add an upgrade test in `tests/db/test_migrations.py`.
- **New API route**: implement domain logic in a stage package, add the FastAPI route and Pydantic model in `src/ffdrive/web/`, export `uv run python -m ffdrive.web.openapi > frontend/openapi.json`, and run `npm --prefix frontend run build`.
- **New relation algorithm**: read `due_files(cat)` and persist edges via `write_relations(cat, source, relations, now)` in `src/ffdrive/relations/relations.py` using a distinct `source` name (`same_content`, `version_of`, `shares_slides`, `same_topic`, or `mentions` with `0 < strength <= 1`).
