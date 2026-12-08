# Content Tracker — Implementation Plan

## Stack & Deployment
- **Stack:** Python + Flask + SQLite (`sqlite3`) + Jinja2 + minimal CSS.
- **Portability:** All mutable state lives under `DATA_DIR` (default `./data`):
  - Database: `DATA_DIR/app.db`
  - Uploaded media: `DATA_DIR/uploads/<task_id>/...`
- Single-container ready via `Dockerfile` + one mounted volume at `/app/data`.

## Domain Model
- **Users:** `supervisor` | `creador de contenido`, managed via `/admin` protected by `ADMIN_MASTER_PASSWORD`.
- **Tasks:**
  - `status`: `no hecho` | `en proceso` | `culminado` | `publicado`
  - `reviewed` (boolean): `0` (`sin revision`) | `1` (`revisado`), editable only by `supervisor`.
  - Visual states (5 distinct colors):
    1. `no hecho` (Gray)
    2. `en proceso` (Blue)
    3. `culminado (sin revision)` (Orange)
    4. `culminado` / `revisado` (Green)
    5. `publicado` (Purple)
- **Checklist (`task_items`):** To-do items per task.
- **Media (`task_media`):** Attachments tagged as `instagram carrusel`, `post`, `video`, or `story`.

## Permissions
- **`supervisor`:** Create/edit/delete tasks, change any status, toggle `revisado`/`sin revision`, manage checklist and media.
- **`creador de contenido`:** View tasks, check/uncheck checklist items, upload/delete media, move task to `en proceso` or `culminado` (always sets `reviewed = 0`).
- **Admin (`/admin`):** Master-password protected user management (create, update role/password, delete).
