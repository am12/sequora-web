# Sequora website

The frontend and Python web server for [sequora.bio](https://sequora.bio):
sequence-analysis workspace, email sign-in, spending controls, and an
administrator dashboard for users, submitted queries, and page views.

Companion website for *Sequora: Decoding Biological Sequences Through Agentic Reasoning*.

The research agent (`genex_sdk` and `genex_mcp`), bioinformatics databases,
production settings, and cluster deployment files are separate dependencies.
They are not distributed in this website repository.

The website defaults to xhigh reasoning effort with adaptive thinking. Its agent adapter omits the
research prompt's "smallest set of tool calls" line for website runs only;
the research prompt and base agent remain unchanged. Other evidence rules
and the configured spending limits still apply.

## Layout

- `web/`: landing page, workspace, admin dashboard, styles and JavaScript.
- `server/`: Starlette API, email authentication, SQLite storage, run queue,
  spend limits, credential relay, and the adapter to the research agent.
- `design/`: visual identity, tokens and specimen page.
- `tests/`: backend tests with a stubbed agent and DOM interaction tests.
- `scripts/`: database-link helper and static landing-page builder.

## Run the website

Use Python 3.11 or newer in the environment that runs your separately
installed Sequora research agent. That environment must include Starlette,
Uvicorn, HTTPX, and the agent's own dependencies.

1. Place or link the research-agent checkout at `sequora/`. It must provide
   `genex_sdk`, `genex_mcp`, its tool environment and tool configuration.
2. Copy `config.example.toml` to `config.toml` and configure paths, the public
   URL, email delivery, model credentials, spending limits and admin emails.
3. Link the reference databases using `scripts/link_data.sh /path/to/genex`.
4. Start the server with the agent environment's Python:

   ```bash
   SEQUORA_PYTHON=/path/to/agent-environment/bin/python ./run.sh
   ```

Alternatively, set `[sequora] root` and `site_config` to an external agent
installation and run `python -m server` from that same environment. The
public server and private credential relay listen on the configured ports.
Keep the relay private. Configuration is read at startup.

`config.toml`, runtime databases and logs, credentials, dependency
installations and caches are ignored. Configure public email delivery with
`dev_echo_code = false` before exposing the server to visitors.

## Sign-in

Visitors enter their full email address, complete Cloudflare Turnstile and
receive a six-digit email code. The shared form is used on the home,
workspace and administrator pages.

Configure a public Turnstile sitekey and the secret belonging to that widget;
its hostname list must include the site's domain. The server validates each
token's success, action and hostname before sending a code. The secret stays
on the server. Local development can leave the sitekey empty.

The widget is loaded asynchronously in explicit-render mode. The form uses
the script's load event, shows verification status and offers a retry after
loading errors. It does not call `turnstile.ready()`, which Cloudflare rejects
for async/defer scripts. Blank secrets cannot silently disable a configured
widget's server-side verification.

Cloudflare SMTP requires `smtp.mx.cloudflare.net`, port `465`, implicit TLS,
username `api_token`, and an API token with **Email Sending: Edit** as the
password. Onboard the sender domain for Email Sending on the same account.
Public signup requires **Workers Paid**: Workers Free only sends to verified
destination addresses, regardless of token permissions. Leave
`allowed_email_domains = []` to accept any email domain. See the official
[email plan requirements](https://developers.cloudflare.com/email-service/platform/pricing/)
and [SMTP settings](https://developers.cloudflare.com/email-service/api/send-emails/smtp/).

Delivery failures return a specific message to the sign-in form. Codes that
the email service rejected are invalidated and cannot open a session.

## Admin dashboard

Visit `/admin` and sign in with an email listed in `[auth] admin_emails`.
Every statistics API request checks administrator access and disables caching.

The dashboard includes 7-, 30- and 90-day UTC windows, account totals and new
accounts, distinct users submitting queries, query outcomes and history,
daily activity, spending totals, queue status and per-user spending controls.
Accounts and queries are paginated; totals include the full database.

Traffic recording begins when the updated server first opens the database.
It counts home and workspace HTML GETs, including repeat visits and bots,
without storing IP addresses or tracking cookies. These are page views, not
unique visitors. Earlier traffic is unavailable; the first day may be partial.
Admin pages, API calls, static assets, HEAD requests and missing pages are
excluded. Existing user and query history remains available.

## Validation

With the separate agent checkout installed at `sequora/`:

```bash
/path/to/agent-environment/bin/python -m unittest discover -s tests
```

The API suite uses a stubbed agent and makes no paid model calls. DOM tests
can run without the research agent:

```bash
npm install --prefix /tmp/sequora-ui-check --ignore-scripts --no-audit --no-fund jsdom@22.1.0
NODE_PATH=/tmp/sequora-ui-check/node_modules node --experimental-vm-modules tests/test_frontend.cjs
```

For the optional integration check, download Cloudflare's current
`https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit` to a
temporary file, and set `SEQUORA_TURNSTILE_SCRIPT` to its path when running
the DOM tests. The check reproduces the previous async-loader failure and
verifies that the real script renders its widget iframe. It does not solve
a CAPTCHA or send email.

## Static landing page

```bash
python scripts/build_static.py --config config.example.toml --url https://sequora.bio
```

This writes `dist/site/` and `dist/sequora-site.zip`. Static hosting contains
the landing page with the demo marked unavailable; the workspace and admin
API require the Python server.
