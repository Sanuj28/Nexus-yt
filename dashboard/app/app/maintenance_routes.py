"""HTTP routes for Settings -> Site Backup and Site Update (logic in
maintenance.py and github_backup.py).

Every route needs a session, every change needs the CSRF token, and anything
that exposes secrets or runs new code also needs the admin password again.
"""
from __future__ import annotations

import asyncio
import os
import pathlib
import signal
import tempfile
import threading

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from starlette.concurrency import run_in_threadpool

from . import config, control, db, deps, env_store, github_backup, maintenance, security

router = APIRouter(prefix="/api/maintenance")


def _paths() -> maintenance.Paths:
    return maintenance.Paths(app_dir=config.APP_DIR, data_dir=config.DATA_DIR)


def _error(exc: Exception) -> JSONResponse:
    return JSONResponse({"error": str(exc)}, status_code=400)


def _guard(request: Request, action: str) -> dict:
    session = deps.require_session_api(request)
    deps.require_csrf(request, session)
    deps.require_rate_limit(session, "maintenance_" + action, max_calls=6, window_seconds=60)
    return session


async def _body(request: Request) -> dict:
    try:
        data = await request.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="Invalid request")
    return data


def _require_password(request: Request, session: dict, password: object) -> None:
    """Shares the login lockout, so a stolen session cannot guess passwords."""
    ip = deps.client_ip(request)
    username = session["username"]
    if security.is_locked_out(ip, username):
        raise HTTPException(status_code=429, detail="Too many wrong passwords. Try again in 15 minutes.")
    with db.get_conn() as conn:
        row = conn.execute("SELECT password_hash FROM users WHERE id=?", (session["user_id"],)).fetchone()
    ok = isinstance(password, str) and bool(row) and security.verify_password(password, row["password_hash"])
    security.record_login_attempt(ip, username, ok)
    if not ok:
        db.audit(username, "maintenance_bad_password", ip=ip)
        # 403, not 401: the page treats 401 as "logged out".
        raise HTTPException(status_code=403, detail="Wrong admin password")
    security.clear_login_failures(ip, username)


async def _run(func, *args):
    def locked():
        with maintenance.exclusive():
            return func(*args)
    return await run_in_threadpool(locked)


def _require_not_recording() -> None:
    """A recording is a child of this service, so a restart would cut it off.
    If the status cannot be read, assume it is not safe."""
    try:
        recording = control.record_stream_action("status").get("recording")
    except Exception as exc:
        raise maintenance.MaintenanceError(
            f"Could not check whether a recording is running, nothing was changed: {exc}"
        ) from exc
    if recording:
        raise maintenance.MaintenanceError("Stop the recording first. A dashboard restart would cut it off.")


def _ready(code_dir: pathlib.Path) -> None:
    """Runs just before files are replaced. The recording check is repeated
    after the start-up test because that test can take a while."""
    _require_not_recording()
    maintenance.preflight(code_dir)
    _require_not_recording()


def _restart_soon() -> bool:
    """Ends this process so systemd (Restart=always) starts the new code.
    The stream runs in separate services and keeps going."""
    if not os.environ.get("INVOCATION_ID"):  # not started by systemd
        return False
    asyncio.get_running_loop().call_later(1.0, os.kill, os.getpid(), signal.SIGTERM)
    # Open log streams or remote-desktop sockets can hold a graceful
    # shutdown open, so force the exit if it takes too long.
    force = threading.Timer(15.0, os._exit, args=(0,))
    force.daemon = True
    force.start()
    return True


def _watermark_images() -> list[pathlib.Path]:
    # written by scripts/write-watermark-image.sh
    folder = config.STREAM_APP_DIR / "watermarks"
    return [folder / f"logo{ext}" for ext in (".png", ".jpg", ".jpeg", ".webp")]


def _build_backup(folder: pathlib.Path | None, include_images: bool) -> dict:
    """folder=None adds to the saved backups; otherwise writes into folder."""
    current = env_store.read_parsed()
    return maintenance.create_backup(
        _paths(),
        db_path=config.DB_PATH,
        data_files=[config.SECRET_STORE_FILE, config.OVERLAY_CONFIG_FILE, config.BRB_SLATE_FILE],
        # allowlist: stream keys and passcodes never go into this file
        stream_env={k: current[k] for k in config.NON_SECRET_ENV_KEYS if k in current},
        settings_file=config.SETTINGS_FILE,
        secret_setting_keys=set(config.SETTINGS_SECRET_KEYS),
        images=_watermark_images() if include_images else (),
        folder=folder,
    )


def start_auto_backup() -> None:
    """Called once when the dashboard starts."""
    def report(ok: bool, detail: str) -> None:
        db.audit("system", "backup_github_auto" if ok else "backup_github_failed", detail[:200])

    github_backup.start(_paths(), _build_backup, report)


@router.get("/status")
async def status(request: Request):
    deps.require_session_api(request)

    def collect():
        paths = _paths()
        return {
            **maintenance.status(paths),
            "stats": maintenance.data_stats(config.DB_PATH, _watermark_images(), config.RECORDINGS_DIR),
            "github": github_backup.public_settings(paths),
        }

    return await run_in_threadpool(collect)


