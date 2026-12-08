import io
import os
import tempfile
import unittest
from pathlib import Path

import db
from app import create_app


class ContentTrackerTestCase(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        os.environ["DATA_DIR"] = self.tmpdir.name
        os.environ["ADMIN_MASTER_PASSWORD"] = "test-master-pass"
        os.environ["SECRET_KEY"] = "test-secret"
        self.app = create_app()
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()

    def tearDown(self):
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

        # 1. Supervisor logs in and creates 2 tasks + checklist item
        self._login("sup1", "pw1")
        r = self.client.post(
            "/tasks",
            data={"title": "Reel lanzamiento", "description": "Video vertical 30s"},
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"Reel lanzamiento", r.data)
        self.assertIn(b"no hecho", r.data)

        self.client.post("/tasks/1/items", data={"content": "Grabar intro"})
        self.client.post("/tasks", data={"title": "Post semanal", "description": "Carrusel"})
        self.client.post("/logout")

        # 2. Creator logs in
        self._login("creator1", "pw2")

        # Creator cannot create or delete tasks or toggle review
        r = self.client.post("/tasks", data={"title": "No permitido"}, follow_redirects=True)
        self.assertIn(b"Solo los supervisores", r.data)
        r = self.client.post("/tasks/1/review", data={"reviewed": "1"}, follow_redirects=True)
        self.assertIn(b"Solo los supervisores", r.data)
        r = self.client.post("/tasks/1/status", data={"status": "publicado"}, follow_redirects=True)
        self.assertIn(b"Como creador de contenido", r.data)

        # Creator can toggle checklist item
        self.client.post("/tasks/1/items/1/toggle")

        # Creator can move task to en proceso, then culminado (auto sin revision)
        self.client.post("/tasks/1/status", data={"status": "en proceso"})
        r = self.client.get("/tasks/1")
        self.assertIn(b"en proceso", r.data)

        self.client.post("/tasks/1/status", data={"status": "culminado"})
        r = self.client.get("/tasks/1")
        self.assertIn(b"culminado (sin revision)", r.data)

        # Creator uploads instagram carrusel (2 files) + story (1 file)
        r = self.client.post(
            "/tasks/1/media",
            data={
                "media_type": "instagram carrusel",
                "files": [
                    (io.BytesIO(b"fake-img-1"), "slide1.jpg"),
                    (io.BytesIO(b"fake-img-2"), "slide2.png"),
                ],
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"instagram carrusel (2)", r.data)

        r = self.client.get("/media/1")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data, b"fake-img-1")
        r.close()
        self.client.post("/logout")

        # 3. Supervisor approves review & publishes, checks dashboard sort/filter
        self._login("sup1", "pw1")
        self.client.post("/tasks/1/review", data={"reviewed": "1"})
        r = self.client.get("/tasks/1")
        self.assertIn(b"revisado", r.data)
        self.assertNotIn(b"culminado (sin revision)", r.data)

        self.client.post("/tasks/1/status", data={"status": "publicado"})

        # Dashboard state sort & filter
        r_asc = self.client.get("/?sort=state_asc")
        self.assertEqual(r_asc.status_code, 200)
        # Task 2 (no hecho, rank 1) should appear before Task 1 (publicado, rank 5)
        self.assertLess(r_asc.data.index(b"Post semanal"), r_asc.data.index(b"Reel lanzamiento"))

        r_desc = self.client.get("/?sort=state_desc")
        self.assertLess(r_desc.data.index(b"Reel lanzamiento"), r_desc.data.index(b"Post semanal"))

        r_filt = self.client.get("/?state=publicado")
        self.assertIn(b"Reel lanzamiento", r_filt.data)
        self.assertNotIn(b"Post semanal", r_filt.data)

        # Delete task removes its upload directory
        upload_dir = Path(self.tmpdir.name) / "uploads" / "1"
        self.assertTrue(upload_dir.exists())
        self.client.post("/tasks/1/delete")
        self.assertFalse(upload_dir.exists())


if __name__ == "__main__":
    unittest.main()
