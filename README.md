# Content Tracker

Simple, portable Flask + SQLite web app for tracking social media content creation tasks and storing uploaded media.

## Features
- **Dashboard:** Color-coded task cards, summary counters per state, search, and filtering/sorting by workflow state:
  - `no hecho` (Gray)
  - `en proceso` (Blue)
  - `culminado (sin revision)` (Orange)
  - `culminado` / `revisado` (Green)
  - `publicado` (Purple)
- **Review Attribute:** `revisado` / `sin revision` is stored as a task attribute that only `supervisor` users can toggle.
- **Task Detail View:** Checklist ("cosas por hacer") + media upload & inline preview/download for `instagram carrusel` (multi-file), `post`, `video`, and `story`.
- **Roles:**
  - `supervisor`: Create, edit, delete tasks, set any state, toggle `revisado`/`sin revision`, manage checklist & media.
  - `creador de contenido`: View tasks, check off checklist items, upload/delete media, and move tasks to `en proceso` or `culminado` (always `sin revision`).
- **Admin Panel (`/admin`):** Protected by `ADMIN_MASTER_PASSWORD` environment variable to create, update, and delete users.

## Local Quickstart

```bash
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# Linux/macOS:
# source .venv/bin/activate

pip install -r requirements.txt
cp .env.example .env
# Edit .env to set SECRET_KEY and ADMIN_MASTER_PASSWORD
python app.py
```

Open `http://127.0.0.1:5000/admin` first to create your `supervisor` and `creador de contenido` users, then log in at `http://127.0.0.1:5000/login`.

## Single-Container Deployment (Docker)

All persistent state (SQLite DB + uploaded media) lives under `/app/data`, so a single mounted volume is all you need.

**Option 1 — Docker Compose (links `.env` automatically):**
```bash
docker compose up -d --build
```

**Option 2 — Plain Docker with `--env-file .env`:**
```bash
docker build -t content-tracker .
docker run -d \
  -p 5000:5000 \
  --env-file .env \
  -e DATA_DIR=/app/data \
  -e FLASK_DEBUG=0 \
  -v content_tracker_data:/app/data \
  content-tracker
```