@router.post("/backups")
async def create_backup(request: Request):
    session = _guard(request, "backup")
    body = await _body(request)
    _require_password(request, session, body.get("password"))
    try:
        result = await _run(_build_backup, None, body.get("include_images", True) is True)
    except maintenance.MaintenanceError as exc:
        return _error(exc)
    db.audit(session["username"], "backup_create", result["name"], deps.client_ip(request))
    return result


@router.post("/github/settings")
async def save_github_settings(request: Request):
    session = _guard(request, "github_settings")
    body = await _body(request)
    # whoever can change this decides where the database is sent
    _require_password(request, session, body.get("password"))

    def save():
        github_backup.save_settings(
            _paths(), repo=body.get("repo"), token=body.get("token"),
            interval_hours=body.get("interval_hours"), include_images=body.get("include_images") is True,
            remove_token=body.get("remove_token") is True,
        )
        return github_backup.public_settings(_paths())

    try:
        result = await _run(save)
    except maintenance.MaintenanceError as exc:
        return _error(exc)
    detail = f"{result['repo']} every {result['interval_hours']}h" if result["interval_hours"] else result["repo"]
    db.audit(session["username"], "backup_github_settings", detail, deps.client_ip(request))
    return result


@router.post("/github/backup")
async def github_backup_now(request: Request):
    session = _guard(request, "github_backup")
    _require_password(request, session, (await _body(request)).get("password"))
    try:
        result = await _run(github_backup.run_backup, _paths(), _build_backup)
    except maintenance.MaintenanceError as exc:
        db.audit(session["username"], "backup_github_failed", str(exc)[:200], deps.client_ip(request))
        return _error(exc)
    db.audit(session["username"], "backup_github", result["name"], deps.client_ip(request))
    return result


@router.post("/backups/{name}/download")
async def download_backup(name: str, request: Request):
    session = _guard(request, "download")
    _require_password(request, session, (await _body(request)).get("password"))
    try:
        path = maintenance.backup_path(_paths(), name)
    except maintenance.MaintenanceError as exc:
        return _error(exc)
    db.audit(session["username"], "backup_download", name, deps.client_ip(request))
    return FileResponse(path, media_type="application/zip", filename=name, headers={"Cache-Control": "no-store"})


@router.delete("/backups/{name}")
async def delete_backup(name: str, request: Request):
    session = _guard(request, "delete")
    _require_password(request, session, (await _body(request)).get("password"))
    try:
        await _run(maintenance.delete_backup, _paths(), name)
    except maintenance.MaintenanceError as exc:
        return _error(exc)
    db.audit(session["username"], "backup_delete", name, deps.client_ip(request))
    return {"ok": True}


@router.post("/update/check")
async def check_update(request: Request):
    session = _guard(request, "check")
    length = request.headers.get("content-length", "")
    if not length.isdigit() or int(length) > maintenance.MAX_UPLOAD_BYTES + 64 * 1024:
        raise HTTPException(status_code=413, detail="The package must be 20 MB or smaller")
    form = await request.form()
    upload = form.get("package")
    if upload is None or not hasattr(upload, "read"):
        raise HTTPException(status_code=400, detail="Choose a ZIP file")
    data = await upload.read(maintenance.MAX_UPLOAD_BYTES + 1)
    if len(data) > maintenance.MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="The package must be 20 MB or smaller")

    def check():
        paths = _paths()
        paths.data_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=paths.data_dir) as tmp:
            zip_path = pathlib.Path(tmp) / "package.zip"
            zip_path.write_bytes(data)
            return maintenance.check_package(paths, zip_path)

    try:
        result = await _run(check)
    except maintenance.MaintenanceError as exc:
        return _error(exc)
    db.audit(session["username"], "update_check", result["package_id"][:10], deps.client_ip(request))
    return result


@router.post("/update/install")
async def install_update(request: Request):
    session = _guard(request, "install")
    body = await _body(request)
    _require_password(request, session, body.get("password"))
    package_id = str(body.get("package_id", ""))
    try:
        await _run(maintenance.install_update, _paths(), package_id, _ready, body.get("note", ""))
    except maintenance.MaintenanceError as exc:
        db.audit(session["username"], "update_failed", str(exc)[:200], deps.client_ip(request))
        return _error(exc)
    db.audit(session["username"], "update_install", package_id[:10], deps.client_ip(request))
    return {"ok": True, "restarting": _restart_soon()}


@router.post("/update/rollback")
async def rollback_update(request: Request):
    session = _guard(request, "rollback")
    _require_password(request, session, (await _body(request)).get("password"))
    try:
        await _run(maintenance.rollback, _paths(), _ready)
    except maintenance.MaintenanceError as exc:
        return _error(exc)
    db.audit(session["username"], "update_rollback", ip=deps.client_ip(request))
    return {"ok": True, "restarting": _restart_soon()}
