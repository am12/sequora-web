"""HTTP layer: pages, JSON API and the run event stream."""

from __future__ import annotations

import contextlib
import json
import logging
import math
from dataclasses import replace
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import billing
from .auth import COOKIE, Auth, AuthError
from .config import ROOT, Config, load
from .db import Store, utc_day_start
from .examples import EXAMPLES
from .sequences import SequenceError, parse

log = logging.getLogger("sequora.web")
WEB = ROOT / "web"

TURNSTILE_ORIGIN = "https://challenges.cloudflare.com"


def content_security_policy(cfg: Config) -> str:
    turnstile = f" {TURNSTILE_ORIGIN}" if cfg.turnstile_site_key else ""
    frames = TURNSTILE_ORIGIN if cfg.turnstile_site_key else "'none'"
    return (
        f"default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'{turnstile}; "
        f"frame-src {frames}; font-src 'self'; connect-src 'self'; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    )


def prepare_environment(cfg: Config) -> None:
    """Make the vendored Sequora package importable and point its tools at this site."""
    root = str(cfg.sequora_root)
    if root not in sys.path:
        sys.path.insert(0, root)
    sandbox_bin = str(ROOT / "server" / "sandbox" / "bin")
    os.environ["PATH"] = sandbox_bin + os.pathsep + os.environ.get("PATH", "")
    # Agent processes inherit this environment. They must never hold the real
    # credential: model calls go through the relay with a one-run token, so the
    # variable carries only a placeholder (the SDK insists it is set).
    for name in ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "ANTHROPIC_CUSTOM_HEADERS"):
        os.environ.pop(name, None)
    os.environ["ANTHROPIC_API_KEY"] = "sequora-relay-only"
    os.environ["GENEX_SITE_CONFIG"] = str(cfg.site_config)
    os.environ["GENEX_LOG_DIR"] = str(cfg.data_dir / "tool-logs")
    os.environ["GENEX_JOBS_DIR"] = str(cfg.data_dir / "tool-jobs")
    os.environ.setdefault("MMSEQS_THREADS", str(cfg.tool_threads))
    os.environ.setdefault("HMMER_NCPU", str(cfg.tool_threads))
    for d in ("tool-logs", "tool-jobs"):
        (cfg.data_dir / d).mkdir(parents=True, exist_ok=True)


