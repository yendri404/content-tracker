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

## Turso SQLite + Vercel Deployment

The app automatically uses **Turso** whenever `TURSO_DATABASE_URL` is set (and falls back to local SQLite when unset). No extra drivers or native packages are required—it talks directly to Turso's HTTP API (`/v2/pipeline`) and initializes all tables automatically on first boot.

### 1. Create a Turso Database & Token
Using the Turso CLI (or dashboard at [turso.tech](https://turso.tech)):
```bash
turso db create content-tracker
turso db show content-tracker --url
turso db tokens create content-tracker
```

### 2. Optional: Test & Initialize Locally
Add `TURSO_DATABASE_URL` and `TURSO_AUTH_TOKEN` to your `.env`, then run:
```bash
python db.py check   # Verifies connection to Turso (or local SQLite)
python db.py init    # Creates/migrates tables immediately
```

### 3. Deploy to Vercel
1. Import this repository in [Vercel](https://vercel.com/new) (or run `vercel --prod`).
2. In **Project Settings → Environment Variables**, add:
   - `TURSO_DATABASE_URL` — e.g. `libsql://content-tracker-<org>.turso.io`
   - `TURSO_AUTH_TOKEN` — your Turso auth token
   - `SECRET_KEY` — any long random string
   - `ADMIN_MASTER_PASSWORD` — password for `/admin`
3. Deploy. Vercel auto-detects `app.py` natively as a Flask app (zero-config), and tables are created on first request.

> **Note on uploaded files on Vercel:** Vercel serverless functions have an ephemeral `/tmp` filesystem, so the app defaults `DATA_DIR` to `/tmp/data` on Vercel. Database records persist in Turso, while uploaded media files are temporary unless moved to external object storage (e.g. Vercel Blob or S3).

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
