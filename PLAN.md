# Content Tracker — Implementation Plan

## Stack & Deployment
- **Stack:** Python + Flask + SQLite (`sqlite3` or Turso HTTP API v2 via `/v2/pipeline`) + Jinja2 + vanilla CSS/JS.
- **Deployment:** Docker/Gunicorn (`Dockerfile`, `docker-compose.yml`) and zero-config Vercel support (`VERCEL` / `TURSO_DATABASE_URL`).
- **Portability:** All mutable state lives under `DATA_DIR` (default `./data`):
  - Database: `DATA_DIR/app.db` (or Turso when `TURSO_DATABASE_URL` is configured)
  - Uploaded media: `DATA_DIR/uploads/task_<task_id>/item_<item_id>/...`

## Domain Model
- **Users:** `supervisor` | `creador de contenido`, managed via `/admin` protected by `ADMIN_MASTER_PASSWORD`.
- **Empresas (`empresas`):**
  - `name` (`TEXT UNIQUE NOT NULL`): normalized to lowercase with collapsed whitespace (`" ".join(raw.strip().lower().split())`) so casing differences never create duplicate empresas.
  - Legacy databases automatically migrate `tasks.empresa_id`, seed `"general"`, and backfill existing tasks to `"general"`.
- **Tasks (`tasks`):**
  - `empresa_id` (`INTEGER NOT NULL REFERENCES empresas(id) ON DELETE RESTRICT`): every task belongs to an empresa, selectable or created inline from the task creation/edit dialogs.
  - `status`: `no hecho` | `en proceso` | `culminado` | `publicado`
  - `reviewed` (boolean): `0` (`sin revision`) | `1` (`revisado`), editable only by `supervisor`.
  - Visual states (5 dark-adapted colors):
    1. `no hecho` (Amber-Orange)
    2. `en proceso` (Blue)
    3. `culminado (sin revision)` (Yellow)
    4. `culminado` / `revisado` (Emerald Green)
    5. `publicado` (Magenta/Purple)
- **Checklist (`task_items`):** Content items per task (`instagram carrusel`, `post`, `video`, `story`) with completion toggle.
- **Media (`task_media`):** Uploaded image/video attachments per task item.
- **App Metadata (`app_meta`):** Key-value store tracking monthly cleanup execution (`last_cleanup_month`, `last_cleanup_at`, `last_cleanup_deleted`).

## Monthly Cleanup
- **Scope:** Deletes only `publicado` tasks whose `updated_at` is before the 1st of the current UTC month (`YYYY-MM-01 00:00:00`), cascading `task_items` / `task_media` and removing their `DATA_DIR/uploads/task_<id>` directories. Active tasks, `users`, and `empresas` are preserved.
- **Trigger:**
  - Automatic DB-guarded once-per-month check on app boot and first request of a new calendar month (safe across multi-worker Gunicorn and serverless/Turso).
  - Manual trigger from `/admin` (`POST /admin/cleanup`) and CLI (`python db.py cleanup`).

## Dark-Mode-Only Theme
- Deep blue-tinted dark surfaces (`#040814` base, `#070e22` board, `#091229` surfaces, `#0d1836` cards, `#1b2c52` borders) with a vibrant eyecandy red accent (`#f43f5e`) for CTAs, active/focus highlights, empresa badges, and topbar accent (`color-scheme: dark`).

## Permissions
- **`supervisor`:** Create/edit/delete tasks (including assigning or creating an empresa), change any status, toggle `revisado`/`sin revision`, manage checklist and media.
- **`creador de contenido`:** View/filter tasks (including by empresa), check/uncheck checklist items, upload/delete media, move task to `en proceso` or `culminado` (always sets `reviewed = 0`).
- **Admin (`/admin`):** Master-password protected user management (create, update role/password, delete) and manual monthly cleanup trigger.
