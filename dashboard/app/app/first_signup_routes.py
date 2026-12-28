"""The /signup page (logic in first_signup.py). It only works while the
dashboard has no account at all."""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from . import db, deps, first_signup, security


def needs_signup() -> bool:
    with db.get_conn() as conn:
        return not first_signup.has_users(conn)


def build_router(templates, set_session_cookie) -> APIRouter:
    router = APIRouter()

    def page(request: Request, error: str | None = None, username: str = "", status_code: int = 200):
        return templates.TemplateResponse(
            "signup.html",
            {"request": request, "error": error, "new_username": username},
            status_code=status_code,
        )

    @router.get("/signup", response_class=HTMLResponse)
    async def signup_page(request: Request):
        if not needs_signup():
            return RedirectResponse("/login", status_code=303)
        return page(request)

    @router.post("/signup")
    async def signup_submit(request: Request):
        if not needs_signup():
            return RedirectResponse("/login", status_code=303)
        if first_signup.from_another_site(request.headers):
            return page(request, "Open this page directly and try again.", status_code=403)
        form = await request.form()
        username = str(form.get("username", "")).strip()
        password = str(form.get("password", ""))
        confirm = str(form.get("confirm", ""))
        problem = first_signup.problem_with(username, password, confirm)
        if problem:
            return page(request, problem, username, 400)

        password_hash = await run_in_threadpool(security.hash_password, password)
        with db.get_conn() as conn:
            user_id = first_signup.create_first_user(conn, username, password_hash)
        if user_id is None:
            return RedirectResponse("/login", status_code=303)

        ip = deps.client_ip(request)
        session_id, _csrf = security.create_session(user_id, ip)
        db.audit(username, "signup_first_admin", ip=ip)
        response = RedirectResponse("/", status_code=303)
        set_session_cookie(response, request, session_id)
        return response

    return router