def create_app(cfg: Config | None = None) -> Starlette:
    cfg = cfg or load()
    prepare_environment(cfg)
    from .relay import Relay
    from .runner import RunManager, RunRejected  # imports genex_sdk, so after prepare_environment

    store = Store(cfg.data_dir / "sequora.db")
    recovered = store.recover_interrupted()
    if recovered:
        log.warning("settled %d run(s) interrupted by the last shutdown", recovered)
    auth = Auth(cfg, store)
    relay = Relay(cfg)
    runs = RunManager(cfg, store, relay)

    # ── helpers ──────────────────────────────────────────────────────────

    def error(message: str, status: int = 400, code: str | None = None) -> JSONResponse:
        return JSONResponse({"error": message, **({"code": code} if code else {})}, status_code=status)

    def client_ip(request: Request) -> str:
        if cfg.trust_proxy:
            if request.headers.get("cf-connecting-ip"):
                return request.headers["cf-connecting-ip"].strip()
            forwarded = request.headers.get("x-forwarded-for", "")
            if forwarded:
                return forwarded.split(",")[0].strip()
        return request.client.host if request.client else "unknown"

    async def body(request: Request) -> dict:
        try:
            data = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    async def current_user(request: Request):
        return await auth.user_for(request.cookies.get(COOKIE))

    def me_payload(user) -> dict:
        return {"email": user["email"], "is_admin": auth.is_admin(user), "balance": billing.balance(cfg, user)}

    def run_summary(r) -> dict:
        return {
            "id": r["id"], "created_at": r["created_at"], "finished_at": r["finished_at"], "status": r["status"],
            "seq_type": r["seq_type"], "seq_length": r["seq_length"], "title": r["title"],
            "cost_usd": r["cost_usd"] if r["cost_usd"] is not None else r["est_cost_usd"], "n_tools": r["n_tools"],
        }

    # ── pages ────────────────────────────────────────────────────────────

    def page(name: str):
        # Absolute URLs in social-preview tags need the deployment's address.
        html = (WEB / name).read_text(encoding="utf-8").replace("%PUBLIC_URL%", cfg.public_url)

        async def handler(request: Request) -> Response:
            if request.method == "GET" and name in ("index.html", "app.html"):
                try:
                    await store.call(store.record_page_view, "/" if name == "index.html" else "/app")
                except Exception:
                    log.exception("could not record page view")
            return HTMLResponse(html, headers={"Cache-Control": "no-cache"})
        return handler

    # ── public config and auth ───────────────────────────────────────────

    async def site_config(request: Request) -> JSONResponse:
        return JSONResponse({
            "max_run_usd": cfg.model.max_run_usd,
            "per_user_usd": cfg.per_user_usd,
            "min_balance_usd": cfg.min_balance_usd,
            "max_sequence_length": cfg.max_sequence_length,
            "max_question_length": cfg.max_question_length,
            "links": cfg.links,
            "examples": EXAMPLES,
            "dev_codes": cfg.dev_echo_code,
            "demo_open": True,
            "turnstile_site_key": cfg.turnstile_site_key or None,
            "turnstile_action": cfg.turnstile_action,
        })

    async def auth_start(request: Request) -> JSONResponse:
        data = await body(request)
        try:
            code = await auth.start(str(data.get("email", "")), client_ip(request), str(data.get("turnstile") or ""))
        except AuthError as exc:
            return error(str(exc), exc.status, exc.code)
        return JSONResponse({"ok": True, **({"dev_code": code} if code else {})})

    async def auth_verify(request: Request) -> JSONResponse:
        data = await body(request)
        if not await store.call(store.hit, f"verify-ip:{client_ip(request)}", 3600, 60):
            return error("Too many attempts. Try again later.", 429)
        try:
            token = await auth.verify(str(data.get("email", "")), str(data.get("code", "")))
        except AuthError as exc:
            return error(str(exc), exc.status)
        user = await auth.user_for(token)
        resp = JSONResponse({"ok": True, "me": me_payload(user)})
        resp.set_cookie(COOKIE, token, max_age=cfg.session_days * 86400, httponly=True,
                        secure=cfg.secure_cookies, samesite="lax", path="/")
        return resp

    async def auth_logout(request: Request) -> JSONResponse:
        await auth.logout(request.cookies.get(COOKIE))
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(COOKIE, path="/")
        return resp

    async def me(request: Request) -> JSONResponse:
        user = await current_user(request)
        if user is None:
            return error("Signed out.", 401)
        return JSONResponse(me_payload(user))

    # ── runs ─────────────────────────────────────────────────────────────

    async def create_run(request: Request) -> JSONResponse:
        user = await current_user(request)
        if user is None:
            return error("Sign in to run Sequora.", 401)
        data = await body(request)
        question = " ".join(str(data.get("question") or "").split())
        if len(question) > cfg.max_question_length:
            return error(f"Keep the question under {cfg.max_question_length:,} characters.")
        try:
            parsed = parse(str(data.get("sequence") or ""), cfg.max_sequence_length)
        except SequenceError as exc:
            return error(str(exc))
        title = " ".join(str(data.get("title") or "").split())[:90]
        if title:
            parsed = replace(parsed, header=title)
        try:
            run_id = await runs.submit(user, parsed, question)
        except RunRejected as exc:
            return error(str(exc), exc.status)
        user = await store.call(store.user, user["id"])
        return JSONResponse({"id": run_id, "me": me_payload(user)}, status_code=201)

    async def list_runs(request: Request) -> JSONResponse:
        user = await current_user(request)
        if user is None:
            return error("Signed out.", 401)
        rows = await store.call(store.runs_for_user, user["id"])
        return JSONResponse({"runs": [run_summary(r) for r in rows]})

    async def owned_run(request: Request):
        user = await current_user(request)
        if user is None:
            return None, error("Signed out.", 401)
        r = await store.call(store.run, request.path_params["run_id"])
        if r is None or (r["user_id"] != user["id"] and not auth.is_admin(user)):
            return None, error("Not found.", 404)
        return r, None

    async def get_run(request: Request) -> JSONResponse:
        r, err = await owned_run(request)
        if err:
            return err
        return JSONResponse({
            **run_summary(r), "sequence": r["sequence"], "question": r["question"], "error": r["error"],
            "result": json.loads(r["result_json"]) if r["result_json"] else None,
        })

    async def cancel_run(request: Request) -> JSONResponse:
        r, err = await owned_run(request)
        if err:
            return err
        return JSONResponse({"cancelled": await runs.cancel(r["id"])})

    async def run_events(request: Request) -> Response:
        r, err = await owned_run(request)
        if err:
            return err
        try:
            after = int(request.headers.get("last-event-id") or request.query_params.get("after") or 0)
        except ValueError:
            after = 0

        async def stream():
            yield "retry: 3000\n\n"
            async for event in runs.stream(r["id"], after):
                if event is None:
                    yield ": keep-alive\n\n"
                    continue
                yield f"id: {event['seq']}\ndata: {json.dumps(event, separators=(',', ':'))}\n\n"
            yield "event: close\ndata: {}\n\n"

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    # ── admin ────────────────────────────────────────────────────────────

    async def admin_overview(request: Request) -> JSONResponse:
        user = await current_user(request)
        if not auth.is_admin(user):
            return error("Not found.", 404)
        try:
            days = int(request.query_params.get("days", "30"))
            user_offset = int(request.query_params.get("user_offset", "0"))
            query_offset = int(request.query_params.get("query_offset", "0"))
            if days not in (7, 30, 90) or any(offset < 0 or offset > 1_000_000 for offset in (user_offset, query_offset)):
                raise ValueError
        except ValueError:
            return error("Choose 7, 30 or 90 days and valid page offsets.")
        overview = await store.call(store.admin_overview, days, user_offset, query_offset)
        return JSONResponse({
            **overview,
            "users": [{**dict(u), "limit_usd": u["limit_usd"] if u["limit_usd"] is not None else cfg.per_user_usd}
                      for u in overview["users"]],
            "today_usd": await store.call(store.global_spend_since, utc_day_start()),
            "daily_cap_usd": cfg.daily_global_usd,
            "total_usd": await store.call(store.global_spend_total),
            "total_cap_usd": cfg.total_global_usd,
            "queue": runs.queue_state(),
        })

    async def admin_user(request: Request) -> JSONResponse:
        user = await current_user(request)
        if not auth.is_admin(user):
            return error("Not found.", 404)
        data = await body(request)
        fields = {}
        if "limit_usd" in data:
            try:
                value = float(data["limit_usd"])
                if not math.isfinite(value) or value < 0:
                    raise ValueError
                fields["limit_usd"] = value
            except (TypeError, ValueError):
                return error("limit_usd must be a finite, nonnegative number.")
        if "disabled" in data:
            fields["disabled"] = 1 if data["disabled"] else 0
        if fields:
            await store.call(store.set_user, int(request.path_params["user_id"]), **fields)
        return JSONResponse({"ok": True})

    async def health(request: Request) -> JSONResponse:
        return JSONResponse({"ok": True, **runs.queue_state()})

    routes = [
        Route("/", page("index.html")),
        Route("/healthz", health),
        Route("/app", page("app.html")),
        Route("/admin", page("admin.html")),
        Route("/api/config", site_config),
        Route("/api/auth/start", auth_start, methods=["POST"]),
        Route("/api/auth/verify", auth_verify, methods=["POST"]),
        Route("/api/auth/logout", auth_logout, methods=["POST"]),
        Route("/api/me", me),
        Route("/api/runs", list_runs, methods=["GET"]),
        Route("/api/runs", create_run, methods=["POST"]),
        Route("/api/runs/{run_id}", get_run),
        Route("/api/runs/{run_id}/cancel", cancel_run, methods=["POST"]),
        Route("/api/runs/{run_id}/events", run_events),
        Route("/api/admin", admin_overview),
        Route("/api/admin/users/{user_id:int}", admin_user, methods=["POST"]),
        Mount("/assets", StaticFiles(directory=WEB / "assets"), name="assets"),
        Mount("/design", StaticFiles(directory=ROOT / "design", html=True), name="design"),
    ]
    @contextlib.asynccontextmanager
    async def lifespan(app):
        yield
        await relay.close()

    app = Starlette(routes=routes, middleware=[Middleware(Guard, cfg=cfg)], lifespan=lifespan)
    app.state.relay = relay
    return app


