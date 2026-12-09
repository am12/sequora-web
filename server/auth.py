"""Email sign-in with one-time codes, and cookie sessions.

A visitor enters an email address, receives a six-digit code, and exchanges it
for a session cookie. Codes and session tokens are stored only as SHA-256
hashes. Each verified address is one account with its own spending limit.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import secrets
import smtplib
from email.message import EmailMessage

import httpx

from .config import Config
from .db import Store, utc_day_start

log = logging.getLogger("sequora.auth")

COOKIE = "sequora_session"
MAX_ATTEMPTS = 5
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[A-Za-z0-9.-]{1,253}\.[A-Za-z]{2,}$")


class AuthError(Exception):
    def __init__(self, message: str, status: int = 400, code: str | None = None):
        super().__init__(message)
        self.status = status
        self.code = code


def normalize_email(raw: str) -> str:
    email = (raw or "").strip().lower()
    if not EMAIL_RE.match(email):
        raise AuthError("Enter a valid email address.")
    return email


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _code_hash(email: str, code: str) -> str:
    return _hash(f"{email}:{code}")


class Auth:
    def __init__(self, cfg: Config, store: Store):
        self.cfg = cfg
        self.store = store

    async def start(self, raw_email: str, ip: str, turnstile_token: str = "") -> str | None:
        """Send a code. Returns the code itself only when dev_echo_code is on."""
        email = normalize_email(raw_email)
        if self.cfg.turnstile_site_key and not await verify_turnstile(self.cfg, turnstile_token, ip):
            raise AuthError("Please complete the verification check and try again.", 400)
        domain = email.rsplit("@", 1)[1]
        if self.cfg.allowed_email_domains and not any(
            domain == d or domain.endswith("." + d) for d in self.cfg.allowed_email_domains
        ):
            raise AuthError("This demo is open to invited institutions only.", 403)
        if not await self.store.call(self.store.hit, f"code:{email}", 3600, 6):
            raise AuthError("Too many codes requested for this address. Try again later.", 429)
        if not await self.store.call(self.store.hit, f"code-ip:{ip}", 3600, 30):
            raise AuthError("Too many sign-in attempts from this network. Try again later.", 429)

        code = f"{secrets.randbelow(1_000_000):06d}"
        await self.store.call(self.store.add_code, email, _code_hash(email, code), self.cfg.code_minutes * 60)
        try:
            await send_code(self.cfg, email, code)
        except Exception:
            # A code rejected by the mail service must not remain usable.
            await self.store.call(self.store.discard_code, email, _code_hash(email, code))
            raise
        return code if self.cfg.dev_echo_code else None

    async def verify(self, raw_email: str, code: str) -> str:
        """Check a code and open a session. Returns the session token for the cookie."""
        email = normalize_email(raw_email)
        code = re.sub(r"\D", "", code or "")
        outcome = await self.store.call(self.store.consume_code, email, _code_hash(email, code), MAX_ATTEMPTS)
        if outcome == "wrong":
            raise AuthError("That code is not correct.")
        if outcome == "expired":
            raise AuthError("That code has expired. Request a new one.")

        user = await self.store.call(self.store.user_by_email, email)
        if user is None:
            if await self.store.call(self.store.users_created_since, utc_day_start()) >= self.cfg.max_new_users_per_day:
                raise AuthError("The demo has reached today's limit for new accounts. Please try tomorrow.", 503)
            user = await self.store.call(self.store.create_user, email)
        if user["disabled"]:
            raise AuthError("This account has been disabled.", 403)

        token = secrets.token_urlsafe(32)
        await self.store.call(self.store.add_session, _hash(token), user["id"], self.cfg.session_days * 86400)
        return token

    async def user_for(self, token: str | None):
        if not token:
            return None
        return await self.store.call(self.store.session_user, _hash(token))

    async def logout(self, token: str | None) -> None:
        if token:
            await self.store.call(self.store.delete_session, _hash(token))

    def is_admin(self, user) -> bool:
        return user is not None and user["email"] in self.cfg.admin_emails


TURNSTILE_VERIFY = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
TURNSTILE_MAX_TOKEN = 2048


async def siteverify(payload: dict) -> dict:
    """POST to Cloudflare's siteverify endpoint. Returns {} if it cannot be reached."""
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.post(TURNSTILE_VERIFY, data=payload)
        body = r.json()
        return body if isinstance(body, dict) else {}
    except (httpx.HTTPError, ValueError) as exc:
        log.error("turnstile siteverify unreachable: %s", exc)
        return {}


