import atexit
from datetime import datetime, timezone
import io
import json
import os
import re
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

# Guard module-level create_app() in app.py from mutating ./data/app.db or Turso on import
_IMPORT_ENV_BACKUP = {
    k: os.environ.get(k)
    for k in ("DATA_DIR", "TURSO_DATABASE_URL", "TURSO_AUTH_TOKEN")
}
_IMPORT_TMPDIR = tempfile.TemporaryDirectory()
os.environ["DATA_DIR"] = _IMPORT_TMPDIR.name
os.environ["TURSO_DATABASE_URL"] = ""
os.environ["TURSO_AUTH_TOKEN"] = ""
atexit.register(_IMPORT_TMPDIR.cleanup)

import db
from app import create_app

for _k, _v in _IMPORT_ENV_BACKUP.items():
    if _v is None:
        os.environ.pop(_k, None)
    else:
        os.environ[_k] = _v


class ContentTrackerTestCase(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self._env_backup = {
            k: os.environ.get(k)
            for k in (
                "TURSO_DATABASE_URL",
                "TURSO_AUTH_TOKEN",
                "DATA_DIR",
                "ADMIN_MASTER_PASSWORD",
                "SECRET_KEY",
            )
        }
        os.environ.pop("TURSO_DATABASE_URL", None)
        os.environ.pop("TURSO_AUTH_TOKEN", None)
        os.environ["DATA_DIR"] = self.tmpdir.name
        os.environ["ADMIN_MASTER_PASSWORD"] = "test-master-pass"
        os.environ["SECRET_KEY"] = "test-secret"
        self.app = create_app()
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()

    def tearDown(self):
        for k, v in self._env_backup.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmpdir.cleanup()

    def _admin_create_users(self):
        # Wrong master password fails
        r = self.client.post("/admin/login", data={"password": "wrong"}, follow_redirects=True)
        self.assertIn(b"incorrecta", r.data)

        # Correct master password succeeds
        r = self.client.post("/admin/login", data={"password": "test-master-pass"}, follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"Administracion de Usuarios", r.data)

        # Create supervisor & creator
        self.client.post(
            "/admin/users",
            data={"username": "sup1", "password": "pw1", "role": "supervisor"},
        )
        self.client.post(
            "/admin/users",
            data={"username": "creator1", "password": "pw2", "role": "creador de contenido"},
        )
        self.client.post("/admin/logout")

    def _login(self, username, password):
        r = self.client.post(
            "/login",
            data={"username": username, "password": password},
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        return r

    def test_full_workflow_and_permissions(self):
        self._admin_create_users()

        # 1. Supervisor logs in and creates 2 tasks + multiple content items on task 1
        self._login("sup1", "pw1")
        r = self.client.post(
            "/tasks",
            data={
                "title": "Campaña lanzamiento",
                "description": "Paquete completo",
                "empresa_id": "__new__",
                "new_empresa": "Marca Uno",
            },
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"Campa\xc3\xb1a lanzamiento", r.data)
        self.assertIn(b"no hecho", r.data)
        self.assertIn(b"marca uno", r.data)

        self.client.post(
            "/tasks/1/items",
            data={"media_type": "instagram carrusel", "content": ""},
        )
        self.client.post(
            "/tasks/1/items",
            data={"media_type": "story", "content": "Story recordatorio"},
        )
        r_task2 = self.client.post(
            "/tasks",
            data={
                "title": "Post semanal",
                "description": "Unico post",
                "empresa_id": "1",
            },
            follow_redirects=True,
        )
        self.assertEqual(r_task2.status_code, 200)
        self.assertIn(b"Post semanal", r_task2.data)
        self.assertIn(b"general", r_task2.data)
        self.client.post("/logout")

        # 2. Creator logs in
        self._login("creator1", "pw2")

        # Creator cannot create or delete tasks or toggle review
        r = self.client.post(
            "/tasks",
            data={"title": "No permitido", "empresa_id": "1"},
            follow_redirects=True,
        )
        self.assertIn(b"Solo los supervisores", r.data)
        r = self.client.post("/tasks/1/review", data={"reviewed": "1"}, follow_redirects=True)
        self.assertIn(b"Solo los supervisores", r.data)
        r = self.client.post("/tasks/1/status", data={"status": "publicado"}, follow_redirects=True)
        self.assertIn(b"Como creador de contenido", r.data)

        # Creator can toggle item done status
        self.client.post("/tasks/1/items/1/toggle")

        # Creator can move task to en proceso, then culminado (auto sin revision)
        self.client.post("/tasks/1/status", data={"status": "en proceso"})
        r = self.client.get("/tasks/1")
        self.assertIn(b"en proceso", r.data)

        self.client.post("/tasks/1/status", data={"status": "culminado"})
        r = self.client.get("/tasks/1")
        self.assertIn(b"culminado (sin revision)", r.data)

        # Creator uploads 2 files directly to item 1 (instagram carrusel) and 1 file to item 2 (story)
        r = self.client.post(
            "/tasks/1/items/1/media",
            data={
                "files": [
                    (io.BytesIO(b"fake-img-1"), "slide1.jpg"),
                    (io.BytesIO(b"fake-img-2"), "slide2.png"),
                ],
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"instagram carrusel", r.data)
        self.assertIn(b"(2 archivos)", r.data)

        r = self.client.post(
            "/tasks/1/items/2/media",
            data={"files": [(io.BytesIO(b"fake-story"), "story1.mp4")]},
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"story1.mp4", r.data)

        # Creator creates a new item AND uploads a file directly in one dialog submit
        r = self.client.post(
            "/tasks/1/items",
            data={
                "media_type": "post",
                "content": "",
                "files": [(io.BytesIO(b"fake-post"), "post1.png")],
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"post1.png", r.data)

        r = self.client.get("/media/1")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data, b"fake-img-1")
        r.close()
        self.client.post("/logout")

        # 3. Supervisor cannot mark task 2 (no hecho) as reviewed, but can review & publish task 1 (culminado)
        self._login("sup1", "pw1")
        r_blocked = self.client.post("/tasks/2/review", data={"reviewed": "1"}, follow_redirects=True)
        self.assertIn(b"Solo se puede marcar como revisado", r_blocked.data)

        self.client.post("/tasks/1/review", data={"reviewed": "1"})
        r = self.client.get("/tasks/1")
        self.assertIn(b"revisado", r.data)
        self.assertNotIn(b"culminado (sin revision)", r.data)

        self.client.post("/tasks/1/status", data={"status": "publicado"})

        # Dashboard state sort & filter
        r_asc = self.client.get("/?sort=state_asc")
        self.assertEqual(r_asc.status_code, 200)
        # Task 2 (no hecho, rank 1) should appear before Task 1 (publicado, rank 5)
        self.assertLess(r_asc.data.index(b"Post semanal"), r_asc.data.index(b"Campa\xc3\xb1a lanzamiento"))

        r_desc = self.client.get("/?sort=state_desc")
        self.assertLess(r_desc.data.index(b"Campa\xc3\xb1a lanzamiento"), r_desc.data.index(b"Post semanal"))

        r_filt = self.client.get("/?state=publicado")
        self.assertIn(b"Campa\xc3\xb1a lanzamiento", r_filt.data)
        self.assertNotIn(b"Post semanal", r_filt.data)

        # Delete item 2 removes its item_2 folder while keeping task_1/item_1's 2 files
        task_dir = Path(self.tmpdir.name) / "uploads" / "task_1"
        item1_dir = task_dir / "item_1"
        item2_dir = task_dir / "item_2"
        self.assertEqual(len(list(item1_dir.iterdir())), 2)
        self.assertEqual(len(list(item2_dir.iterdir())), 1)

        self.client.post("/tasks/1/items/2/delete")
        self.assertFalse(item2_dir.exists())
        self.assertEqual(len(list(item1_dir.iterdir())), 2)

        # Delete task removes its entire task_1 folder
        self.client.post("/tasks/1/delete")
        self.assertFalse(task_dir.exists())

    def test_empresa_creation_normalization_deduplication_and_validation(self):
        self._admin_create_users()
        self._login("sup1", "pw1")

        # Default "general" empresa exists on init_db()
        with db.get_connection() as conn:
            empresas = db.list_empresas(conn)
        self.assertEqual([e["name"] for e in empresas], ["general"])
        general_id = empresas[0]["id"]

        # Normalization helper unit checks
        self.assertEqual(db.normalize_empresa_name("Acme Corp"), "acme corp")
        self.assertEqual(db.normalize_empresa_name("ACME CORP"), "acme corp")
        self.assertEqual(db.normalize_empresa_name("  acme   corp "), "acme corp")
        self.assertEqual(db.normalize_empresa_name("\tAcme\n Corp  "), "acme corp")
        self.assertEqual(db.normalize_empresa_name("   "), "")
        with db.get_connection() as conn:
            with self.assertRaises(ValueError):
                db.get_or_create_empresa(conn, "   ")

        # a) Create task with existing empresa ("general")
        r = self.client.post(
            "/tasks",
            data={
                "title": "Tarea General",
                "description": "Usa general",
                "empresa_id": str(general_id),
            },
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"Tarea General", r.data)
        self.assertIn(b"badge-empresa", r.data)
        self.assertIn(b">general<", r.data)

        # a + b) Create task with brand-new empresa, then submit casing/whitespace variants
        for idx, raw_name in enumerate(("Acme Corp", "ACME CORP", "  acme   corp "), start=1):
            r = self.client.post(
                "/tasks",
                data={
                    "title": f"Tarea Acme {idx}",
                    "description": f"Variante {idx}",
                    "empresa_id": "__new__",
                    "new_empresa": raw_name,
                },
                follow_redirects=True,
            )
            self.assertEqual(r.status_code, 200)
            self.assertIn(b">acme corp<", r.data)
            self.assertNotIn(b">Acme Corp<", r.data)
            self.assertNotIn(b">ACME CORP<", r.data)

        with db.get_connection() as conn:
            all_emp = db.list_empresas(conn)
            acme_rows = [e for e in all_emp if e["name"] == "acme corp"]
            self.assertEqual(len(acme_rows), 1)
            self.assertEqual([e["name"] for e in all_emp], ["acme corp", "general"])
            task_emp_ids = [
                row["empresa_id"]
                for row in conn.execute(
                    "SELECT empresa_id FROM tasks WHERE title LIKE 'Tarea Acme %' ORDER BY id ASC"
                ).fetchall()
            ]
        self.assertEqual(task_emp_ids, [acme_rows[0]["id"]] * 3)

        # c) Reject invalid / missing / empty empresa payloads
        invalid_payloads = [
            ({"title": "Sin empresa"}, b"Debes seleccionar una empresa valida."),
            ({"title": "Vacia", "empresa_id": ""}, b"Debes seleccionar una empresa valida."),
            ({"title": "Invalida text", "empresa_id": "abc"}, b"Debes seleccionar una empresa valida."),
            ({"title": "Invalida zero", "empresa_id": "0"}, b"Debes seleccionar una empresa valida."),
            ({"title": "Invalida neg", "empresa_id": "-3"}, b"Debes seleccionar una empresa valida."),
            ({"title": "No existe", "empresa_id": "99999"}, b"Debes seleccionar una empresa valida."),
            (
                {"title": "Nueva vacia", "empresa_id": "__new__", "new_empresa": ""},
                b"El nombre de la empresa es obligatorio.",
            ),
            (
                {"title": "Nueva espacios", "empresa_id": "__new__", "new_empresa": "   \t "},
                b"El nombre de la empresa es obligatorio.",
            ),
        ]
        for payload, expected_msg in invalid_payloads:
            r = self.client.post("/tasks", data=payload, follow_redirects=True)
            self.assertEqual(r.status_code, 200)
            self.assertIn(expected_msg, r.data)

        with db.get_connection() as conn:
            total_tasks = conn.execute("SELECT COUNT(*) AS cnt FROM tasks").fetchone()["cnt"]
        self.assertEqual(total_tasks, 4)

    def test_edit_task_empresa_and_validation(self):
        self._admin_create_users()
        self._login("sup1", "pw1")

        with db.get_connection() as conn:
            general = db.get_or_create_empresa(conn, "general")
            beta = db.get_or_create_empresa(conn, "Beta Studio")

        r = self.client.post(
            "/tasks",
            data={
                "title": "Campaña editable",
                "description": "Inicial",
                "empresa_id": str(general["id"]),
            },
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn(b">general<", r.data)

        # Switch to existing empresa
        r = self.client.post(
            "/tasks/1/edit",
            data={
                "title": "Campaña editable",
                "description": "Cambiada a beta",
                "empresa_id": str(beta["id"]),
            },
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"Tarea actualizada.", r.data)
        self.assertIn(b">beta studio<", r.data)

        # Edit to a brand-new lowercase-normalized empresa
        r = self.client.post(
            "/tasks/1/edit",
            data={
                "title": "Campaña editable v2",
                "description": "Cambiada a gamma",
                "empresa_id": "__new__",
                "new_empresa": "  GAMMA   Labs ",
            },
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"Tarea actualizada.", r.data)
        self.assertIn(b">gamma labs<", r.data)

        # Invalid empresa on edit is rejected and preserves current empresa
        r = self.client.post(
            "/tasks/1/edit",
            data={
                "title": "Campaña editable v2",
                "description": "Invalida",
                "empresa_id": "__new__",
                "new_empresa": "   ",
            },
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"El nombre de la empresa es obligatorio.", r.data)
        self.assertIn(b">gamma labs<", r.data)

        with db.get_connection() as conn:
            row = conn.execute(
                "SELECT t.title, e.name AS empresa_name FROM tasks t JOIN empresas e ON e.id = t.empresa_id WHERE t.id = 1"
            ).fetchone()
        self.assertEqual(row["title"], "Campaña editable v2")
        self.assertEqual(row["empresa_name"], "gamma labs")

    def test_dashboard_empresa_filter_combined_and_pill_counts(self):
        self._admin_create_users()
        self._login("sup1", "pw1")

        # Seed two empresas and tasks across distinct states
        self.client.post(
            "/tasks",
            data={
                "title": "Lanzamiento Q1",
                "description": "Plan inicial",
                "empresa_id": "__new__",
                "new_empresa": "Acme",
            },
        )  # id=1, no hecho
        self.client.post(
            "/tasks",
            data={
                "title": "Video Promo",
                "description": "Edicion clip",
                "empresa_id": "__new__",
                "new_empresa": "Acme",
            },
        )  # id=2
        self.client.post("/tasks/2/status", data={"status": "en proceso"})

        self.client.post(
            "/tasks",
            data={
                "title": "Post Viejo",
                "description": "Ya salio",
                "empresa_id": "__new__",
                "new_empresa": "Acme",
            },
        )  # id=3
        self.client.post("/tasks/3/status", data={"status": "publicado"})

        self.client.post(
            "/tasks",
            data={
                "title": "Campaña Beta",
                "description": "Inicio beta",
                "empresa_id": "__new__",
                "new_empresa": "Beta",
            },
        )  # id=4, no hecho
        self.client.post(
            "/tasks",
            data={
                "title": "Reel Beta",
                "description": "Falta revision",
                "empresa_id": "__new__",
                "new_empresa": "Beta",
            },
        )  # id=5
        self.client.post("/tasks/5/status", data={"status": "culminado"})

        with db.get_connection() as conn:
            acme_id = conn.execute("SELECT id FROM empresas WHERE name = 'acme'").fetchone()["id"]
            beta_id = conn.execute("SELECT id FROM empresas WHERE name = 'beta'").fetchone()["id"]

        def extract_pill_counts(html_text):
            all_match = re.search(
                r"<span>Todas</span>\s*<span class=\"pill-count\">(\d+)</span>",
                html_text,
            )
            self.assertIsNotNone(all_match)
            counts = {"all": int(all_match.group(1))}
            for st in db.VISUAL_STATES:
                m = re.search(
                    rf"<span>{re.escape(st['label'])}</span>\s*<span class=\"pill-count\">(\d+)</span>",
                    html_text,
                )
                self.assertIsNotNone(m)
                counts[st["key"]] = int(m.group(1))
            return counts

        # Unfiltered: 5 total tasks
        r_all = self.client.get("/")
        self.assertEqual(r_all.status_code, 200)
        counts_all = extract_pill_counts(r_all.data.decode("utf-8"))
        self.assertEqual(
            counts_all,
            {
                "all": 5,
                "no_hecho": 2,
                "en_proceso": 1,
                "culminado_sin_revision": 1,
                "culminado": 0,
                "publicado": 1,
            },
        )

        # Filter by empresa=acme -> 3 tasks and pill counts reflect acme only
        r_acme = self.client.get(f"/?empresa={acme_id}")
        self.assertEqual(r_acme.status_code, 200)
        acme_html = r_acme.data.decode("utf-8")
        self.assertIn("Lanzamiento Q1", acme_html)
        self.assertIn("Video Promo", acme_html)
        self.assertIn("Post Viejo", acme_html)
        self.assertNotIn("Campaña Beta", acme_html)
        self.assertNotIn("Reel Beta", acme_html)
        self.assertEqual(
            extract_pill_counts(acme_html),
            {
                "all": 3,
                "no_hecho": 1,
                "en_proceso": 1,
                "culminado_sin_revision": 0,
                "culminado": 0,
                "publicado": 1,
            },
        )
        # Filter pills preserve active empresa parameter
        self.assertIn(f"empresa={acme_id}", acme_html)
        self.assertIn(f"state=en_proceso&amp;empresa={acme_id}", acme_html)

        # Combined empresa + state filter
        r_acme_state = self.client.get(f"/?empresa={acme_id}&state=en_proceso")
        self.assertEqual(r_acme_state.status_code, 200)
        state_html = r_acme_state.data.decode("utf-8")
        self.assertIn("Video Promo", state_html)
        self.assertNotIn("Lanzamiento Q1", state_html)
        self.assertNotIn("Post Viejo", state_html)
        self.assertEqual(extract_pill_counts(state_html)["all"], 3)

        # Combined empresa + sort=state_desc
        r_acme_desc = self.client.get(f"/?empresa={acme_id}&sort=state_desc")
        self.assertEqual(r_acme_desc.status_code, 200)
        desc_html = r_acme_desc.data.decode("utf-8")
        self.assertLess(desc_html.index("Post Viejo"), desc_html.index("Video Promo"))
        self.assertLess(desc_html.index("Video Promo"), desc_html.index("Lanzamiento Q1"))

        # Search q matching empresa name + combined empresa/q + empty reset link
        r_search_emp = self.client.get("/?q=beta")
        self.assertEqual(r_search_emp.status_code, 200)
        self.assertIn("Campaña Beta".encode("utf-8"), r_search_emp.data)
        self.assertIn(b"Reel Beta", r_search_emp.data)
        self.assertNotIn(b"Lanzamiento Q1", r_search_emp.data)

        r_combo_q = self.client.get(f"/?empresa={acme_id}&q=video")
        self.assertEqual(r_combo_q.status_code, 200)
        self.assertIn(b"Video Promo", r_combo_q.data)
        self.assertNotIn(b"Lanzamiento Q1", r_combo_q.data)

        r_empty = self.client.get(f"/?empresa={beta_id}&state=publicado")
        self.assertEqual(r_empty.status_code, 200)
        self.assertIn(b"Ver todas", r_empty.data)

    def test_legacy_db_auto_migration(self):
        prev_data_dir = os.environ.get("DATA_DIR")
        with tempfile.TemporaryDirectory() as legacy_dir:
            os.environ["DATA_DIR"] = legacy_dir
            try:
                legacy_db_path = Path(legacy_dir) / "app.db"
                raw_conn = sqlite3.connect(legacy_db_path)
                raw_conn.executescript(
                    """
                    CREATE TABLE users (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        username TEXT UNIQUE NOT NULL,
                        password_hash TEXT NOT NULL,
                        role TEXT NOT NULL CHECK(role IN ('supervisor', 'creador de contenido')),
                        created_at TEXT NOT NULL DEFAULT (datetime('now'))
                    );
                    CREATE TABLE tasks (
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
                    CREATE TABLE task_items (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
                        content TEXT NOT NULL,
                        is_done INTEGER NOT NULL DEFAULT 0 CHECK(is_done IN (0, 1)),
                        created_at TEXT NOT NULL DEFAULT (datetime('now'))
                    );
                    CREATE TABLE task_media (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
                        media_type TEXT NOT NULL,
                        group_id TEXT NOT NULL DEFAULT '',
                        original_filename TEXT NOT NULL,
                        stored_filename TEXT NOT NULL,
                        mime_type TEXT NOT NULL DEFAULT '',
                        uploaded_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
                        created_at TEXT NOT NULL DEFAULT (datetime('now'))
                    );
                    INSERT INTO tasks (title, description, status, reviewed)
                    VALUES ('Legacy Task', 'Creada antes de empresas', 'en proceso', 0);
                    """
                )
                raw_conn.commit()
                raw_conn.close()

                db.init_db()

                with db.get_connection() as conn:
                    general = conn.execute(
                        "SELECT id, name FROM empresas WHERE name = 'general'"
                    ).fetchone()
                    self.assertIsNotNone(general)
                    migrated_task = conn.execute(
                        "SELECT id, title, empresa_id FROM tasks WHERE title = 'Legacy Task'"
                    ).fetchone()
                    self.assertIsNotNone(migrated_task)
                    self.assertEqual(migrated_task["empresa_id"], general["id"])
                    app_meta_table = conn.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'app_meta'"
                    ).fetchone()
                    self.assertIsNotNone(app_meta_table)

                # Boot Flask app against the migrated DB and verify dashboard + detail render
                legacy_app = create_app()
                legacy_app.config["TESTING"] = True
                legacy_client = legacy_app.test_client()
                legacy_client.post("/admin/login", data={"password": "test-master-pass"})
                legacy_client.post(
                    "/admin/users",
                    data={"username": "leg_sup", "password": "pw", "role": "supervisor"},
                )
                legacy_client.post("/admin/logout")
                legacy_client.post("/login", data={"username": "leg_sup", "password": "pw"})

                r_dash = legacy_client.get("/")
                self.assertEqual(r_dash.status_code, 200)
                self.assertIn(b"Legacy Task", r_dash.data)
                self.assertIn(b">general<", r_dash.data)

                r_det = legacy_client.get(f"/tasks/{migrated_task['id']}")
                self.assertEqual(r_det.status_code, 200)
                self.assertIn(b"Legacy Task", r_det.data)
                self.assertIn(b">general<", r_det.data)
            finally:
                if prev_data_dir is None:
                    os.environ.pop("DATA_DIR", None)
                else:
                    os.environ["DATA_DIR"] = prev_data_dir

    def test_monthly_cleanup_automatic_idempotence_and_admin_manual(self):
        # Part 1: Isolated DB verifying run_monthly_cleanup(force=False) across months
        prev_data_dir = os.environ.get("DATA_DIR")
        with tempfile.TemporaryDirectory() as cleanup_dir:
            os.environ["DATA_DIR"] = cleanup_dir
            try:
                db.init_db()
                uploads_root = Path(cleanup_dir) / "uploads"

                with db.get_connection() as conn:
                    conn.execute(
                        "INSERT INTO users (username, password_hash, role) VALUES (?, ?, ?)",
                        ("keep_user", "hash", "supervisor"),
                    )
                    emp_alpha = db.get_or_create_empresa(conn, "Alpha Brand")
                    general = db.get_or_create_empresa(conn, "general")

                    # 1) publicado from last month (2026-10) -> should be deleted in 2026-11
                    t1 = conn.execute(
                        """
                        INSERT INTO tasks (title, description, empresa_id, status, reviewed, created_at, updated_at)
                        VALUES ('Old Published', '', ?, 'publicado', 1, '2026-10-01 10:00:00', '2026-10-20 12:00:00')
                        """,
                        (emp_alpha["id"],),
                    ).lastrowid
                    i1 = conn.execute(
                        "INSERT INTO task_items (task_id, media_type, content) VALUES (?, 'post', 'item1')",
                        (t1,),
                    ).lastrowid
                    conn.execute(
                        """
                        INSERT INTO task_media (task_id, item_id, media_type, original_filename, stored_filename)
                        VALUES (?, ?, 'post', 'old.jpg', 'old.jpg')
                        """,
                        (t1, i1),
                    )

                    # 2) publicado from current month (2026-11) -> kept in 2026-11, deleted in 2026-12
                    t2 = conn.execute(
                        """
                        INSERT INTO tasks (title, description, empresa_id, status, reviewed, created_at, updated_at)
                        VALUES ('Current Published', '', ?, 'publicado', 1, '2026-11-02 10:00:00', '2026-11-05 09:00:00')
                        """,
                        (emp_alpha["id"],),
                    ).lastrowid
                    i2 = conn.execute(
                        "INSERT INTO task_items (task_id, media_type, content) VALUES (?, 'post', 'item2')",
                        (t2,),
                    ).lastrowid
                    conn.execute(
                        """
                        INSERT INTO task_media (task_id, item_id, media_type, original_filename, stored_filename)
                        VALUES (?, ?, 'post', 'cur.jpg', 'cur.jpg')
                        """,
                        (t2, i2),
                    )

                    # 3) en proceso from last month (2026-10) -> always preserved
                    t3 = conn.execute(
                        """
                        INSERT INTO tasks (title, description, empresa_id, status, reviewed, created_at, updated_at)
                        VALUES ('Old Active', '', ?, 'en proceso', 0, '2026-10-03 10:00:00', '2026-10-15 08:00:00')
                        """,
                        (general["id"],),
                    ).lastrowid
                    i3 = conn.execute(
                        "INSERT INTO task_items (task_id, media_type, content) VALUES (?, 'story', 'item3')",
                        (t3,),
                    ).lastrowid
                    conn.execute(
                        """
                        INSERT INTO task_media (task_id, item_id, media_type, original_filename, stored_filename)
                        VALUES (?, ?, 'story', 'active.mp4', 'active.mp4')
                        """,
                        (t3, i3),
                    )

                for tid, iid, fname in ((t1, i1, "old.jpg"), (t2, i2, "cur.jpg"), (t3, i3, "active.mp4")):
                    item_dir = uploads_root / f"task_{tid}" / f"item_{iid}"
                    item_dir.mkdir(parents=True, exist_ok=True)
                    (item_dir / fname).write_bytes(b"media-bytes")

                # Run cleanup for Nov 2026
                res1 = db.run_monthly_cleanup(
                    force=False, now=datetime(2026, 11, 20, 14, 30, tzinfo=timezone.utc)
                )
                self.assertTrue(res1["ran"])
                self.assertEqual(res1["month"], "2026-11")
                self.assertEqual(res1["deleted_count"], 1)
                self.assertEqual(res1["deleted_ids"], [t1])

                self.assertFalse((uploads_root / f"task_{t1}").exists())
                self.assertTrue((uploads_root / f"task_{t2}" / f"item_{i2}" / "cur.jpg").exists())
                self.assertTrue((uploads_root / f"task_{t3}" / f"item_{i3}" / "active.mp4").exists())

                with db.get_connection() as conn:
                    remaining_tasks = [
                        r["id"] for r in conn.execute("SELECT id FROM tasks ORDER BY id ASC").fetchall()
                    ]
                    self.assertEqual(remaining_tasks, [t2, t3])
                    self.assertEqual(
                        conn.execute("SELECT COUNT(*) AS c FROM task_items WHERE task_id = ?", (t1,)).fetchone()["c"],
                        0,
                    )
                    self.assertEqual(
                        conn.execute("SELECT COUNT(*) AS c FROM task_media WHERE task_id = ?", (t1,)).fetchone()["c"],
                        0,
                    )
                    self.assertEqual(
                        conn.execute("SELECT COUNT(*) AS c FROM users WHERE username = 'keep_user'").fetchone()["c"],
                        1,
                    )
                    self.assertEqual(
                        [e["name"] for e in db.list_empresas(conn)],
                        ["alpha brand", "general"],
                    )

                # Calling again in the same month (2026-11) is a no-op
                res2 = db.run_monthly_cleanup(
                    force=False, now=datetime(2026, 11, 29, 23, 59, tzinfo=timezone.utc)
                )
                self.assertFalse(res2["ran"])
                self.assertEqual(res2["deleted_count"], 0)
                self.assertEqual(res2["deleted_ids"], [])

                # Advancing to next month (2026-12) runs cleanup again and prunes t2
                res3 = db.run_monthly_cleanup(
                    force=False, now=datetime(2026, 12, 1, 0, 5, tzinfo=timezone.utc)
                )
                self.assertTrue(res3["ran"])
                self.assertEqual(res3["month"], "2026-12")
                self.assertEqual(res3["deleted_count"], 1)
                self.assertEqual(res3["deleted_ids"], [t2])
                self.assertFalse((uploads_root / f"task_{t2}").exists())
                self.assertTrue((uploads_root / f"task_{t3}" / f"item_{i3}" / "active.mp4").exists())

                with db.get_connection() as conn:
                    remaining_tasks = [
                        r["id"] for r in conn.execute("SELECT id FROM tasks ORDER BY id ASC").fetchall()
                    ]
                    self.assertEqual(remaining_tasks, [t3])
                    self.assertEqual(
                        [e["name"] for e in db.list_empresas(conn)],
                        ["alpha brand", "general"],
                    )
                    status = db.get_cleanup_status(conn)
                self.assertEqual(
                    status,
                    {
                        "last_month": "2026-12",
                        "last_at": "2026-12-01 00:05:00",
                        "last_deleted": 1,
                    },
                )
            finally:
                if prev_data_dir is None:
                    os.environ.pop("DATA_DIR", None)
                else:
                    os.environ["DATA_DIR"] = prev_data_dir

        # Part 2: POST /admin/cleanup manual trigger & /admin status rendering
        r_unauth = self.client.post("/admin/cleanup", follow_redirects=False)
        self.assertEqual(r_unauth.status_code, 302)
        self.assertIn("/admin/login", r_unauth.headers["Location"])

        self._admin_create_users()
        self._login("sup1", "pw1")
        self.client.post(
            "/tasks",
            data={"title": "Publicada antigua", "description": "Para borrar", "empresa_id": "1"},
        )
        self.client.post("/tasks/1/status", data={"status": "publicado"})
        self.client.post(
            "/tasks/1/items",
            data={
                "media_type": "post",
                "content": "adjunto",
                "files": [(io.BytesIO(b"old-img"), "old.png")],
            },
            content_type="multipart/form-data",
        )
        # Backdate task 1 to a previous month in SQLite
        with db.get_connection() as conn:
            conn.execute(
                "UPDATE tasks SET updated_at = '2020-01-15 12:00:00' WHERE id = 1"
            )
        task1_dir = Path(self.tmpdir.name) / "uploads" / "task_1"
        self.assertTrue(task1_dir.exists())

        self.client.post("/admin/login", data={"password": "test-master-pass"})
        r_cleanup = self.client.post("/admin/cleanup", follow_redirects=True)
        self.assertEqual(r_cleanup.status_code, 200)
        html = r_cleanup.data.decode("utf-8")
        self.assertIn("Limpieza mensual ejecutada: 1 tarea(s) publicada(s) eliminada(s).", html)
        self.assertIn("Limpieza mensual", html)
        current_month = datetime.now(timezone.utc).strftime("%Y-%m")
        self.assertIn(current_month, html)
        self.assertFalse(task1_dir.exists())

        with db.get_connection() as conn:
            self.assertIsNone(
                conn.execute("SELECT id FROM tasks WHERE id = 1").fetchone()
            )

    def test_dark_mode_css_and_template_smoke(self):
        with self.client.get("/static/style.css") as r_css:
            self.assertEqual(r_css.status_code, 200)
            css = r_css.data.decode("utf-8")

        self.assertIn("color-scheme: dark", css)
        self.assertIn("#040814", css)
        self.assertIn("#f43f5e", css)
        for selector in (
            ".badge-empresa",
            ".empresa-select",
            ".new-empresa-wrap",
            ".field-hint",
            ".cleanup-box",
            ".cleanup-row",
        ):
            self.assertIn(selector, css)

        # Ensure no light page/surface/input backgrounds remain
        for light_bg in (
            "--bg: #ffffff",
            "--surface: #ffffff",
            "background: #ffffff",
            "background-color: #ffffff",
            "#f8f8fb",
            "#e9e8ef",
            "#eff4ff",
            "#f0fdf4",
        ):
            self.assertNotIn(light_bg, css.lower())

        white_lines = [
            line.strip()
            for line in css.splitlines()
            if "#ffffff" in line.lower()
        ]
        self.assertTrue(white_lines)
        for line in white_lines:
            self.assertTrue(line.startswith("color:"), f"Unexpected #ffffff usage: {line}")

        with self.client.get("/static/logo.png") as r_logo:
            self.assertEqual(r_logo.status_code, 200)
            self.assertTrue(r_logo.data.startswith(b"\x89PNG\r\n\x1a\n"))

        # Verify templates render new UI hooks cleanly and show Zenda Tracker + REC VZLA logo branding
        r_login = self.client.get("/login")
        self.assertEqual(r_login.status_code, 200)
        self.assertIn(b"Zenda Tracker", r_login.data)
        self.assertNotIn(b"Content Tracker", r_login.data)
        self.assertIn(b"/static/logo.png", r_login.data)
        self.assertIn(b'alt="REC VZLA"', r_login.data)

        r_admin_login = self.client.get("/admin/login")
        self.assertEqual(r_admin_login.status_code, 200)
        self.assertIn(b"/static/logo.png", r_admin_login.data)
        self.assertIn(b'alt="REC VZLA"', r_admin_login.data)

        self._admin_create_users()
        self._login("sup1", "pw1")
        self.client.post(
            "/tasks",
            data={"title": "Dark UI Task", "description": "Check", "empresa_id": "1"},
        )
        r_dash = self.client.get("/")
        self.assertEqual(r_dash.status_code, 200)
        self.assertIn(b"Zenda Tracker", r_dash.data)
        self.assertNotIn(b"Content Tracker", r_dash.data)
        self.assertIn(b"/static/logo.png", r_dash.data)
        self.assertIn(b'alt="REC VZLA"', r_dash.data)
        dash_html = r_dash.data.decode("utf-8")
        self.assertIn('class="empresa-select"', dash_html)
        self.assertIn('class="badge badge-empresa"', dash_html)
        self.assertIn('id="new-empresa-select"', dash_html)
        self.assertIn('id="new-empresa-wrap"', dash_html)

        r_detail = self.client.get("/tasks/1")
        self.assertEqual(r_detail.status_code, 200)
        detail_html = r_detail.data.decode("utf-8")
        self.assertIn('class="badge badge-empresa"', detail_html)
        self.assertIn('id="edit-empresa-select"', detail_html)
        self.assertIn('id="edit-empresa-wrap"', detail_html)

        self.client.post("/admin/login", data={"password": "test-master-pass"})
        r_admin = self.client.get("/admin")
        self.assertEqual(r_admin.status_code, 200)
        admin_html = r_admin.data.decode("utf-8")
        self.assertIn("cleanup-box", admin_html)
        self.assertIn("cleanup-row", admin_html)
        self.assertIn("/admin/cleanup", admin_html)


class TursoBackendTestCase(unittest.TestCase):
    def setUp(self):
        self._env_backup = {
            k: os.environ.get(k)
            for k in ("TURSO_DATABASE_URL", "TURSO_AUTH_TOKEN", "VERCEL", "DATA_DIR")
        }

    def tearDown(self):
        for k, v in self._env_backup.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_url_normalization_and_env_detection(self):
        os.environ.pop("TURSO_DATABASE_URL", None)
        self.assertFalse(db.is_turso_enabled())

        os.environ["TURSO_DATABASE_URL"] = "libsql://my-db-org.turso.io/"
        os.environ["TURSO_AUTH_TOKEN"] = "secret-token"
        self.assertTrue(db.is_turso_enabled())
        self.assertEqual(
            db._normalize_turso_http_url("libsql://my-db-org.turso.io/"),
            "https://my-db-org.turso.io",
        )
        self.assertEqual(
            db._normalize_turso_http_url("https://my-db-org.turso.io/"),
            "https://my-db-org.turso.io",
        )

    def test_turso_pipeline_execute_baton_and_close(self):
        os.environ["TURSO_DATABASE_URL"] = "libsql://demo-org.turso.io"
        os.environ["TURSO_AUTH_TOKEN"] = "tok_123"

        captured_calls = []

        class FakeResponse:
            def __init__(self, payload):
                self._payload = payload

            def read(self):
                return json.dumps(self._payload).encode("utf-8")

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        responses = iter(
            [
                {
                    "baton": "baton-1",
                    "base_url": None,
                    "results": [
                        {"type": "ok", "response": {"type": "execute", "result": {"cols": [], "rows": []}}},
                        {
                            "type": "ok",
                            "response": {
                                "type": "execute",
                                "result": {
                                    "cols": [
                                        {"name": "id", "decltype": "INTEGER"},
                                        {"name": "username", "decltype": "TEXT"},
                                    ],
                                    "rows": [
                                        [
                                            {"type": "integer", "value": "7"},
                                            {"type": "text", "value": "alice"},
                                        ]
                                    ],
                                    "affected_row_count": 1,
                                    "last_insert_rowid": "7",
                                },
                            },
                        },
                    ],
                },
                {
                    "baton": None,
                    "base_url": None,
                    "results": [{"type": "ok", "response": {"type": "close"}}],
                },
            ]
        )

        def fake_urlopen(req, timeout=15.0):
            captured_calls.append(
                {
                    "url": req.full_url,
                    "auth": req.headers.get("Authorization"),
                    "body": json.loads(req.data.decode("utf-8")),
                }
            )
            return FakeResponse(next(responses))

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            with db.get_connection() as conn:
                cur = conn.execute(
                    "SELECT id, username FROM users WHERE id = ? AND active = ?",
                    (7, True),
                )
                row = cur.fetchone()
                self.assertIsNotNone(row)
                self.assertEqual(row["id"], 7)
                self.assertEqual(row["username"], "alice")
                self.assertEqual(row[1], "alice")
                self.assertEqual(dict(row), {"id": 7, "username": "alice"})
                self.assertEqual(cur.lastrowid, 7)
                self.assertEqual(cur.rowcount, 1)

        # First call: PRAGMA foreign_keys + SELECT; second call: close stream with baton-1
        self.assertEqual(len(captured_calls), 2)
        self.assertEqual(captured_calls[0]["url"], "https://demo-org.turso.io/v2/pipeline")
        self.assertEqual(captured_calls[0]["auth"], "Bearer tok_123")
        self.assertEqual(captured_calls[0]["body"]["requests"][0]["stmt"]["sql"], "PRAGMA foreign_keys = ON;")
        self.assertEqual(
            captured_calls[0]["body"]["requests"][1]["stmt"]["args"],
            [{"type": "integer", "value": "7"}, {"type": "integer", "value": "1"}],
        )
        self.assertEqual(captured_calls[1]["body"]["baton"], "baton-1")
        self.assertEqual(captured_calls[1]["body"]["requests"], [{"type": "close"}])

    def test_turso_sql_error_raises_database_error(self):
        os.environ["TURSO_DATABASE_URL"] = "libsql://demo-org.turso.io"
        os.environ["TURSO_AUTH_TOKEN"] = "tok_123"

        class FakeErrorResponse:
            def read(self):
                return json.dumps(
                    {
                        "baton": None,
                        "results": [
                            {"type": "error", "error": {"code": "SQLITE_CONSTRAINT", "message": "UNIQUE constraint failed"}}
                        ],
                    }
                ).encode("utf-8")

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        with patch("urllib.request.urlopen", return_value=FakeErrorResponse()):
            with self.assertRaises(db.TursoDatabaseError):
                with db.get_connection() as conn:
                    conn.execute("INSERT INTO users (username) VALUES (?)", ("dup",))

    def test_add_column_if_missing_handles_concurrent_duplicate_column(self):
        class FakeConn:
            def __init__(self, exc_to_raise):
                self._exc = exc_to_raise

            def execute(self, sql):
                if sql.startswith("PRAGMA table_info"):
                    return type("Cur", (), {"fetchall": staticmethod(lambda: [])})()
                raise self._exc

        db._add_column_if_missing(
            FakeConn(sqlite3.OperationalError("duplicate column name: empresa_id")),
            "tasks",
            "empresa_id",
            "INTEGER REFERENCES empresas(id)",
        )
        db._add_column_if_missing(
            FakeConn(db.TursoDatabaseError("SQLITE_ERROR: duplicate column name: empresa_id")),
            "tasks",
            "empresa_id",
            "INTEGER REFERENCES empresas(id)",
        )

        with self.assertRaises(db.TursoDatabaseError):
            db._add_column_if_missing(
                FakeConn(db.TursoDatabaseError("SQLITE_ERROR: syntax error")),
                "tasks",
                "empresa_id",
                "INTEGER REFERENCES empresas(id)",
            )


if __name__ == "__main__":
    unittest.main()
