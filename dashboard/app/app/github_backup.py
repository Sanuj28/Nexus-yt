"""Site Backup to GitHub (Settings page).

Each backup becomes one release, with the ZIP attached, in a repository the
admin chooses. Standard library only, so a web update needs no new packages.

Safety rules:
* Only a private repository is accepted, and this is checked again before
  every upload, because a repository can be made public later.
* The token is kept in its own owner-only file. It is never put in a backup,
  never sent back to the browser, and only ever sent to the two GitHub hosts
  below (redirects are not followed).
* Nothing already on GitHub is changed or deleted. The one exception is the
  unpublished release created by an upload that then fails.
"""
from __future__ import annotations

import contextlib
import http.client
import json
import logging
import os
import pathlib
import re
import shutil
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import maintenance
from .maintenance import MaintenanceError

logger = logging.getLogger("zoom-stream.github-backup")

API_URL = "https://api.github.com"
UPLOAD_URL_PREFIX = "https://uploads.github.com/"
API_VERSION = "2022-11-28"
INTERVAL_HOURS = (0, 6, 12, 24)  # 0 = off
RETRY_SECONDS = 3600
CHECK_EVERY_SECONDS = 60
TIMEOUT_SECONDS = 60
UPLOAD_PREFIX = "github-upload-"
REPO_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}")
TOKEN_RE = re.compile(r"[\x21-\x7e]{20,512}")  # printable, no spaces or line breaks


class GitHubError(MaintenanceError):
    """A GitHub problem that is safe to show to the admin."""


# ---------------------------------------------------------------- settings

def _config_file(paths: maintenance.Paths) -> pathlib.Path:
    return paths.data_dir / "github-backup.json"


def _token_file(paths: maintenance.Paths) -> pathlib.Path:
    return paths.data_dir / "github-token"


def _defaults() -> dict:
    return {"repo": "", "interval_hours": 0, "include_images": True,
            "last_attempt": 0, "last_ok": None, "last_error": None}


