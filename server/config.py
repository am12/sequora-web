"""Site configuration: one TOML file, read once at startup.

The file holds no secrets. The Anthropic key and any mail credentials are read
from files the config points at (or from environment variables), so the config
can be shared and committed without exposing them.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Model:
    """The one model every analysis runs on. Visitors never see or choose it."""
    id: str
    input: float          # USD per million input tokens
    output: float         # USD per million output tokens
    cache_read: float     # USD per million cache-read tokens
    cache_write: float    # USD per million cache-write tokens
    max_run_usd: float    # most one run may spend


@dataclass(frozen=True)
class Config:
    host: str
    port: int
    public_url: str
    data_dir: Path
    trust_proxy: bool

    # Model credentials, used only by server/relay.py.
    upstream_url: str
    api_key: str = field(repr=False)          # Anthropic key, sent as x-api-key ("" with AI Gateway BYOK)
    gateway_token: str = field(repr=False)    # Cloudflare AI Gateway token ("" when calling Anthropic directly)
    relay_port: int

    per_user_usd: float
    min_balance_usd: float
    daily_global_usd: float
    total_global_usd: float     # lifetime cap on all spend; never shown to visitors
    max_concurrent_runs: int
    max_queued_runs: int
    run_timeout_s: int
    max_turns: int
    model: Model

    session_days: int
    code_minutes: int
    allowed_email_domains: tuple[str, ...]
    max_new_users_per_day: int
    admin_emails: tuple[str, ...]

    email_provider: str
    email_from: str
    email_settings: dict = field(repr=False)
    dev_echo_code: bool
    turnstile_site_key: str
    turnstile_secret: str = field(repr=False)
    turnstile_action: str
    turnstile_hostnames: tuple[str, ...]   # hostnames siteverify may report; never empty when Turnstile is on

    links: dict

    sequora_root: Path
    site_config: Path
    claude_cli: str
    reasoning_effort: str
    tool_threads: int
    blocked_tools: tuple[str, ...]
    max_sequence_length: int
    max_question_length: int

    @property
    def secure_cookies(self) -> bool:
        return self.public_url.startswith("https://")


def _path(value: str, base: Path = ROOT) -> Path:
    p = Path(os.path.expandvars(os.path.expanduser(value)))
    return p if p.is_absolute() else (base / p).resolve()


LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "[::1]", "::1"})


def turnstile_allowlist(section: dict, public_url: str) -> tuple[str, ...]:
    """Hostnames a Turnstile token may have been solved on.

    Cloudflare returns the solving hostname from siteverify; accepting any
    hostname would let a token minted on an attacker's page, under the same
    sitekey, be replayed here. Default to the site's own hostname, which is
    what a visitor's browser reports, and refuse a production deployment that
    also admits localhost.
    """
    listed = [str(h).strip().lower() for h in section.get("hostnames", [])]
    hostnames = tuple(h for h in listed if h)
    if not hostnames:
        host = urlsplit(public_url).hostname or ""
        if not host:
            raise SystemExit("config: [turnstile] needs hostnames, or a [server] public_url with a hostname")
        hostnames = (host.lower(),)
    if not public_url.startswith("http://") and LOCAL_HOSTS & set(hostnames):
        raise SystemExit(
            "config: [turnstile] hostnames admits localhost on an https deployment; "
            "list only the public hostname so a locally solved token cannot be replayed"
        )
    return hostnames


def read_secret(file_key: str, env_key: str, section: dict, required: bool) -> str:
    """A secret from ``section[file_key]`` (a file path) or ``section[env_key]`` (an env var name)."""
    path = section.get(file_key)
    if path:
        p = _path(path)
        if not p.is_file():
            raise SystemExit(f"config: {file_key} points at {p}, which does not exist")
        return p.read_text(encoding="utf-8").strip()
    env_name = section.get(env_key)
    if env_name and os.environ.get(env_name):
        # Remove it so child processes (the agent, its tools) never inherit it.
        return os.environ.pop(env_name).strip()
    if required:
        raise SystemExit(f"config: set {file_key} (a file) or {env_key} (an environment variable)")
    return ""


def load(path: str | os.PathLike | None = None) -> Config:
    path = Path(path or os.environ.get("SEQUORA_WEB_CONFIG", ROOT / "config.toml"))
    if not path.is_file():
        raise SystemExit(f"No config at {path}. Copy config.example.toml to config.toml and edit it.")
    with open(path, "rb") as fh:
        raw = tomllib.load(fh)

    server = raw.get("server", {})
    budget = raw.get("budget", {})
    auth = raw.get("auth", {})
    email = raw.get("email", {})
    seq = raw.get("sequora", {})
    anthropic = raw.get("anthropic", {})
    turnstile = raw.get("turnstile", {})

    api_key = read_secret("api_key_file", "api_key_env", anthropic, required=False)
    gateway_token = read_secret("gateway_token_file", "gateway_token_env", anthropic, required=False)
    if not api_key and not gateway_token:
        raise SystemExit("config: [anthropic] needs api_key_file (direct) or gateway_token_file (Cloudflare AI Gateway)")

    m = raw.get("model")
    if not m:
        raise SystemExit("config: add a [model] table (id, prices, max_run_usd)")
    model = Model(
        id=m["id"], input=float(m["input"]), output=float(m["output"]),
        cache_read=float(m["cache_read"]), cache_write=float(m["cache_write"]),
        max_run_usd=float(m["max_run_usd"]),
    )

    site_key = turnstile.get("site_key", "").strip()
    public_url = server.get("public_url", "http://localhost:8710").rstrip("/")
    turnstile_hostnames = turnstile_allowlist(turnstile, public_url) if site_key else ()
    turnstile_secret = read_secret("secret_key_file", "secret_key_env", turnstile, required=True) if site_key else ""
    if site_key and not turnstile_secret:
        raise SystemExit("config: the Turnstile secret is empty; use the secret belonging to the configured site_key")

    email_settings = dict(email)
    provider = email.get("provider", "console")
    if provider == "smtp":
        email_settings["password"] = read_secret("smtp_password_file", "smtp_password_env", email, required=False)
        # Cloudflare Email Sending's SMTP endpoint uses implicit TLS on 465.
    elif provider == "resend":
        email_settings["api_key"] = read_secret("resend_api_key_file", "resend_api_key_env", email, required=True)

    return Config(
        host=server.get("host", "127.0.0.1"),
        port=int(server.get("port", 8710)),
        public_url=public_url,
        data_dir=_path(server.get("data_dir", "var")),
        trust_proxy=bool(server.get("trust_proxy", False)),
        upstream_url=anthropic.get("upstream_url", "https://api.anthropic.com").rstrip("/"),
        api_key=api_key,
        gateway_token=gateway_token,
        relay_port=int(anthropic.get("relay_port", 8711)),
        per_user_usd=float(budget.get("per_user_usd", 15.0)),
        min_balance_usd=float(budget.get("min_balance_to_start_usd", 0.5)),
        daily_global_usd=float(budget.get("daily_global_usd", 0)),
        total_global_usd=float(budget.get("total_global_usd", 0)),
        max_concurrent_runs=int(budget.get("max_concurrent_runs", 3)),
        max_queued_runs=int(budget.get("max_queued_runs", 20)),
        run_timeout_s=int(float(budget.get("run_timeout_minutes", 15)) * 60),
        max_turns=int(budget.get("max_turns", 30)),
        model=model,
        session_days=int(auth.get("session_days", 30)),
        code_minutes=int(auth.get("code_minutes", 10)),
        allowed_email_domains=tuple(d.lower().lstrip("@") for d in auth.get("allowed_email_domains", [])),
        max_new_users_per_day=int(auth.get("max_new_users_per_day", 200)),
        admin_emails=tuple(e.lower() for e in auth.get("admin_emails", [])),
        email_provider=provider,
        email_from=email.get("from", "Sequora <no-reply@localhost>"),
        email_settings=email_settings,
        dev_echo_code=bool(email.get("dev_echo_code", False)),
        turnstile_site_key=site_key,
        turnstile_secret=turnstile_secret,
        turnstile_action=turnstile.get("action", "signin"),
        turnstile_hostnames=turnstile_hostnames,
        links={k: v for k, v in raw.get("links", {}).items() if v},
        sequora_root=_path(seq.get("root", "sequora")),
        site_config=_path(seq.get("site_config", "sequora/site.toml")),
        claude_cli=seq.get("claude_cli", ""),
        reasoning_effort=seq.get("reasoning_effort", "medium"),
        tool_threads=int(seq.get("tool_threads", 4)),
        blocked_tools=tuple(seq.get("blocked_tools", [])),
        max_sequence_length=int(seq.get("max_sequence_length", 20000)),
        max_question_length=int(seq.get("max_question_length", 2000)),
    )
