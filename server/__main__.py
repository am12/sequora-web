"""``python -m server`` starts the web demo with the settings in config.toml.

Two listeners share one process: the public site on ``[server] host:port`` and
the model relay on ``127.0.0.1:[anthropic] relay_port``. Only the first is
meant to be published (reverse proxy, Cloudflare Tunnel); the relay is reached
by the agent's own processes on this machine.
"""

import asyncio
import contextlib
import logging

import uvicorn

from .app import create_app
from .config import load


async def serve() -> None:
    cfg = load()
    app = create_app(cfg)
    public = uvicorn.Server(uvicorn.Config(
        app, host=cfg.host, port=cfg.port, proxy_headers=cfg.trust_proxy,
        forwarded_allow_ips="*" if cfg.trust_proxy else None, log_level="info"))
    relay = uvicorn.Server(uvicorn.Config(
        app.state.relay.app, host="127.0.0.1", port=cfg.relay_port, log_level="warning",
        access_log=False))
    # The public server owns signal handling; the relay stops when it does.
    relay.capture_signals = contextlib.nullcontext
    relay_task = asyncio.create_task(relay.serve())
    try:
        await public.serve()
    finally:
        relay.should_exit = True
        await relay_task


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    asyncio.run(serve())


if __name__ == "__main__":
    main()