class Guard:
    """Security headers on every response; same-origin JSON only for state changes.

    Plain ASGI rather than BaseHTTPMiddleware so the event stream is not buffered.
    """

    def __init__(self, app, cfg: Config):
        self.app = app
        self.allowed_hosts = {urlsplit(cfg.public_url).netloc}
        self.csp = content_security_policy(cfg)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = {k.decode("latin-1"): v.decode("latin-1") for k, v in scope["headers"]}
        if scope["method"] in ("POST", "PUT", "PATCH", "DELETE"):
            origin = headers.get("origin")
            if origin and urlsplit(origin).netloc not in self.allowed_hosts | {headers.get("host", "")}:
                return await JSONResponse({"error": "Cross-site request refused."}, 403)(scope, receive, send)
            if "application/json" not in headers.get("content-type", ""):
                return await JSONResponse({"error": "Send JSON."}, 415)(scope, receive, send)
        path = scope["path"]
        is_api = path.startswith("/api/")
        # Long-lived for fonts, an hour for the rest; Cloudflare's edge honors both.
        asset_cache = ("public, max-age=31536000, immutable" if path.startswith("/assets/fonts/")
                       else "public, max-age=3600" if path.startswith("/assets/") else None)

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                h = MutableHeaders(scope=message)
                h.setdefault("Content-Security-Policy", self.csp)
                h.setdefault("X-Content-Type-Options", "nosniff")
                h.setdefault("Referrer-Policy", "same-origin")
                h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
                if is_api:
                    h.setdefault("Cache-Control", "no-store")
                elif asset_cache:
                    h["Cache-Control"] = asset_cache
            await send(message)

        await self.app(scope, receive, send_with_headers)