async def verify_turnstile(cfg: Config, token: str, ip: str) -> bool:
    """Cloudflare Turnstile: confirm the sign-in form was completed by a person.

    Called from the server only: the secret never reaches the browser. A token
    is single-use and is checked against the widget it was issued for, so one
    minted by the same sitekey on another page or for another form is refused.
    """
    if not token or len(token) > TURNSTILE_MAX_TOKEN:
        return False
    payload = {"secret": cfg.turnstile_secret, "response": token}
    # Cloudflare rejects the token when remoteip is given but is not the
    # address the challenge was solved from, so send it only when it is the
    # visitor's own: behind a proxy that needs [server] trust_proxy = true.
    if ip and ip != "unknown":
        payload["remoteip"] = ip
    outcome = await siteverify(payload)
    if not outcome.get("success"):
        log.warning("turnstile rejected a token: %s", outcome.get("error-codes") or "no response")
        return False
    action = outcome.get("action") or ""
    if action != cfg.turnstile_action:
        log.warning("turnstile action mismatch: got %r, expected %r", action, cfg.turnstile_action)
        return False
    hostname = (outcome.get("hostname") or "").lower()
    if hostname not in cfg.turnstile_hostnames:
        log.warning("turnstile hostname %r is not in %s", hostname, list(cfg.turnstile_hostnames))
        return False
    return True


# ── delivery ─────────────────────────────────────────────────────────────

SUBJECT = "Your Sequora sign-in code"


def _body(cfg: Config, code: str) -> tuple[str, str]:
    text = (
        f"Your Sequora sign-in code is {code}\n\n"
        f"It expires in {cfg.code_minutes} minutes. If you did not request it, you can ignore this email.\n\n"
        f"Sequora · {cfg.public_url}\n"
    )
    html = f"""<div style="font-family:Inter,Helvetica,Arial,sans-serif;color:#253238;max-width:440px">
<p style="font-weight:700;color:#275E60;letter-spacing:.08em;font-size:13px">SEQUORA</p>
<p style="font-size:15px">Your sign-in code is</p>
<p style="font-size:30px;font-weight:600;letter-spacing:.18em;margin:8px 0 16px">{code}</p>
<p style="font-size:13px;color:#5b6b70">It expires in {cfg.code_minutes} minutes. If you did not request it, you can ignore this email.</p>
</div>"""
    return text, html


async def send_code(cfg: Config, email: str, code: str) -> None:
    provider = cfg.email_provider
    text, html = _body(cfg, code)
    if provider == "console":
        log.warning("sign-in code for %s: %s (email provider is 'console')", email, code)
        return
    if provider == "resend":
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.post(
                "https://api.resend.com/emails",
                headers={"Authorization": f"Bearer {cfg.email_settings['api_key']}"},
                json={"from": cfg.email_from, "to": [email], "subject": SUBJECT, "text": text, "html": html},
            )
        if r.status_code >= 300:
            log.error("resend failed: %s %s", r.status_code, r.text[:300])
            raise AuthError("We could not send the code. Please try again shortly.", 502)
        return
    if provider == "smtp":
        await asyncio.to_thread(_send_smtp, cfg, email, text, html)
        return
    raise AuthError(f"Unknown email provider '{provider}'.", 500)


def _send_smtp(cfg: Config, email: str, text: str, html: str) -> None:
    s = cfg.email_settings
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = SUBJECT, cfg.email_from, email
    msg.set_content(text)
    msg.add_alternative(html, subtype="html")
    host, port = s.get("smtp_host", "localhost"), int(s.get("smtp_port", 587))
    tls = s.get("smtp_tls", "starttls")  # "implicit" (port 465, e.g. Cloudflare), "starttls" (587) or "none"
    try:
        smtp_class = smtplib.SMTP_SSL if tls == "implicit" else smtplib.SMTP
        with smtp_class(host, port, timeout=20) as smtp:
            if tls == "starttls":
                smtp.starttls()
            if s.get("smtp_user"):
                smtp.login(s["smtp_user"], s.get("password", ""))
            smtp.send_message(msg)
    except smtplib.SMTPRecipientsRefused as exc:
        log.error("smtp recipient refused: %s", exc)
        reasons = [message.decode('utf-8', errors='replace') if isinstance(message, bytes) else str(message)
                   for _, message in exc.recipients.values()]
        if any('not a verified address' in reason.lower() or
               'only to verified addresses' in reason.lower() for reason in reasons):
            raise AuthError(
                "Sign-in email is restricted by the site's email-service plan. "
                "Please contact the site administrator.",
                403, "email_recipient_unverified",
            ) from exc
        raise AuthError(
            "The email provider could not deliver a code to this address. Check your email address "
            "or contact the site administrator.", 400, "email_recipient_rejected",
        ) from exc
    except (smtplib.SMTPAuthenticationError, smtplib.SMTPSenderRefused) as exc:
        log.error("smtp configuration failed: %s", exc)
        raise AuthError(
            "Sign-in email is unavailable because the email service is not configured correctly. "
            "Please contact the site administrator.", 503, "email_configuration",
        ) from exc
    except (OSError, smtplib.SMTPException) as exc:
        log.error("smtp failed: %s", exc)
        raise AuthError("Email delivery is temporarily unavailable. Please try again shortly.",
                        503, "email_unavailable") from exc
