import base64
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import sqlite3
import urllib.error
import urllib.request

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

SCHEMA_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT UNIQUE NOT NULL,
        password_hash TEXT NOT NULL,
        role TEXT NOT NULL CHECK(role IN ('supervisor', 'creador de contenido')),
        created_at TEXT NOT NULL DEFAULT (datetime('now'))
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS empresas (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT UNIQUE NOT NULL,
        created_at TEXT NOT NULL DEFAULT (datetime('now'))
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS app_meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL,
        updated_at TEXT NOT NULL DEFAULT (datetime('now'))
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS tasks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        empresa_id INTEGER NOT NULL REFERENCES empresas(id) ON DELETE RESTRICT,
        status TEXT NOT NULL DEFAULT 'no hecho'
            CHECK(status IN ('no hecho', 'en proceso', 'culminado', 'publicado')),
        reviewed INTEGER NOT NULL DEFAULT 0 CHECK(reviewed IN (0, 1)),
        created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        updated_at TEXT NOT NULL DEFAULT (datetime('now'))
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS task_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
        media_type TEXT NOT NULL DEFAULT 'post'
            CHECK(media_type IN ('instagram carrusel', 'post', 'video', 'story')),
        content TEXT NOT NULL,
        is_done INTEGER NOT NULL DEFAULT 0 CHECK(is_done IN (0, 1)),
        created_at TEXT NOT NULL DEFAULT (datetime('now'))
    )
    """,
    """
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
    )
    """,
)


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


def get_turso_config() -> tuple[str, str]:
    """Return (database_url, auth_token) from environment variables."""
    url = os.environ.get("TURSO_DATABASE_URL", "").strip()
    token = os.environ.get("TURSO_AUTH_TOKEN", "").strip()
    return url, token


def is_turso_enabled() -> bool:
    """Return True when TURSO_DATABASE_URL is configured."""
    url, _ = get_turso_config()
    return bool(url)


def _normalize_turso_http_url(url: str) -> str:
    """Convert libsql:// or https:// Turso URL to an HTTP base URL."""
    cleaned = url.strip().rstrip("/")
    if cleaned.startswith("libsql://"):
        return "https://" + cleaned[len("libsql://") :]
    if cleaned.startswith("wss://"):
        return "https://" + cleaned[len("wss://") :]
    if cleaned.startswith("ws://"):
        return "http://" + cleaned[len("ws://") :]
    return cleaned


def get_data_dir() -> Path:
    default_dir = "/tmp/data" if os.environ.get("VERCEL") else "./data"
    data_dir = Path(os.environ.get("DATA_DIR", default_dir)).resolve()
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        (data_dir / "uploads").mkdir(parents=True, exist_ok=True)
        return data_dir
    except OSError:
        # Read-only filesystem fallback (e.g. Vercel with DATA_DIR=./data set)
        fallback = Path("/tmp/data")
        fallback.mkdir(parents=True, exist_ok=True)
        (fallback / "uploads").mkdir(parents=True, exist_ok=True)
        return fallback


def get_db_path() -> Path:
    return get_data_dir() / "app.db"


# ----------------------------------------------------------------------
# Lightweight Turso HTTP API v2 (Hrana) Client - Zero External Dependencies
# ----------------------------------------------------------------------


class TursoDatabaseError(sqlite3.DatabaseError):
    """Raised when Turso returns an HTTP or SQL error."""


class TursoRow(dict):
    """Dict-like row compatible with sqlite3.Row (supports name and index lookup)."""

    def __init__(self, columns: list[str], values: list):
        super().__init__(zip(columns, values))
        self._values = tuple(values)

    def __getitem__(self, key):
        if isinstance(key, int):
            return self._values[key]
        return super().__getitem__(key)


