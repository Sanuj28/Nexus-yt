"""Dashboard backup, update and rollback (Settings page).

Standard library only, with every path passed in, so it can be tested
without a server. An update replaces the dashboard's own code (app/,
static/, templates/) and nothing else: streaming scripts, systemd units,
sudoers rules and Python packages still need `sudo ./install.sh upgrade`.

An uploaded package is code that will run as the dashboard user. The routes
in maintenance_routes.py therefore ask for the admin password again before
anything from a package is executed.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import pathlib
import platform
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
import zlib
from dataclasses import dataclass

CODE_DIRS = ("app", "static", "templates")
CODE_ITEMS = (*CODE_DIRS, "requirements.txt")
# A package without these would break the dashboard, or remove the very
# page that can roll it back.
REQUIRED_FILES = (
    "app/main.py",
    "app/maintenance.py",
    "app/maintenance_routes.py",
    "templates/base.html",
    "templates/config.html",
    "static/app.js",
    "static/js/maintenance.js",
    "requirements.txt",
)
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MAX_UNPACKED_BYTES = 60 * 1024 * 1024
MAX_FILES = 2000
KEEP_BACKUPS = 10
MAX_NOTE = 60
MAX_LISTED_FILES = 500
CHUNK = 1024 * 1024
BACKUP_NAME_RE = re.compile(r"backup-\d{8}-\d{6}(-\d+)?\.zip")

_lock = threading.Lock()


class MaintenanceError(Exception):
    """A problem that is safe to show to the admin."""


class BrokenInstall(MaintenanceError):
    """A swap failed and could not be undone."""


class Busy(MaintenanceError):
    """Another backup, update or rollback holds the lock."""


@dataclass(frozen=True)
class Paths:
    app_dir: pathlib.Path
    data_dir: pathlib.Path

    @property
    def backups(self) -> pathlib.Path:
        return self.data_dir / "backups"

    @property
    def staging(self) -> pathlib.Path:
        return self.data_dir / "update-staging"

    @property
    def previous(self) -> pathlib.Path:
        return self.data_dir / "previous-code"

    @property
    def state_file(self) -> pathlib.Path:
        return self.data_dir / "update-state.json"


@contextlib.contextmanager
def exclusive():
    """Only one backup, update or rollback at a time."""
    if not _lock.acquire(blocking=False):
        raise Busy("Another backup or update is already running.")
    try:
        yield
    finally:
        _lock.release()


# ---------------------------------------------------------------- helpers

def _private_dir(path: pathlib.Path) -> pathlib.Path:
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def _remove(path: pathlib.Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    elif path.exists() or path.is_symlink():
        path.unlink()


def _code_files(root: pathlib.Path) -> dict[str, pathlib.Path]:
    """Relative posix path -> file, for every code file under root."""
    found: dict[str, pathlib.Path] = {}
    for item in CODE_ITEMS:
        base = root / item
        candidates = [base] if base.is_file() else sorted(base.rglob("*"))
        for p in candidates:
            if p.is_file() and not p.is_symlink() and "__pycache__" not in p.parts and p.suffix != ".pyc":
                found[p.relative_to(root).as_posix()] = p
    return found


def _tree_id(root: pathlib.Path) -> str:
    digest = hashlib.sha256()
    for rel, path in sorted(_code_files(root).items()):
        digest.update(rel.encode() + b"\0" + hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def _copy_code(source: pathlib.Path, dest: pathlib.Path) -> None:
    for rel, path in _code_files(source).items():
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)


# ---------------------------------------------------------------- backups

def _copy_database(db_path: pathlib.Path, dest: pathlib.Path) -> None:
    """Consistent copy of a live SQLite database, without login sessions."""
    with contextlib.closing(sqlite3.connect(db_path)) as source, contextlib.closing(sqlite3.connect(dest)) as copy:
        source.backup(copy)
        copy.execute("PRAGMA secure_delete = ON")
        tables = {r[0] for r in copy.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table in ("sessions", "login_attempts"):
            if table in tables:
                copy.execute(f"DELETE FROM {table}")  # noqa: S608 - fixed names
        copy.commit()
        copy.execute("VACUUM")


def create_backup(
    paths: Paths,
    db_path: pathlib.Path,
    data_files: list[pathlib.Path],
    stream_env: dict[str, str],
    settings_file: pathlib.Path,
    secret_setting_keys: set[str],
    images: tuple[pathlib.Path, ...] | list[pathlib.Path] = (),
    folder: pathlib.Path | None = None,
) -> dict:
    """Writes one ZIP with the database, vault, settings and dashboard code,
    plus any watermark images passed in.

    The master key is never included, so the vault in a backup still needs
    the master password. Recordings are not included.

    Without a folder the ZIP joins the saved backups and the oldest ones are
    removed. With a folder (used for uploads) the saved list is not touched.
    """
    saved = folder is None
    folder = _private_dir(paths.backups if folder is None else folder)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = folder / f"backup-{stamp}.zip"
    n = 1
    while target.exists():
        n += 1
        target = folder / f"backup-{stamp}-{n}.zip"
    partial = target.with_suffix(".part")
    included: list[str] = []
    skipped: list[str] = []
    try:
        with tempfile.TemporaryDirectory(dir=folder) as tmp, zipfile.ZipFile(
            partial, "w", zipfile.ZIP_DEFLATED
        ) as archive:
            def add_text(name: str, text: str) -> None:
                archive.writestr(name, text)
                included.append(name)

            if db_path.is_file():
                db_copy = pathlib.Path(tmp) / "dashboard.db"
                _copy_database(db_path, db_copy)
                archive.write(db_copy, "data/dashboard.db")
                included.append("data/dashboard.db")
            for path in data_files:
                if path.is_file():
                    archive.write(path, f"data/{path.name}")
                    included.append(f"data/{path.name}")
            for path in images:
                try:
                    archive.write(path, f"data/watermarks/{path.name}")
                except FileNotFoundError:
                    continue
                except PermissionError:
                    skipped.append(path.name)
                    continue
                included.append(f"data/watermarks/{path.name}")
            if settings_file.is_file():
                try:
                    settings = json.loads(settings_file.read_text(encoding="utf-8"))
                    safe = {k: v for k, v in settings.items() if k not in secret_setting_keys}
                    add_text("data/settings.json", json.dumps(safe, indent=2))
                except (ValueError, AttributeError):
                    pass  # unreadable settings are left out rather than copied with secrets
            if stream_env:
                add_text("data/stream-settings.json", json.dumps(stream_env, indent=2))
            for rel, path in _code_files(paths.app_dir).items():
                archive.write(path, f"code/dashboard/{rel}")
            add_text("manifest.json", json.dumps(
                {"created": time.time(), "data": included, "skipped": skipped, "code_id": _tree_id(paths.app_dir)},
                indent=2,
            ))
            files = len(archive.namelist())
        os.chmod(partial, 0o600)
        os.replace(partial, target)
    except (OSError, sqlite3.Error) as exc:
        raise MaintenanceError(f"Backup failed: {exc}") from exc
    finally:
        partial.unlink(missing_ok=True)
    if saved:
        for old in list_backups(paths)[KEEP_BACKUPS:]:
            (folder / old["name"]).unlink(missing_ok=True)
    return {"name": target.name, "size": target.stat().st_size, "files": files, "skipped": skipped}


def list_backups(paths: Paths) -> list[dict]:
    """Newest first."""
    if not paths.backups.is_dir():
        return []
    items = [p for p in paths.backups.iterdir() if p.is_file() and BACKUP_NAME_RE.fullmatch(p.name)]
    items.sort(key=lambda p: (p.stat().st_mtime_ns, p.name), reverse=True)
    return [{"name": p.name, "size": p.stat().st_size, "created": p.stat().st_mtime} for p in items]


def _count(files) -> dict:
    count = size = 0
    try:
        for path in files:
            try:
                info = path.stat()
            except OSError:
                continue
            if stat.S_ISREG(info.st_mode):
                count += 1
                size += info.st_size
    except OSError:
        pass  # a folder this service may not read counts as empty
    return {"count": count, "size": size}


def data_stats(db_path: pathlib.Path, images: list[pathlib.Path], recordings_dir: pathlib.Path) -> dict:
    """Sizes shown on the Site Backup tab."""
    return {
        "database": _count([db_path, db_path.with_name(db_path.name + "-wal")])["size"],
        "images": _count(images),
        "recordings": _count(recordings_dir.glob("*.mp4")),
    }


def backup_path(paths: Paths, name: str) -> pathlib.Path:
    if not BACKUP_NAME_RE.fullmatch(name):
        raise MaintenanceError("Unknown backup.")
    path = paths.backups / name
    if not path.is_file():
        raise MaintenanceError("Unknown backup.")
    return path


def delete_backup(paths: Paths, name: str) -> None:
    backup_path(paths, name).unlink()


# ---------------------------------------------------------------- update: check

def _safe_parts(info: zipfile.ZipInfo) -> list[str]:
    name = info.filename
    parts = name.rstrip("/").split("/")
    if name.startswith("/") or "\\" in name or "\0" in name or any(p in ("", ".", "..") for p in parts):
        raise MaintenanceError(f"Unsafe file path in package: {name!r}")
    if stat.S_ISLNK(info.external_attr >> 16):
        raise MaintenanceError(f"Links are not allowed in a package: {name!r}")
    return parts


def _requirements(path: pathlib.Path) -> set[str]:
    if not path.is_file():
        return set()
    lines = (line.strip() for line in path.read_text(encoding="utf-8", errors="replace").splitlines())
    return {line for line in lines if line and not line.startswith("#")}


def _extract(zip_path: pathlib.Path, dest: pathlib.Path) -> None:
    try:
        with zipfile.ZipFile(zip_path) as archive:
            infos = archive.infolist()
            if len(infos) > MAX_FILES:
                raise MaintenanceError("The package has too many files.")
            if sum(i.file_size for i in infos) > MAX_UNPACKED_BYTES:
                raise MaintenanceError("The package is too large when unpacked.")
            entries = [(i, _safe_parts(i)) for i in infos]
            # the prefix is everything up to and including the "dashboard" folder
            roots = [p[:-2] for _, p in entries if p[-3:] == ["dashboard", "app", "main.py"]]
            if len(roots) != 1:
                raise MaintenanceError("The package must contain exactly one dashboard/app/main.py.")
            prefix = roots[0]
            seen: set[str] = set()
            unpacked = 0
            for info, parts in entries:
                if info.is_dir() or parts[: len(prefix)] != prefix:
                    continue
                rest = parts[len(prefix):]
                if not rest or "__pycache__" in rest or rest[-1].endswith(".pyc"):
                    continue
                if not (rest[0] in CODE_DIRS and len(rest) > 1) and rest != ["requirements.txt"]:
                    continue
                rel = "/".join(rest)
                if rel in seen:
                    raise MaintenanceError(f"The package lists a file twice: {rel}")
                seen.add(rel)
                target = dest / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    raise MaintenanceError("The package uses an unsupported compression method.")
                # the sizes written in a ZIP can lie, so never read a whole file at once
                with archive.open(info) as source, open(target, "wb") as out:
                    while chunk := source.read(CHUNK):
                        unpacked += len(chunk)
                        if unpacked > MAX_UNPACKED_BYTES:
                            raise MaintenanceError("The package is too large when unpacked.")
                        out.write(chunk)
    except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, NotImplementedError, OSError) as exc:
        raise MaintenanceError(f"Could not read the ZIP file: {exc}") from exc


def check_package(paths: Paths, zip_path: pathlib.Path) -> dict:
    """Unpacks a package into staging and validates it. Runs none of it."""
    _private_dir(paths.data_dir)
    _remove(paths.staging)
    _private_dir(paths.staging)
    try:
        _extract(zip_path, paths.staging)
        missing = [f for f in REQUIRED_FILES if not (paths.staging / f).is_file()]
        if missing:
            raise MaintenanceError("The package is missing: " + ", ".join(missing))
        if _requirements(paths.staging / "requirements.txt") != _requirements(paths.app_dir / "requirements.txt"):
            raise MaintenanceError(
                "This update changes the Python packages. Install it on the server with: sudo ./install.sh upgrade"
            )
        for rel, path in _code_files(paths.staging).items():
            if path.suffix == ".py":
                try:
                    compile(path.read_bytes(), rel, "exec")
                except (SyntaxError, ValueError) as exc:
                    raise MaintenanceError(f"Python error in {rel}: {exc}") from exc
        new, old = _code_files(paths.staging), _code_files(paths.app_dir)
        return {
            "package_id": _tree_id(paths.staging),
            "added": sorted(new.keys() - old.keys()),
            "removed": sorted(old.keys() - new.keys()),
            "changed": sorted(k for k in new.keys() & old.keys() if new[k].read_bytes() != old[k].read_bytes()),
        }
    except Exception:
        _remove(paths.staging)
        raise


# ---------------------------------------------------------------- update: install / rollback

def preflight(code_dir: pathlib.Path) -> None:
    """Starts a separate Python that imports the new app, so code that
    cannot even load is never installed."""
    script = (
        "import sys, pathlib; root = sys.argv[1]; sys.path.insert(0, root); import app.main; "
        "app.main.app.url_path_for('rollback_update'); "
        "env = app.main.templates.env; "
        "[env.get_template(p.name) for p in pathlib.Path(root, 'templates').glob('*.html')]"
    )
    try:
        proc = subprocess.run(
            [sys.executable, "-I", "-B", "-c", script, str(code_dir)],
            cwd=code_dir, capture_output=True, text=True, timeout=60, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise MaintenanceError(f"Could not test the new version: {exc}") from exc
    if proc.returncode != 0:
        last = (proc.stderr.strip().splitlines() or ["unknown error"])[-1]
        raise MaintenanceError(f"The new version failed its start-up test, nothing was changed: {last[:300]}")


def _swap_in(paths: Paths, source: pathlib.Path) -> None:
    """Replaces the live code with source. Puts the old code back if any
    step fails."""
    incoming = outgoing = None
    moved: list[str] = []
    try:
        incoming = pathlib.Path(tempfile.mkdtemp(prefix=".incoming-", dir=paths.app_dir))
        outgoing = pathlib.Path(tempfile.mkdtemp(prefix=".outgoing-", dir=paths.app_dir))
        _copy_code(source, incoming)
        for item in CODE_ITEMS:
            moved.append(item)
            if (paths.app_dir / item).exists():
                os.replace(paths.app_dir / item, outgoing / item)
            os.replace(incoming / item, paths.app_dir / item)
    except OSError as exc:
        try:
            for item in moved:
                if (outgoing / item).exists():
                    _remove(paths.app_dir / item)
                    os.replace(outgoing / item, paths.app_dir / item)
        except OSError as again:
            outgoing = None  # keep whatever could not be moved back
            raise BrokenInstall(
                f"The update failed and the old files could not all be put back ({again}). "
                "Do not restart. Follow docs/backup-update.md on the server."
            ) from exc
        raise MaintenanceError(f"Could not replace the files, the old version was kept: {exc}") from exc
    finally:
        for folder in (incoming, outgoing):
            if folder is not None:
                shutil.rmtree(folder, ignore_errors=True)


def _changed_files(old_root: pathlib.Path, new_root: pathlib.Path) -> list[str]:
    """Files in new_root that are new or different compared with old_root."""
    old, new = _code_files(old_root), _code_files(new_root)
    return sorted(k for k, path in new.items() if k not in old or old[k].read_bytes() != path.read_bytes())


def _read_state(paths: Paths) -> dict:
    try:
        state = json.loads(paths.state_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def clean_note(note: object) -> str:
    """The admin's own label for a version: one short printable line."""
    if not isinstance(note, str):
        return ""
    return " ".join("".join(c if c.isprintable() else " " for c in note).split())[:MAX_NOTE]


