"""First-time signup: create the first admin account in the browser.

While the dashboard has no account, whoever can open it can create one. Once
an account exists, signup is closed for good.

Standard library only, so it can be tested without a server.
"""
from __future__ import annotations

import re
import sqlite3
import time
from urllib.parse import urlsplit

USERNAME_RE = re.compile(r"[A-Za-z0-9._-]{3,32}")
MIN_PASSWORD_LEN = 12  # same rule as app.cli
MAX_PASSWORD_LEN = 256


def from_another_site(headers) -> bool:
    """True if a browser says the form was sent by some other website, which
    could otherwise create the account through the owner's own browser."""
    fetch_site = headers.get("sec-fetch-site")
    if fetch_site:
        return fetch_site not in ("same-origin", "none")
    # Older browsers, or plain http on a remote address. "null" is what a
    # same-site form sends here, because of our no-referrer policy.
    origin = headers.get("origin")
    if not origin or origin == "null":
        return False
    return urlsplit(origin).netloc != headers.get("host")


def problem_with(username: str, password: str, confirm: str) -> str | None:
    """Returns what is wrong with the chosen details, or None."""
    if not USERNAME_RE.fullmatch(username):
        return "Username must be 3 to 32 letters, numbers, dots, dashes or underscores."
    if len(password) < MIN_PASSWORD_LEN:
        return f"Password must be at least {MIN_PASSWORD_LEN} characters."
    if len(password) > MAX_PASSWORD_LEN:
        return f"Password must be {MAX_PASSWORD_LEN} characters or fewer."
    if password.lower() == username.lower():
        return "Password must be different from the username."
    if password != confirm:
        return "The two passwords do not match."
    return None


def has_users(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM users LIMIT 1").fetchone() is not None


def create_first_user(conn: sqlite3.Connection, username: str, password_hash: str) -> int | None:
    """Adds the account only if there is none yet, in one statement, so two
    signups at the same moment cannot both succeed. Returns the new user id,
    or None if an account already exists."""
    cursor = conn.execute(
        "INSERT INTO users (username, password_hash, created_at) "
        "SELECT ?,?,? WHERE NOT EXISTS (SELECT 1 FROM users)",
        (username, password_hash, time.time()),
    )
    return cursor.lastrowid if cursor.rowcount == 1 else None