def load(paths: maintenance.Paths) -> dict:
    settings = _defaults()
    try:
        saved = json.loads(_config_file(paths).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return settings
    if not isinstance(saved, dict):
        return settings
    repo = saved.get("repo")
    if isinstance(repo, str) and REPO_RE.fullmatch(repo):
        settings["repo"] = repo
    if saved.get("interval_hours") in INTERVAL_HOURS:
        settings["interval_hours"] = saved["interval_hours"]
    settings["include_images"] = bool(saved.get("include_images", True))
    if isinstance(saved.get("last_attempt"), (int, float)):
        settings["last_attempt"] = saved["last_attempt"]
    for key in ("last_ok", "last_error"):
        value = saved.get(key)
        if isinstance(value, dict) and isinstance(value.get("at"), (int, float)):
            settings[key] = value
    return settings


def _write_private(path: pathlib.Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".part")
    partial.unlink(missing_ok=True)
    descriptor = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.replace(partial, path)


def _save(paths: maintenance.Paths, settings: dict) -> None:
    try:
        _write_private(_config_file(paths), json.dumps(settings))
    except OSError as exc:
        raise GitHubError(f"Could not save the backup settings: {exc}") from exc


def read_token(paths: maintenance.Paths) -> str:
    try:
        return _token_file(paths).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def public_settings(paths: maintenance.Paths) -> dict:
    """What the page may see. Only the last four characters of the token."""
    settings = load(paths)
    token = read_token(paths)
    return {
        "repo": settings["repo"],
        "interval_hours": settings["interval_hours"],
        "include_images": settings["include_images"],
        "token_hint": token[-4:] if token else "",
        "last_ok": settings["last_ok"],
        "last_error": settings["last_error"],
    }


def save_settings(
    paths: maintenance.Paths, *, repo: object, token: object, interval_hours: object,
    include_images: object, remove_token: object = False,
) -> None:
    """Validates and stores the settings. A repository and token are tried
    against GitHub first, so a mistake shows up now and not at 3 a.m."""
    if not isinstance(repo, str):
        raise GitHubError("Enter the repository as owner/name.")
    repo = repo.strip().removeprefix("https://github.com/").strip("/").removesuffix(".git")
    if repo and (not REPO_RE.fullmatch(repo) or repo.split("/")[1] in (".", "..")):
        raise GitHubError("Enter the repository as owner/name, for example yourname/stream-backup.")
    if type(interval_hours) is not int or interval_hours not in INTERVAL_HOURS:
        raise GitHubError("Choose Off, 6 hours, 12 hours or Daily.")
    new_token = token.strip() if isinstance(token, str) else ""
    if new_token and not TOKEN_RE.fullmatch(new_token):
        raise GitHubError("That does not look like a GitHub access token.")
    old = load(paths)
    use_token = "" if remove_token else new_token or read_token(paths)
    if interval_hours and not (repo and use_token):
        raise GitHubError("Automatic backup needs a repository and an access token.")
    if repo and use_token:
        check_repository(repo, use_token)

    settings = {**old, "repo": repo, "interval_hours": interval_hours, "include_images": bool(include_images)}
    if repo != old["repo"]:
        settings["last_ok"] = None
    if repo != old["repo"] or new_token or remove_token:
        settings["last_attempt"] = 0
        settings["last_error"] = None
    try:
        if remove_token:
            _token_file(paths).unlink(missing_ok=True)
        elif new_token:
            _write_private(_token_file(paths), new_token)
    except OSError as exc:
        raise GitHubError(f"Could not save the token: {exc}") from exc
    _save(paths, settings)


# ---------------------------------------------------------------- GitHub

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib would repeat the Authorization header to wherever a redirect
    points, so redirects are reported as errors instead."""

    def redirect_request(self, *args, **kwargs):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def _explain(code: int, body: str) -> str:
    try:
        message = str(json.loads(body).get("message", ""))[:200]
    except (ValueError, AttributeError):
        message = ""
    if code == 401:
        return "GitHub did not accept the token. Create a new one and paste it here."
    if code in (403, 429):
        return (f"GitHub refused the request ({message or code}). The token needs "
                "Contents: Read and write on this repository.")
    if code == 404:
        return "Repository not found, or the token has no access to it."
    if code == 422 and "empty" in body.lower():
        return "The repository is empty. Add a README file to it on GitHub, then try again."
    if 300 <= code < 400:
        return "GitHub says this repository has moved. Enter its current owner/name."
    return f"GitHub error {code}: {message or 'no details'}"


def _request(method: str, url: str, token: str, data=None, headers: dict | None = None) -> dict:
    request = urllib.request.Request(url, data=data, method=method, headers={
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": API_VERSION,
        "User-Agent": "zoom-stream-dashboard",
        **(headers or {}),
    })
    try:
        with _opener.open(request, timeout=TIMEOUT_SECONDS) as response:
            body = response.read(1024 * 1024)
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read(65536).decode("utf-8", errors="replace")
        except (OSError, http.client.HTTPException):
            detail = ""
        raise GitHubError(_explain(exc.code, detail)) from exc
    except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
        raise GitHubError(f"Could not reach GitHub: {getattr(exc, 'reason', exc)}") from exc
    if not body:
        return {}
    try:
        result = json.loads(body)
    except ValueError as exc:
        raise GitHubError("GitHub sent a reply that could not be read.") from exc
    if not isinstance(result, dict):
        raise GitHubError("GitHub sent an unexpected reply.")
    return result


def check_repository(repo: str, token: str) -> None:
    info = _request("GET", f"{API_URL}/repos/{repo}", token)
    if info.get("private") is not True or info.get("visibility") == "public":
        raise GitHubError(
            "That repository is public. Backups hold meeting links and passcodes, "
            "so only a private repository is allowed."
        )


def upload(repo: str, token: str, path: pathlib.Path) -> None:
    check_repository(repo, token)
    releases = f"{API_URL}/repos/{repo}/releases"
    # a draft until the file has arrived, so a failed upload leaves no tag behind
    release = _request("POST", releases, token, json.dumps({
        "tag_name": path.stem,
        "name": f"Dashboard {path.stem}",
        "body": "Automatic site backup. Keep this repository private.",
        "draft": True,
    }).encode(), {"Content-Type": "application/json"})
    release_id, upload_url = release.get("id"), str(release.get("upload_url", "")).split("{")[0]
    if type(release_id) is not int:
        raise GitHubError("GitHub did not create the release.")
    try:
        if not upload_url.startswith(UPLOAD_URL_PREFIX):
            raise GitHubError("GitHub returned an unexpected upload address, so nothing was sent.")
        size = path.stat().st_size
        with open(path, "rb") as handle:
            asset = _request(
                "POST", f"{upload_url}?{urllib.parse.urlencode({'name': path.name})}", token, handle,
                {"Content-Type": "application/zip", "Content-Length": str(size)},
            )
        if asset.get("state") != "uploaded" or asset.get("size") != size:
            raise GitHubError("GitHub did not receive the whole file.")
        _request("PATCH", f"{releases}/{release_id}", token, json.dumps({"draft": False}).encode(),
                 {"Content-Type": "application/json"})
    except Exception:
        with contextlib.suppress(GitHubError):
            _request("DELETE", f"{releases}/{release_id}", token)
        raise


# ---------------------------------------------------------------- running backups

def run_backup(paths: maintenance.Paths, build) -> dict:
    """build(folder, include_images) writes a backup ZIP into folder and
    returns what maintenance.create_backup returns. The caller holds
    maintenance.exclusive()."""
    settings, token = load(paths), read_token(paths)
    if not settings["repo"] or not token:
        raise GitHubError("Save a repository and an access token first.")
    settings["last_attempt"] = time.time()
    _save(paths, settings)
    try:
        paths.data_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=UPLOAD_PREFIX, dir=paths.data_dir) as tmp:
            folder = pathlib.Path(tmp)
            made = build(folder, settings["include_images"])
            upload(settings["repo"], token, folder / made["name"])
    except Exception as exc:
        # only our own messages are known to be free of secrets
        message = str(exc) if isinstance(exc, MaintenanceError) else f"Backup failed ({type(exc).__name__})."
        settings["last_error"] = {"at": time.time(), "message": message[:300]}
        _save(paths, settings)
        logger.warning("GitHub backup failed: %s", message)
        raise GitHubError(message) from exc
    result = {"at": time.time(), "name": made["name"], "size": made["size"], "files": made["files"]}
    settings["last_ok"], settings["last_error"] = result, None
    _save(paths, settings)
    return result


def is_due(settings: dict, now: float) -> bool:
    hours, last = settings["interval_hours"], settings["last_attempt"]
    if not hours:
        return False
    if not last or last > now + 300:  # never tried, or the clock went backwards
        return True
    wait = hours * 3600
    if settings["last_error"]:
        wait = min(wait, RETRY_SECONDS)
    return now - last >= wait


def tick(paths: maintenance.Paths, build) -> dict | None:
    """Runs a backup if one is due. Returns the result, or None if nothing ran.
    Raises GitHubError if a backup ran and failed."""
    settings = load(paths)
    if not is_due(settings, time.time()) or not settings["repo"] or not read_token(paths):
        return None
    try:
        with maintenance.exclusive():
            return run_backup(paths, build)
    except maintenance.Busy:
        return None  # something else is running; try again next minute


def remove_leftovers(paths: maintenance.Paths) -> None:
    """Upload folders left by a restart in the middle of a backup."""
    for folder in paths.data_dir.glob(f"{UPLOAD_PREFIX}*"):
        shutil.rmtree(folder, ignore_errors=True)


def start(paths: maintenance.Paths, build, report) -> threading.Event:
    """Background timer. report(ok, detail) is called after each automatic
    backup. Set the returned event to stop."""
    stop = threading.Event()

    def loop() -> None:
        remove_leftovers(paths)
        while not stop.wait(CHECK_EVERY_SECONDS):
            try:
                result = tick(paths, build)
                if result:
                    report(True, result["name"])
            except GitHubError as exc:
                with contextlib.suppress(Exception):
                    report(False, str(exc))
            except Exception:
                logger.exception("Automatic backup check failed")

    threading.Thread(target=loop, name="github-backup", daemon=True).start()
    return stop