class TursoCursor:
    """Cursor wrapper compatible with the subset of sqlite3.Cursor used by the app."""

    def __init__(self, rows: list[TursoRow], lastrowid: int | None = None, rowcount: int = 0):
        self._rows = rows
        self._index = 0
        self.lastrowid = lastrowid
        self.rowcount = rowcount

    def fetchone(self) -> TursoRow | None:
        if self._index >= len(self._rows):
            return None
        row = self._rows[self._index]
        self._index += 1
        return row

    def fetchall(self) -> list[TursoRow]:
        remaining = self._rows[self._index :]
        self._index = len(self._rows)
        return remaining


def _encode_turso_arg(value) -> dict:
    if value is None:
        return {"type": "null"}
    if isinstance(value, bool):
        return {"type": "integer", "value": "1" if value else "0"}
    if isinstance(value, int):
        return {"type": "integer", "value": str(value)}
    if isinstance(value, float):
        return {"type": "float", "value": value}
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {
            "type": "blob",
            "base64": base64.b64encode(bytes(value)).decode("ascii"),
        }
    return {"type": "text", "value": str(value)}


def _decode_turso_cell(cell: dict):
    cell_type = cell.get("type")
    if cell_type == "null":
        return None
    if cell_type == "integer":
        return int(cell["value"])
    if cell_type == "float":
        return float(cell["value"])
    if cell_type == "text":
        return str(cell["value"])
    if cell_type == "blob":
        return base64.b64decode(cell["base64"])
    return cell.get("value")


