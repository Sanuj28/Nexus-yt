"""Read-only health checklist for Settings -> System.

Every check is a cheap read (no writes, no restarts). Each returns
{"id", "label", "status": ok|warn|fail, "detail"}.
"""
from __future__ import annotations

import os
import shutil

import psutil

from . import config, control, env_store, secret_store
from . import sources as sources_mod


def _check(cid: str, label: str, status: str, detail: str) -> dict:
    return {"id": cid, "label": label, "status": status, "detail": detail}


def run_checks(https: bool) -> list[dict]:
    out: list[dict] = []

    # --- dashboard itself
    out.append(_check("https", "Dashboard served over HTTPS", "ok" if https else "warn",
                      "Connection is encrypted." if https else "This page was loaded without HTTPS - put it behind Caddy/TLS."))
    db_dir = config.DB_PATH.parent
    writable = os.access(db_dir, os.W_OK) if db_dir.exists() else False
    out.append(_check("db", "Dashboard database writable", "ok" if writable else "fail",
                      str(db_dir) if writable else f"Cannot write to {db_dir}"))
    try:
        if not secret_store.is_initialized():
            out.append(_check("vault", "Encrypted secret vault", "warn", "Not set up yet."))
        elif secret_store.is_unlocked():
            out.append(_check("vault", "Encrypted secret vault", "ok", "Unlocked."))
        else:
            out.append(_check("vault", "Encrypted secret vault", "fail", "Locked - stream key and Zoom link are unavailable."))
    except Exception as exc:  # never let one check break the list
        out.append(_check("vault", "Encrypted secret vault", "warn", f"Could not check: {exc}"))

    # --- tools the encoder needs
    for tool in ("ffmpeg", "ffprobe"):
        path = shutil.which(tool)
        out.append(_check(tool, f"{tool} installed", "ok" if path else "fail", path or "Not found in PATH."))

    # --- resources
    disk = psutil.disk_usage("/").percent
    out.append(_check("disk", "Disk space", "ok" if disk < 85 else ("warn" if disk < 95 else "fail"), f"{disk:.0f}% used"))
    mem = psutil.virtual_memory().percent
    out.append(_check("mem", "Memory", "ok" if mem < 85 else ("warn" if mem < 95 else "fail"), f"{mem:.0f}% used"))
    cores = psutil.cpu_count() or 1
    load1 = psutil.getloadavg()[0]
    out.append(_check("load", "CPU load", "ok" if load1 < cores * 0.8 else ("warn" if load1 < cores * 1.2 else "fail"),
                      f"1-min load {load1:.2f} on {cores} core{'s' if cores != 1 else ''}"))

    # --- stream configuration
    try:
        cfg = env_store.masked_view()
        key = cfg.get("YT_STREAM_KEY") or {}
        out.append(_check("streamkey", "YouTube stream key set", "ok" if key.get("configured") else "warn",
                          key.get("hint", "not set")))
        tg = bool(env_store.read_parsed().get("TELEGRAM_BOT_TOKEN"))
        out.append(_check("telegram", "Telegram bot configured", "ok" if tg else "warn",
                          "Token saved." if tg else "Optional - not set up."))
    except Exception as exc:
        out.append(_check("streamkey", "Stream configuration", "warn", f"Could not read settings: {exc}"))
    active = sources_mod.get_active_source()
    out.append(_check("source", "Active source selected", "ok" if active else "warn",
                      f"{active['name']} ({active['type']})" if active else "No source is active."))

    # --- pipeline units (live state, not the "enabled" flag)
    failed, down = [], []
    for unit in config.VISIBLE_UNITS:
        try:
            show = control.unit_show(unit)
        except Exception:
            failed.append(unit)
            continue
        if show.get("active_state") == "failed":
            failed.append(unit)
        elif show.get("active_state") != "active" and unit != "ffmpeg-stream":
            down.append(unit)
    if failed:
        out.append(_check("units", "Pipeline services", "fail", "Failed: " + ", ".join(failed)))
    elif down:
        out.append(_check("units", "Pipeline services", "warn", "Not running: " + ", ".join(down)))
    else:
        out.append(_check("units", "Pipeline services", "ok", "All running (the encoder only runs while live)."))
    return out
