"""Model-request relay: the only place the real credential is used.

Each analysis gets a random token that is valid only while that analysis runs.
Claude Code, the MCP tool servers and anything else in the agent's process tree
see that token and a base URL pointing here; they never see the Anthropic key
or the Cloudflare AI Gateway token. The relay checks the run token and the
run's budget, swaps in the real credential, and streams the response back.

The relay listens on localhost on its own port, separate from the public
site, so a reverse proxy or Cloudflare Tunnel that publishes the site does not
publish it.
"""

from __future__ import annotations

import json
import logging
import secrets
import time
from dataclasses import dataclass
from typing import Any

import httpx
from starlette.applications import Starlette
from starlette.background import BackgroundTask
from starlette.requests import Request
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route

from .config import Config

log = logging.getLogger("sequora.relay")

# Request headers not forwarded upstream: credentials (replaced), hop-by-hop
# headers, and anything that would describe the local hop.
DROP_REQUEST = {
    "host", "x-api-key", "authorization", "content-length", "connection", "keep-alive",
    "accept-encoding", "transfer-encoding", "te", "upgrade", "proxy-authorization",
    "cf-aig-authorization", "cf-aig-metadata",
}
DROP_RESPONSE = {"content-length", "transfer-encoding", "connection", "keep-alive", "content-encoding"}


@dataclass
class Grant:
    run_id: str
    user_key: str          # opaque per-user id for gateway budgets; never the email
    limit_usd: float       # hard stop for this run
    meter: Any = None      # billing.CostMeter, attached once the agent exists
    expires_at: float = 0.0

    def over_budget(self) -> bool:
        return self.meter is not None and self.meter.total >= self.limit_usd


def _error(status: int, kind: str, message: str) -> JSONResponse:
    # Anthropic's error shape, so Claude Code reports it instead of retrying.
    return JSONResponse({"type": "error", "error": {"type": kind, "message": message}}, status_code=status)


class Relay:
    def __init__(self, cfg: Config, transport: httpx.AsyncBaseTransport | None = None):
        self.cfg = cfg
        self.upstream = cfg.upstream_url.rstrip("/")
        self.grants: dict[str, Grant] = {}
        self.client = httpx.AsyncClient(
            transport=transport,
            timeout=httpx.Timeout(connect=15.0, read=600.0, write=60.0, pool=15.0),
        )
        self.app = Starlette(routes=[Route("/{path:path}", self.handle, methods=["GET", "POST"])])

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.cfg.relay_port}"

    def grant(self, run_id: str, user_key: str, limit_usd: float, ttl_s: float) -> str:
        token = "sq-run-" + secrets.token_urlsafe(32)
        self.grants[token] = Grant(run_id, user_key, limit_usd, expires_at=time.time() + ttl_s)
        return token

    def revoke(self, token: str) -> None:
        self.grants.pop(token, None)

    def _auth_headers(self, grant: Grant) -> dict[str, str]:
        headers = {}
        if self.cfg.api_key:
            headers["x-api-key"] = self.cfg.api_key
        if self.cfg.gateway_token:
            headers["cf-aig-authorization"] = f"Bearer {self.cfg.gateway_token}"
            # Lets AI Gateway spend limits split budgets per visitor and per run.
            headers["cf-aig-metadata"] = json.dumps({"user": grant.user_key, "run": grant.run_id})
        return headers

    async def handle(self, request: Request):
        token = request.headers.get("x-api-key") or request.headers.get("authorization", "").removeprefix("Bearer ").strip()
        grant = self.grants.get(token or "")
        if grant is None or grant.expires_at < time.time():
            return _error(401, "authentication_error", "This analysis has ended.")
        path = request.path_params["path"]
        if not path.startswith("v1/"):
            log.info("relay: refused path /%s for run %s", path, grant.run_id)
            return _error(404, "not_found_error", "Not available through the Sequora relay.")
        if grant.over_budget():
            return _error(400, "invalid_request_error", "This analysis has reached its spending limit.")

        headers = {k: v for k, v in request.headers.items() if k.lower() not in DROP_REQUEST}
        headers["accept-encoding"] = "identity"
        headers.update(self._auth_headers(grant))
        url = f"{self.upstream}/{path}"
        if request.url.query:
            url += f"?{request.url.query}"

        upstream_request = self.client.build_request(request.method, url, headers=headers, content=await request.body())
        try:
            response = await self.client.send(upstream_request, stream=True)
        except httpx.HTTPError as exc:
            log.warning("relay: upstream error for run %s: %s", grant.run_id, exc)
            return _error(529, "overloaded_error", "The model service could not be reached.")
        out_headers = {k: v for k, v in response.headers.items() if k.lower() not in DROP_RESPONSE}
        return StreamingResponse(response.aiter_bytes(), status_code=response.status_code, headers=out_headers,
                                 background=BackgroundTask(response.aclose))

    async def close(self) -> None:
        await self.client.aclose()
