"""Build the landing page as a static site, for hosting without the demo server.

    python scripts/build_static.py --url https://sequora.bio

Writes dist/site/ and dist/sequora-site.zip, ready for Cloudflare Pages
(Workers & Pages → Create → Pages → Upload assets). The demo section says the
demo is opening soon; nothing on the page calls the server. When the demo
server is live behind Cloudflare, point the domain at it instead.

Only public values reach the bundle: the per-visitor allowance and the links
from config.toml. Overall budgets stay out.
"""

from __future__ import annotations

import argparse
import json
import shutil
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
SKIP_ASSETS = {"app.js", "admin.js", "app.css"}  # workspace and admin only

CSP = ("default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; frame-src 'none'; "
       "font-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")

HEADERS = f"""/*
  Content-Security-Policy: {CSP}
  X-Content-Type-Options: nosniff
  Referrer-Policy: same-origin
  Permissions-Policy: camera=(), microphone=(), geolocation=()
  Strict-Transport-Security: max-age=31536000

/assets/fonts/*
  Cache-Control: public, max-age=31536000, immutable

/assets/*
  Cache-Control: public, max-age=3600

/api/*
  Content-Type: application/json
  Cache-Control: no-cache
"""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="https://sequora.bio", help="public address of the site")
    ap.add_argument("--config", default=str(ROOT / "config.toml"))
    ap.add_argument("--out", default=str(ROOT / "dist"))
    args = ap.parse_args()

    with open(args.config, "rb") as fh:
        cfg = tomllib.load(fh)
    out = Path(args.out)
    site = out / "site"
    if site.exists():
        shutil.rmtree(site)
    site.mkdir(parents=True)

    url = args.url.rstrip("/")
    (site / "index.html").write_text(
        (WEB / "index.html").read_text(encoding="utf-8").replace("%PUBLIC_URL%", url), encoding="utf-8")
    shutil.copytree(WEB / "assets", site / "assets",
                    ignore=lambda d, names: [n for n in names if n in SKIP_ASSETS])

    public = {
        "demo_open": False,
        "per_user_usd": cfg.get("budget", {}).get("per_user_usd", 5),
        "links": {k: v for k, v in cfg.get("links", {}).items() if v},
        "examples": [],
    }
    (site / "api").mkdir()
    (site / "api" / "config").write_text(json.dumps(public), encoding="utf-8")
    (site / "_headers").write_text(HEADERS, encoding="utf-8")
    (site / "robots.txt").write_text(f"User-agent: *\nAllow: /\nSitemap: {url}/sitemap.xml\n", encoding="utf-8")
    (site / "sitemap.xml").write_text(
        f'<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f"<url><loc>{url}/</loc></url></urlset>\n", encoding="utf-8")

    archive = out / "sequora-site.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(site.rglob("*")):
            if path.is_file():
                zf.write(path, path.relative_to(site))
    files = sum(1 for p in site.rglob("*") if p.is_file())
    size = sum(p.stat().st_size for p in site.rglob("*") if p.is_file())
    print(f"{files} files, {size / 1e6:.1f} MB -> {site}\nupload: {archive}")


if __name__ == "__main__":
    main()