def _install(paths: Paths, source: pathlib.Path, kind: str, check, note: str = "") -> None:
    check(source)
    saved = paths.data_dir / "previous-code.new"
    older = paths.data_dir / "previous-code.old"
    try:
        _remove(saved)
        _remove(older)
        _private_dir(saved)
        _copy_code(paths.app_dir, saved)
        # In place before any live file moves, so that even after a power cut
        # previous-code holds the version that was being replaced.
        if paths.previous.exists():
            os.replace(paths.previous, older)
        os.replace(saved, paths.previous)
    except OSError as exc:
        if older.exists() and not paths.previous.exists():
            os.replace(older, paths.previous)
        raise MaintenanceError(f"Could not save the current version, nothing was changed: {exc}") from exc
    try:
        files = _changed_files(paths.app_dir, source)
        _swap_in(paths, source)
    except BrokenInstall:
        raise  # previous-code is now the only complete copy of the old version
    except MaintenanceError:
        _remove(paths.previous)
        if older.exists():
            os.replace(older, paths.previous)
        raise
    shutil.rmtree(older, ignore_errors=True)
    before = _read_state(paths)
    if kind == "rollback":  # the label travels with its version
        note = clean_note(before.get("previous_note"))
    state = {
        "last_action": kind, "at": time.time(), "note": note,
        "previous_note": clean_note(before.get("note")),
        "files": files[:MAX_LISTED_FILES], "file_count": len(files),
    }
    with contextlib.suppress(OSError):
        paths.state_file.write_text(json.dumps(state), encoding="utf-8")


