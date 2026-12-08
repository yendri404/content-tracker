from contextlib import contextmanager
import os
import sqlite3
from pathlib import Path

VALID_ROLES = ("supervisor", "creador de contenido")
VALID_STATUSES = ("no hecho", "en proceso", "culminado", "publicado")
VALID_MEDIA_TYPES = ("instagram carrusel", "post", "video", "story")

# Ordered visual states for dashboard summary, colors, filtering, and sorting
VISUAL_STATES = (
    {"key": "no_hecho", "label": "no hecho", "rank": 1},
    {"key": "en_proceso", "label": "en proceso", "rank": 2},
    {"key": "culminado_sin_revision", "label": "culminado (sin revision)", "rank": 3},
    {"key": "culminado", "label": "culminado", "rank": 4},
    {"key": "publicado", "label": "publicado", "rank": 5},
)
VISUAL_STATE_MAP = {s["key"]: s for s in VISUAL_STATES}


def get_visual_state(status: str, reviewed: int) -> dict:
    """Return the visual state metadata for a task based on status + reviewed flag."""
    if status == "no hecho":
        return VISUAL_STATE_MAP["no_hecho"]
    if status == "en proceso":
        return VISUAL_STATE_MAP["en_proceso"]
    if status == "culminado":
        if reviewed:
            return VISUAL_STATE_MAP["culminado"]
        return VISUAL_STATE_MAP["culminado_sin_revision"]
    return VISUAL_STATE_MAP["publicado"]


def get_data_dir() -> Path:
    data_dir = Path(os.environ.get("DATA_DIR", "./data")).resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "uploads").mkdir(parents=True, exist_ok=True)
    return data_dir


def get_db_path() -> Path:
    return get_data_dir() / "app.db"


@contextmanager
def get_connection():
    conn = sqlite3.connect(get_db_path())
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _column_exists(conn: sqlite3.Connection, table: str, column: str) -> bool:
    cols = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return any(c["name"] == column for c in cols)


def init_db() -> None:
    """Create tables if they do not exist and apply lightweight migrations."""
    with get_connection() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('supervisor', 'creador de contenido')),
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'no hecho'
                    CHECK(status IN ('no hecho', 'en proceso', 'culminado', 'publicado')),
                reviewed INTEGER NOT NULL DEFAULT 0 CHECK(reviewed IN (0, 1)),
                created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                updated_at TEXT NOT NULL DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS task_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
                media_type TEXT NOT NULL DEFAULT 'post'
                    CHECK(media_type IN ('instagram carrusel', 'post', 'video', 'story')),
                content TEXT NOT NULL,
                is_done INTEGER NOT NULL DEFAULT 0 CHECK(is_done IN (0, 1)),
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS task_media (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
                item_id INTEGER REFERENCES task_items(id) ON DELETE CASCADE,
                media_type TEXT NOT NULL
                    CHECK(media_type IN ('instagram carrusel', 'post', 'video', 'story')),
                group_id TEXT NOT NULL DEFAULT '',
                original_filename TEXT NOT NULL,
                stored_filename TEXT NOT NULL,
                mime_type TEXT NOT NULL DEFAULT '',
                uploaded_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            );
            """
        )

        # Lightweight auto-migration for existing local databases
        if not _column_exists(conn, "task_items", "media_type"):
            conn.execute(
                "ALTER TABLE task_items ADD COLUMN media_type TEXT NOT NULL DEFAULT 'post'"
            )
        if not _column_exists(conn, "task_media", "item_id"):
            conn.execute(
                "ALTER TABLE task_media ADD COLUMN item_id INTEGER REFERENCES task_items(id) ON DELETE CASCADE"
            )