class TursoConnection:
    """SQLite-compatible connection backed by Turso's Hrana HTTP v2 (/v2/pipeline)."""

    def __init__(self, url: str, auth_token: str = "", timeout: float = 15.0):
        self._base_url = _normalize_turso_http_url(url)
        self._auth_token = auth_token
        self._timeout = timeout
        self._baton: str | None = None
        self._fk_initialized = False

    def _pipeline(self, requests_payload: list[dict]) -> list[dict]:
        endpoint = f"{self._base_url}/v2/pipeline"
        body = json.dumps(
            {
                "baton": self._baton,
                "requests": requests_payload,
            }
        ).encode("utf-8")

        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if self._auth_token:
            headers["Authorization"] = f"Bearer {self._auth_token}"

        req = urllib.request.Request(endpoint, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise TursoDatabaseError(
                f"Turso HTTP {exc.code} error: {detail}"
            ) from exc
        except urllib.error.URLError as exc:
            raise TursoDatabaseError(f"Turso connection error: {exc.reason}") from exc

        if data.get("base_url"):
            self._base_url = data["base_url"].rstrip("/")
        self._baton = data.get("baton")

        results = data.get("results", [])
        for res in results:
            if res.get("type") == "error":
                err = res.get("error", {})
                msg = err.get("message", "Unknown Turso SQL error")
                code = err.get("code", "")
                raise TursoDatabaseError(f"{code}: {msg}" if code else msg)
        return results

    def execute(self, sql: str, params=()) -> TursoCursor:
        stmt: dict = {"sql": sql}
        if params:
            stmt["args"] = [_encode_turso_arg(p) for p in params]

        reqs = []
        if not self._fk_initialized:
            reqs.append({"type": "execute", "stmt": {"sql": "PRAGMA foreign_keys = ON;"}})
            self._fk_initialized = True
        reqs.append({"type": "execute", "stmt": stmt})

        results = self._pipeline(reqs)
        exec_result = results[-1]["response"]["result"]

        columns = [col.get("name") or f"col_{i}" for i, col in enumerate(exec_result.get("cols", []))]
        rows = [
            TursoRow(columns, [_decode_turso_cell(cell) for cell in raw_row])
            for raw_row in exec_result.get("rows", [])
        ]

        raw_lastrowid = exec_result.get("last_insert_rowid")
        lastrowid = int(raw_lastrowid) if raw_lastrowid is not None else None
        rowcount = int(exec_result.get("affected_row_count", 0))
        return TursoCursor(rows=rows, lastrowid=lastrowid, rowcount=rowcount)

    def executescript(self, sql_script: str) -> None:
        statements = [s.strip() for s in sql_script.split(";") if s.strip()]
        if not statements:
            return
        reqs = []
        if not self._fk_initialized:
            reqs.append({"type": "execute", "stmt": {"sql": "PRAGMA foreign_keys = ON;"}})
            self._fk_initialized = True
        for stmt in statements:
            reqs.append({"type": "execute", "stmt": {"sql": stmt}})
        self._pipeline(reqs)

    def commit(self) -> None:
        # Turso HTTP statements commit automatically on execution.
        pass

    def rollback(self) -> None:
        pass

    def close(self) -> None:
        if self._baton is not None:
            try:
                self._pipeline([{"type": "close"}])
            except Exception:
                pass
            finally:
                self._baton = None


@contextmanager
def get_connection():
    if is_turso_enabled():
        url, token = get_turso_config()
        conn = TursoConnection(url=url, auth_token=token)
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        return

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


def _column_exists(conn, table: str, column: str) -> bool:
    cols = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return any(c["name"] == column for c in cols)


def _add_column_if_missing(conn, table: str, column: str, definition: str) -> None:
    if _column_exists(conn, table, column):
        return
    try:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
    except sqlite3.DatabaseError as exc:
        if "duplicate column name" not in str(exc).lower():
            raise


def init_db() -> None:
    """Create tables if they do not exist and apply lightweight migrations."""
    with get_connection() as conn:
        conn.executescript(";\n".join(SCHEMA_STATEMENTS) + ";")

        # Lightweight auto-migration for existing databases
        _add_column_if_missing(
            conn, "task_items", "media_type", "TEXT NOT NULL DEFAULT 'post'"
        )
        _add_column_if_missing(
            conn,
            "task_media",
            "item_id",
            "INTEGER REFERENCES task_items(id) ON DELETE CASCADE",
        )
        _add_column_if_missing(
            conn, "tasks", "empresa_id", "INTEGER REFERENCES empresas(id)"
        )

        conn.execute("INSERT OR IGNORE INTO empresas (name) VALUES ('general')")
        general_row = conn.execute(
            "SELECT id FROM empresas WHERE name = 'general'"
        ).fetchone()
        if general_row is not None:
            conn.execute(
                "UPDATE tasks SET empresa_id = ? WHERE empresa_id IS NULL",
                (general_row["id"],),
            )


def normalize_empresa_name(raw_name: str) -> str:
    """Normalize an empresa name by trimming, lowercasing, and collapsing whitespace."""
    return " ".join((raw_name or "").strip().lower().split())


def get_or_create_empresa(conn, raw_name: str) -> dict:
    """Return an existing empresa by normalized name, creating it if needed."""
    name = normalize_empresa_name(raw_name)
    if not name:
        raise ValueError("Empresa name cannot be empty.")
    conn.execute("INSERT OR IGNORE INTO empresas (name) VALUES (?)", (name,))
    row = conn.execute(
        "SELECT id, name, created_at FROM empresas WHERE name = ?", (name,)
    ).fetchone()
    return dict(row)


def list_empresas(conn) -> list[dict]:
    """Return all empresas ordered alphabetically by name."""
    rows = conn.execute(
        "SELECT id, name, created_at FROM empresas ORDER BY name ASC"
    ).fetchall()
    return [dict(r) for r in rows]


def get_cleanup_status(conn) -> dict:
    """Return metadata about the most recent monthly cleanup run."""
    rows = conn.execute(
        """
        SELECT key, value
        FROM app_meta
        WHERE key IN ('last_cleanup_month', 'last_cleanup_at', 'last_cleanup_deleted')
        """
    ).fetchall()
    meta = {row["key"]: row["value"] for row in rows}
    last_month = meta.get("last_cleanup_month") or None
    last_at = meta.get("last_cleanup_at") or None
    raw_deleted = meta.get("last_cleanup_deleted")
    try:
        last_deleted = int(raw_deleted) if raw_deleted not in (None, "") else 0
    except (TypeError, ValueError):
        last_deleted = 0
    return {
        "last_month": last_month,
        "last_at": last_at,
        "last_deleted": last_deleted,
    }


def _normalize_utc_datetime(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def run_monthly_cleanup(force: bool = False, now: datetime | None = None) -> dict:
    """Delete published tasks from previous UTC months and their uploaded media."""
    utc_now = _normalize_utc_datetime(now)
    current_month = utc_now.strftime("%Y-%m")
    month_start = utc_now.strftime("%Y-%m-01 00:00:00")
    now_str = utc_now.strftime("%Y-%m-%d %H:%M:%S")

    with get_connection() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO app_meta (key, value) VALUES ('last_cleanup_month', '')"
        )
        if not force:
            cur = conn.execute(
                """
                UPDATE app_meta
                SET value = ?, updated_at = datetime('now')
                WHERE key = 'last_cleanup_month' AND value != ?
                """,
                (current_month, current_month),
            )
            if cur.rowcount == 0:
                return {
                    "ran": False,
                    "month": current_month,
                    "deleted_count": 0,
                    "deleted_ids": [],
                }
        else:
            conn.execute(
                """
                INSERT INTO app_meta (key, value, updated_at)
                VALUES ('last_cleanup_month', ?, datetime('now'))
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = datetime('now')
                """,
                (current_month,),
            )

        rows = conn.execute(
            "SELECT id FROM tasks WHERE status = 'publicado' AND updated_at < ? ORDER BY id ASC",
            (month_start,),
        ).fetchall()
        deleted_ids = [r["id"] for r in rows]

        if deleted_ids:
            for i in range(0, len(deleted_ids), 500):
                chunk = tuple(deleted_ids[i : i + 500])
                placeholders = ",".join("?" for _ in chunk)
                conn.execute(
                    f"DELETE FROM tasks WHERE id IN ({placeholders})", chunk
                )

        for meta_key, meta_val in (
            ("last_cleanup_at", now_str),
            ("last_cleanup_deleted", str(len(deleted_ids))),
        ):
            conn.execute(
                """
                INSERT INTO app_meta (key, value, updated_at)
                VALUES (?, ?, datetime('now'))
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = datetime('now')
                """,
                (meta_key, meta_val),
            )

    if deleted_ids:
        uploads_dir = get_data_dir() / "uploads"
        for tid in deleted_ids:
            for folder in (uploads_dir / f"task_{tid}", uploads_dir / str(tid)):
                if folder.exists():
                    shutil.rmtree(folder, ignore_errors=True)

    return {
        "ran": True,
        "month": current_month,
        "deleted_count": len(deleted_ids),
        "deleted_ids": deleted_ids,
    }


def _cli() -> None:
    import sys
    from dotenv import load_dotenv

    load_dotenv()
    command = sys.argv[1] if len(sys.argv) > 1 else "check"

    if command == "check":
        if is_turso_enabled():
            url, token = get_turso_config()
            print(f"Backend: Turso ({_normalize_turso_http_url(url)})")
            print(f"Auth token configured: {'yes' if token else 'NO (missing TURSO_AUTH_TOKEN)'}")
        else:
            print(f"Backend: Local SQLite ({get_db_path()})")

        with get_connection() as conn:
            row = conn.execute("SELECT 1 AS ok").fetchone()
            print(f"Connection test: OK (SELECT 1 -> {row['ok']})")
    elif command == "init":
        init_db()
        backend = "Turso" if is_turso_enabled() else f"Local SQLite ({get_db_path()})"
        print(f"Schema initialized on {backend}.")
    elif command == "cleanup":
        init_db()
        result = run_monthly_cleanup(force=True)
        print(
            f"Monthly cleanup ({result['month']}): deleted {result['deleted_count']} published task(s)."
        )
    else:
        print("Usage: python db.py [check|init|cleanup]")
        sys.exit(1)


if __name__ == "__main__":
    _cli()