def install_update(paths: Paths, package_id: str, check=preflight, note: str = "") -> None:
    if not paths.staging.is_dir() or _tree_id(paths.staging) != package_id:
        raise MaintenanceError("That package is no longer ready. Upload and check it again.")
    _install(paths, paths.staging, "update", check, clean_note(note))
    _remove(paths.staging)


def rollback(paths: Paths, check=preflight) -> None:
    """Swaps back to the version that was live before the last change. The
    version being replaced is saved, so a rollback can itself be undone."""
    if not (paths.previous / "app" / "main.py").is_file():
        raise MaintenanceError("There is no previous version to restore.")
    with tempfile.TemporaryDirectory(dir=paths.data_dir) as tmp:
        source = pathlib.Path(tmp)
        _copy_code(paths.previous, source)
        _install(paths, source, "rollback", check)


def status(paths: Paths) -> dict:
    state = _read_state(paths)
    last = state if isinstance(state.get("at"), (int, float)) else None
    can_rollback = (paths.previous / "app" / "main.py").is_file()
    files, file_count = state.get("files"), state.get("file_count")
    if last and not isinstance(files, list) and can_rollback:
        # installed by a version that did not keep the list
        files = _changed_files(paths.previous, paths.app_dir)
        file_count = len(files)
        files = files[:MAX_LISTED_FILES]
    version = _tree_id(paths.app_dir)[:10]
    return {
        "backups": list_backups(paths),
        "can_rollback": can_rollback,
        "last_change": {"last_action": last.get("last_action"), "at": last["at"]} if last else None,
        "version": version,
        "note": clean_note(state.get("note")),
        "files": files if isinstance(files, list) else [],
        "file_count": file_count if isinstance(file_count, int) else None,
        "python": platform.python_version(),
    }
