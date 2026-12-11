from datetime import datetime, timezone
import hmac
import mimetypes
import os
import shutil
import uuid
from functools import wraps
from pathlib import Path

from dotenv import load_dotenv
from flask import (
    Flask,
    abort,
    flash,
    g,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

import db

load_dotenv()

ALLOWED_EXTENSIONS = {
    "png",
    "jpg",
    "jpeg",
    "gif",
    "webp",
    "mp4",
    "mov",
    "webm",
    "m4v",
}

IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "gif", "webp"}
VIDEO_EXTENSIONS = {"mp4", "mov", "webm", "m4v"}


def create_app() -> Flask:
    app = Flask(__name__)
    app.secret_key = os.environ.get("SECRET_KEY", "dev-insecure-secret-change-me")
    max_mb = int(os.environ.get("MAX_UPLOAD_MB", "100"))
    app.config["MAX_CONTENT_LENGTH"] = max_mb * 1024 * 1024

    def _ensure_monthly_cleanup() -> None:
        current_month = datetime.now(timezone.utc).strftime("%Y-%m")
        if app.config.get("_LAST_CLEANUP_MONTH") != current_month:
            db.run_monthly_cleanup(force=False)
            app.config["_LAST_CLEANUP_MONTH"] = current_month

    db.init_db()
    _ensure_monthly_cleanup()

    @app.before_request
    def run_monthly_cleanup_if_needed():
        _ensure_monthly_cleanup()

    @app.before_request
    def load_logged_in_user():
        user_id = session.get("user_id")
        if user_id is None:
            g.user = None
            return
        with db.get_connection() as conn:
            g.user = conn.execute(
                "SELECT id, username, role FROM users WHERE id = ?", (user_id,)
            ).fetchone()
        if g.user is None:
            session.pop("user_id", None)

    @app.context_processor
    def inject_globals():
        return {
            "current_user": g.user,
            "is_admin": bool(session.get("is_admin")),
            "valid_statuses": db.VALID_STATUSES,
            "valid_media_types": db.VALID_MEDIA_TYPES,
            "valid_roles": db.VALID_ROLES,
            "visual_states": db.VISUAL_STATES,
        }

    def login_required(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if g.user is None:
                return redirect(url_for("login"))
            return view(*args, **kwargs)

        return wrapped

    def supervisor_required(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if g.user is None:
                return redirect(url_for("login"))
            if g.user["role"] != "supervisor":
                flash("Solo los supervisores pueden realizar esta accion.", "error")
                return redirect(request.referrer or url_for("dashboard"))
            return view(*args, **kwargs)

        return wrapped

    def admin_required(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not session.get("is_admin"):
                return redirect(url_for("admin_login"))
            return view(*args, **kwargs)

        return wrapped

    def allowed_file(filename: str) -> bool:
        return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS

    def is_image(filename: str) -> bool:
        return "." in filename and filename.rsplit(".", 1)[1].lower() in IMAGE_EXTENSIONS

    def is_video(filename: str) -> bool:
        return "." in filename and filename.rsplit(".", 1)[1].lower() in VIDEO_EXTENSIONS

    def _resolve_empresa_id(
        conn, empresa_id_raw: str, new_empresa_raw: str
    ) -> tuple[int | None, str | None]:
        empresa_id_raw = (empresa_id_raw or "").strip()
        new_empresa_raw = new_empresa_raw or ""
        if empresa_id_raw == "__new__" or (not empresa_id_raw and new_empresa_raw.strip()):
            if not db.normalize_empresa_name(new_empresa_raw):
                return None, "El nombre de la empresa es obligatorio."
            emp = db.get_or_create_empresa(conn, new_empresa_raw)
            return emp["id"], None

        try:
            emp_id = int(empresa_id_raw)
        except (TypeError, ValueError):
            return None, "Debes seleccionar una empresa valida."
        if emp_id <= 0:
            return None, "Debes seleccionar una empresa valida."

        row = conn.execute("SELECT id FROM empresas WHERE id = ?", (emp_id,)).fetchone()
        if row is None:
            return None, "Debes seleccionar una empresa valida."
        return row["id"], None

    # ------------------------------------------------------------------
    # User Authentication
    # ------------------------------------------------------------------

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if g.user is not None:
            return redirect(url_for("dashboard"))

        if request.method == "POST":
            username = request.form.get("username", "").strip()
            password = request.form.get("password", "")
            with db.get_connection() as conn:
                user = conn.execute(
                    "SELECT * FROM users WHERE username = ?", (username,)
                ).fetchone()

            if user is None or not check_password_hash(user["password_hash"], password):
                flash("Usuario o contraseña incorrectos.", "error")
            else:
                session["user_id"] = user["id"]
                return redirect(url_for("dashboard"))

        return render_template("login.html")

    @app.route("/logout", methods=["POST"])
    def logout():
        session.pop("user_id", None)
        return redirect(url_for("login"))

    # ------------------------------------------------------------------
    # Dashboard & Tasks
    # ------------------------------------------------------------------

    @app.route("/")
    @login_required
    def dashboard():
        state_filter = request.args.get("state", "all")
        empresa_filter = request.args.get("empresa", "all").strip() or "all"
        sort_by = request.args.get("sort", "state_asc")
        query = request.args.get("q", "").strip().lower()

        with db.get_connection() as conn:
            rows = conn.execute(
                """
                SELECT
                    t.*,
                    u.username AS creator_name,
                    e.name AS empresa_name,
                    (SELECT COUNT(*) FROM task_items ti WHERE ti.task_id = t.id) AS total_items,
                    (SELECT COUNT(*) FROM task_items ti WHERE ti.task_id = t.id AND ti.is_done = 1) AS done_items,
                    (SELECT COUNT(*) FROM task_media tm WHERE tm.task_id = t.id) AS media_count
                FROM tasks t
                LEFT JOIN users u ON u.id = t.created_by
                LEFT JOIN empresas e ON e.id = t.empresa_id
                ORDER BY t.updated_at DESC, t.id DESC
                """
            ).fetchall()
            empresas = db.list_empresas(conn)

        state_counts = {s["key"]: 0 for s in db.VISUAL_STATES}
        empresa_rows = []
        for row in rows:
            item = dict(row)
            if empresa_filter != "all" and str(item["empresa_id"]) != empresa_filter:
                continue
            vstate = db.get_visual_state(item["status"], item["reviewed"])
            item["visual_key"] = vstate["key"]
            item["visual_label"] = vstate["label"]
            item["visual_rank"] = vstate["rank"]
            state_counts[vstate["key"]] += 1
            empresa_rows.append(item)

        tasks = []
        for item in empresa_rows:
            if state_filter != "all" and item["visual_key"] != state_filter:
                continue
            if (
                query
                and query not in item["title"].lower()
                and query not in item["description"].lower()
                and query not in (item["empresa_name"] or "").lower()
            ):
                continue
            tasks.append(item)

        if sort_by == "state_asc":
            tasks.sort(key=lambda t: (t["visual_rank"], -t["id"]))
        elif sort_by == "state_desc":
            tasks.sort(key=lambda t: (-t["visual_rank"], -t["id"]))
        elif sort_by == "oldest":
            tasks.sort(key=lambda t: (t["created_at"], t["id"]))
        else:  # newest
            tasks.sort(key=lambda t: (t["created_at"], t["id"]), reverse=True)

        return render_template(
            "dashboard.html",
            tasks=tasks,
            total_tasks=len(empresa_rows),
            state_counts=state_counts,
            state_filter=state_filter,
            empresa_filter=empresa_filter,
            empresas=empresas,
            sort_by=sort_by,
            query=request.args.get("q", "").strip(),
        )

    @app.route("/tasks", methods=["POST"])
    @supervisor_required
    def create_task():
        title = request.form.get("title", "").strip()
        description = request.form.get("description", "").strip()
        empresa_id_raw = request.form.get("empresa_id", "").strip()
        new_empresa_raw = request.form.get("new_empresa", "")
        if not title:
            flash("El titulo de la tarea es obligatorio.", "error")
            return redirect(url_for("dashboard"))

        with db.get_connection() as conn:
            empresa_id, err = _resolve_empresa_id(conn, empresa_id_raw, new_empresa_raw)
            if err:
                flash(err, "error")
                return redirect(url_for("dashboard"))

            cur = conn.execute(
                """
                INSERT INTO tasks (title, description, empresa_id, status, reviewed, created_by)
                VALUES (?, ?, ?, 'no hecho', 0, ?)
                """,
                (title, description, empresa_id, g.user["id"]),
            )
            task_id = cur.lastrowid

        flash("Tarea creada.", "success")
        return redirect(url_for("task_detail", task_id=task_id))

    @app.route("/tasks/<int:task_id>")
    @login_required
    def task_detail(task_id: int):
        with db.get_connection() as conn:
            task_row = conn.execute(
                """
                SELECT t.*, u.username AS creator_name, e.name AS empresa_name
                FROM tasks t
                LEFT JOIN users u ON u.id = t.created_by
                LEFT JOIN empresas e ON e.id = t.empresa_id
                WHERE t.id = ?
                """,
                (task_id,),
            ).fetchone()
            if task_row is None:
                abort(404)

            empresas = db.list_empresas(conn)

            item_rows = conn.execute(
                "SELECT * FROM task_items WHERE task_id = ? ORDER BY id ASC",
                (task_id,),
            ).fetchall()

            media_rows = conn.execute(
                """
                SELECT m.*, u.username AS uploader_name
                FROM task_media m
                LEFT JOIN users u ON u.id = m.uploaded_by
                WHERE m.task_id = ?
                ORDER BY m.created_at ASC, m.id ASC
                """,
                (task_id,),
            ).fetchall()

        task = dict(task_row)
        vstate = db.get_visual_state(task["status"], task["reviewed"])
        task["visual_key"] = vstate["key"]
        task["visual_label"] = vstate["label"]

        media_by_item = {}
        for row in media_rows:
            m = dict(row)
            m["is_image"] = is_image(m["stored_filename"])
            m["is_video"] = is_video(m["stored_filename"])
            media_by_item.setdefault(m["item_id"], []).append(m)

        items = []
        for row in item_rows:
            it = dict(row)
            it["media"] = media_by_item.get(it["id"], [])
            items.append(it)

        return render_template(
            "task_detail.html",
            task=task,
            items=items,
            empresas=empresas,
        )

    @app.route("/tasks/<int:task_id>/edit", methods=["POST"])
    @supervisor_required
    def edit_task(task_id: int):
        title = request.form.get("title", "").strip()
        description = request.form.get("description", "").strip()
        empresa_id_raw = request.form.get("empresa_id", "").strip()
        new_empresa_raw = request.form.get("new_empresa", "")
        if not title:
            flash("El titulo no puede estar vacio.", "error")
            return redirect(url_for("task_detail", task_id=task_id))

        with db.get_connection() as conn:
            empresa_id, err = _resolve_empresa_id(conn, empresa_id_raw, new_empresa_raw)
            if err:
                flash(err, "error")
                return redirect(url_for("task_detail", task_id=task_id))

            conn.execute(
                """
                UPDATE tasks
                SET title = ?, description = ?, empresa_id = ?, updated_at = datetime('now')
                WHERE id = ?
                """,
                (title, description, empresa_id, task_id),
            )
        flash("Tarea actualizada.", "success")
        return redirect(url_for("task_detail", task_id=task_id))

    @app.route("/tasks/<int:task_id>/status", methods=["POST"])
    @login_required
    def update_task_status(task_id: int):
        new_status = request.form.get("status", "").strip()
        if new_status not in db.VALID_STATUSES:
            flash("Estado invalido.", "error")
            return redirect(url_for("task_detail", task_id=task_id))

        with db.get_connection() as conn:
            task = conn.execute(
                "SELECT id, status, reviewed FROM tasks WHERE id = ?", (task_id,)
            ).fetchone()
            if task is None:
                abort(404)

            if g.user["role"] == "supervisor":
                # If moving back to no hecho or en proceso, reset reviewed to 0
                reviewed = task["reviewed"]
                if new_status in ("no hecho", "en proceso"):
                    reviewed = 0
                conn.execute(
                    """
                    UPDATE tasks
                    SET status = ?, reviewed = ?, updated_at = datetime('now')
                    WHERE id = ?
                    """,
                    (new_status, reviewed, task_id),
                )
            else:
                # creador de contenido: can only start ('en proceso') or finish unchecked ('culminado', reviewed=0)
                if task["status"] == "publicado":
                    flash("No puedes modificar el estado de una tarea publicada.", "error")
                    return redirect(url_for("task_detail", task_id=task_id))
                if new_status not in ("en proceso", "culminado"):
                    flash(
                        "Como creador de contenido solo puedes pasar una tarea a 'en proceso' o 'culminado' (sin revision).",
                        "error",
                    )
                    return redirect(url_for("task_detail", task_id=task_id))

                conn.execute(
                    """
                    UPDATE tasks
                    SET status = ?, reviewed = 0, updated_at = datetime('now')
                    WHERE id = ?
                    """,
                    (new_status, task_id),
                )

        flash("Estado actualizado.", "success")
        return redirect(url_for("task_detail", task_id=task_id))

    @app.route("/tasks/<int:task_id>/review", methods=["POST"])
    @supervisor_required
    def update_task_review(task_id: int):
        reviewed_val = 1 if request.form.get("reviewed") == "1" else 0
        with db.get_connection() as conn:
            task = conn.execute(
                "SELECT id, status FROM tasks WHERE id = ?", (task_id,)
            ).fetchone()
            if task is None:
                abort(404)
            if reviewed_val == 1 and task["status"] not in ("culminado", "publicado"):
                flash(
                    "Solo se puede marcar como revisado cuando la tarea esta culminada.",
                    "error",
                )
                return redirect(url_for("task_detail", task_id=task_id))
            conn.execute(
                """
                UPDATE tasks
                SET reviewed = ?, updated_at = datetime('now')
                WHERE id = ?
                """,
                (reviewed_val, task_id),
            )

        label = "revisado" if reviewed_val else "sin revision"
        flash(f"Revision actualizada a '{label}'.", "success")
        return redirect(url_for("task_detail", task_id=task_id))

    def _task_upload_dir(task_id: int) -> Path:
        return db.get_data_dir() / "uploads" / f"task_{task_id}"

    def _item_upload_dir(task_id: int, item_id: int) -> Path:
        return _task_upload_dir(task_id) / f"item_{item_id}"

    @app.route("/tasks/<int:task_id>/delete", methods=["POST"])
    @supervisor_required
    def delete_task(task_id: int):
        with db.get_connection() as conn:
            cur = conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
            if cur.rowcount == 0:
                abort(404)

        for folder in (_task_upload_dir(task_id), db.get_data_dir() / "uploads" / str(task_id)):
            if folder.exists():
                shutil.rmtree(folder, ignore_errors=True)

        flash("Tarea eliminada.", "success")
        return redirect(url_for("dashboard"))

    # ------------------------------------------------------------------
    # Task Content Items (each item = carrusel / post / video / story)
    # ------------------------------------------------------------------

    @app.route("/tasks/<int:task_id>/items", methods=["POST"])
    @login_required
    def add_task_item(task_id: int):
        content = request.form.get("content", "").strip()
        media_type = request.form.get("media_type", "post").strip()
        if media_type not in db.VALID_MEDIA_TYPES:
            flash("Tipo de contenido invalido.", "error")
            return redirect(url_for("task_detail", task_id=task_id))

        files = [f for f in request.files.getlist("files") if f and f.filename]
        saved_count = 0
        rejected = []

        with db.get_connection() as conn:
            task = conn.execute("SELECT id FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if task is None:
                abort(404)

            cur = conn.execute(
                "INSERT INTO task_items (task_id, media_type, content) VALUES (?, ?, ?)",
                (task_id, media_type, content),
            )
            item_id = cur.lastrowid

            item_upload_dir = _item_upload_dir(task_id, item_id)
            item_upload_dir.mkdir(parents=True, exist_ok=True)

            group_id = uuid.uuid4().hex
            for f in files:
                orig_name = secure_filename(f.filename) or "archivo"
                if not allowed_file(orig_name):
                    rejected.append(f.filename)
                    continue
                ext = orig_name.rsplit(".", 1)[1].lower()
                stored_name = f"{uuid.uuid4().hex}.{ext}"
                f.save(item_upload_dir / stored_name)

                mime = f.mimetype or mimetypes.guess_type(orig_name)[0] or ""
                conn.execute(
                    """
                    INSERT INTO task_media
                        (task_id, item_id, media_type, group_id, original_filename, stored_filename, mime_type, uploaded_by)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        task_id,
                        item_id,
                        media_type,
                        group_id,
                        orig_name,
                        stored_name,
                        mime,
                        g.user["id"],
                    ),
                )
                saved_count += 1

            conn.execute(
                "UPDATE tasks SET updated_at = datetime('now') WHERE id = ?",
                (task_id,),
            )

        if saved_count:
            flash(f"Item #{item_id} creado con {saved_count} archivo(s) ({media_type}).", "success")
        else:
            flash(f"Item #{item_id} agregado ({media_type}).", "success")
        if rejected:
            flash(f"Archivos no permitidos ignorados: {', '.join(rejected)}", "error")
        return redirect(url_for("task_detail", task_id=task_id))

    @app.route("/tasks/<int:task_id>/items/<int:item_id>/toggle", methods=["POST"])
    @login_required
    def toggle_task_item(task_id: int, item_id: int):
        with db.get_connection() as conn:
            conn.execute(
                """
                UPDATE task_items
                SET is_done = CASE WHEN is_done = 1 THEN 0 ELSE 1 END
                WHERE id = ? AND task_id = ?
                """,
                (item_id, task_id),
            )
            conn.execute(
                "UPDATE tasks SET updated_at = datetime('now') WHERE id = ?",
                (task_id,),
            )
        return redirect(url_for("task_detail", task_id=task_id))

    @app.route("/tasks/<int:task_id>/items/<int:item_id>/delete", methods=["POST"])
    @supervisor_required
    def delete_task_item(task_id: int, item_id: int):
        with db.get_connection() as conn:
            media_rows = conn.execute(
                "SELECT stored_filename FROM task_media WHERE item_id = ? AND task_id = ?",
                (item_id, task_id),
            ).fetchall()
            conn.execute(
                "DELETE FROM task_items WHERE id = ? AND task_id = ?",
                (item_id, task_id),
            )
            conn.execute(
                "UPDATE tasks SET updated_at = datetime('now') WHERE id = ?",
                (task_id,),
            )

        item_dir = _item_upload_dir(task_id, item_id)
        if item_dir.exists():
            shutil.rmtree(item_dir, ignore_errors=True)
        # Clean up any legacy flat files if present
        legacy_dir = db.get_data_dir() / "uploads" / str(task_id)
        for row in media_rows:
            (legacy_dir / row["stored_filename"]).unlink(missing_ok=True)

        flash("Item eliminado.", "success")
        return redirect(url_for("task_detail", task_id=task_id))

    # ------------------------------------------------------------------
    # Media Upload & Serving (stored in uploads/task_<id>/item_<id>/)
    # ------------------------------------------------------------------

    @app.route("/tasks/<int:task_id>/items/<int:item_id>/media", methods=["POST"])
    @login_required
    def upload_item_media(task_id: int, item_id: int):
        files = request.files.getlist("files")
        valid_files = [f for f in files if f and f.filename]
        if not valid_files:
            flash("Selecciona al menos un archivo para subir.", "error")
            return redirect(url_for("task_detail", task_id=task_id))

        with db.get_connection() as conn:
            item = conn.execute(
                "SELECT id, media_type FROM task_items WHERE id = ? AND task_id = ?",
                (item_id, task_id),
            ).fetchone()
            if item is None:
                abort(404)

            media_type = item["media_type"]
            item_upload_dir = _item_upload_dir(task_id, item_id)
            item_upload_dir.mkdir(parents=True, exist_ok=True)

            group_id = uuid.uuid4().hex
            saved_count = 0
            rejected = []

            for f in valid_files:
                orig_name = secure_filename(f.filename) or "archivo"
                if not allowed_file(orig_name):
                    rejected.append(f.filename)
                    continue
                ext = orig_name.rsplit(".", 1)[1].lower()
                stored_name = f"{uuid.uuid4().hex}.{ext}"
                dest = item_upload_dir / stored_name
                f.save(dest)

                mime = f.mimetype or mimetypes.guess_type(orig_name)[0] or ""
                conn.execute(
                    """
                    INSERT INTO task_media
                        (task_id, item_id, media_type, group_id, original_filename, stored_filename, mime_type, uploaded_by)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        task_id,
                        item_id,
                        media_type,
                        group_id,
                        orig_name,
                        stored_name,
                        mime,
                        g.user["id"],
                    ),
                )
                saved_count += 1

            if saved_count:
                conn.execute(
                    "UPDATE tasks SET updated_at = datetime('now') WHERE id = ?",
                    (task_id,),
                )

        if saved_count:
            flash(f"Se subieron {saved_count} archivo(s) al item #{item_id} ({media_type}).", "success")
        if rejected:
            flash(
                f"Archivos no permitidos ignorados: {', '.join(rejected)}",
                "error",
            )
        return redirect(url_for("task_detail", task_id=task_id))

    @app.route("/media/<int:media_id>")
    @login_required
    def serve_media(media_id: int):
        with db.get_connection() as conn:
            media = conn.execute(
                "SELECT task_id, item_id, stored_filename, original_filename FROM task_media WHERE id = ?",
                (media_id,),
            ).fetchone()
        if media is None:
            abort(404)

        upload_dir = _item_upload_dir(media["task_id"], media["item_id"]) if media["item_id"] else None
        if upload_dir is None or not (upload_dir / media["stored_filename"]).exists():
            upload_dir = db.get_data_dir() / "uploads" / str(media["task_id"])

        as_attachment = request.args.get("download") == "1"
        return send_from_directory(
            upload_dir,
            media["stored_filename"],
            as_attachment=as_attachment,
            download_name=media["original_filename"],
        )

    @app.route("/tasks/<int:task_id>/media/<int:media_id>/delete", methods=["POST"])
    @login_required
    def delete_media(task_id: int, media_id: int):
        with db.get_connection() as conn:
            media = conn.execute(
                "SELECT item_id, stored_filename FROM task_media WHERE id = ? AND task_id = ?",
                (media_id, task_id),
            ).fetchone()
            if media is None:
                abort(404)
            conn.execute("DELETE FROM task_media WHERE id = ?", (media_id,))
            conn.execute(
                "UPDATE tasks SET updated_at = datetime('now') WHERE id = ?",
                (task_id,),
            )

        if media["item_id"]:
            (_item_upload_dir(task_id, media["item_id"]) / media["stored_filename"]).unlink(missing_ok=True)
        (db.get_data_dir() / "uploads" / str(task_id) / media["stored_filename"]).unlink(missing_ok=True)

        flash("Archivo eliminado.", "success")
        return redirect(url_for("task_detail", task_id=task_id))

    # ------------------------------------------------------------------
    # Admin Panel (Master Password from Environment Variable)
    # ------------------------------------------------------------------

    @app.route("/admin/login", methods=["GET", "POST"])
    def admin_login():
        if session.get("is_admin"):
            return redirect(url_for("admin_panel"))

        master_password = os.environ.get("ADMIN_MASTER_PASSWORD", "")
        if request.method == "POST":
            entered = request.form.get("password", "")
            if not master_password:
                flash(
                    "ADMIN_MASTER_PASSWORD no esta configurada en las variables de entorno.",
                    "error",
                )
            elif hmac.compare_digest(entered, master_password):
                session["is_admin"] = True
                return redirect(url_for("admin_panel"))
            else:
                flash("Contraseña maestra incorrecta.", "error")

        return render_template("admin_login.html")

    @app.route("/admin/logout", methods=["POST"])
    def admin_logout():
        session.pop("is_admin", None)
        return redirect(url_for("login"))

    @app.route("/admin")
    @admin_required
    def admin_panel():
        with db.get_connection() as conn:
            users = conn.execute(
                "SELECT id, username, role, created_at FROM users ORDER BY id ASC"
            ).fetchall()
            cleanup_status = db.get_cleanup_status(conn)
        return render_template(
            "admin_panel.html",
            users=users,
            cleanup_status=cleanup_status,
        )

    @app.route("/admin/cleanup", methods=["POST"])
    @admin_required
    def admin_run_cleanup():
        result = db.run_monthly_cleanup(force=True)
        app.config["_LAST_CLEANUP_MONTH"] = result["month"]
        flash(
            f"Limpieza mensual ejecutada: {result['deleted_count']} tarea(s) publicada(s) eliminada(s).",
            "success",
        )
        return redirect(url_for("admin_panel"))

    @app.route("/admin/users", methods=["POST"])
    @admin_required
    def admin_create_user():
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        role = request.form.get("role", "").strip()

        if not username or not password:
            flash("Usuario y contraseña son obligatorios.", "error")
            return redirect(url_for("admin_panel"))
        if role not in db.VALID_ROLES:
            flash("Rol invalido.", "error")
            return redirect(url_for("admin_panel"))

        try:
            with db.get_connection() as conn:
                conn.execute(
                    "INSERT INTO users (username, password_hash, role) VALUES (?, ?, ?)",
                    (username, generate_password_hash(password), role),
                )
            flash(f"Usuario '{username}' creado ({role}).", "success")
        except Exception:
            flash(f"El usuario '{username}' ya existe.", "error")

        return redirect(url_for("admin_panel"))

    @app.route("/admin/users/<int:user_id>/update", methods=["POST"])
    @admin_required
    def admin_update_user(user_id: int):
        role = request.form.get("role", "").strip()
        new_password = request.form.get("password", "")

        if role not in db.VALID_ROLES:
            flash("Rol invalido.", "error")
            return redirect(url_for("admin_panel"))

        with db.get_connection() as conn:
            if new_password:
                conn.execute(
                    "UPDATE users SET role = ?, password_hash = ? WHERE id = ?",
                    (role, generate_password_hash(new_password), user_id),
                )
            else:
                conn.execute(
                    "UPDATE users SET role = ? WHERE id = ?",
                    (role, user_id),
                )
        flash("Usuario actualizado.", "success")
        return redirect(url_for("admin_panel"))

    @app.route("/admin/users/<int:user_id>/delete", methods=["POST"])
    @admin_required
    def admin_delete_user(user_id: int):
        with db.get_connection() as conn:
            conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        flash("Usuario eliminado.", "success")
        return redirect(url_for("admin_panel"))

    return app


app = create_app()

if __name__ == "__main__":
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "5000"))
    debug = os.environ.get("FLASK_DEBUG", "0") == "1"
    app.run(host=host, port=port, debug=debug)
