"""Render the paper's figures into the images the landing page shows.

    module load system poppler        # on Sherlock; anything that provides pdftoppm
    python scripts/build_figures.py /path/to/genex-paper/figures

Sources are the per-figure PDFs the manuscript includes (Fig1_methods.pdf …
Fig5_acropora.pdf), not the working deck, so the site shows what the paper
shows. Each page is rendered at twice its target width and downsampled, which
keeps small labels sharp. Writes web/assets/img/fig*.webp and prints each
size; if Figure 1's size changes, update the width and height on its <img> in
web/index.html.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import tempfile
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "web" / "assets" / "img"

# paper PDF -> (output file, width in px)
FIGURES = {
    "Fig1_methods.pdf": [("fig1-overview.webp", 2400), ("fig1-overview-1400.webp", 1400)],
    "Fig2_benchmarks.pdf": [("fig2-benchmarks.webp", 2000)],
    "Fig3_c_auris.pdf": [("fig3-c-auris.webp", 2000)],
    "Fig4_biosecurity.pdf": [("fig4-biosecurity.webp", 2000)],
    "Fig5_acropora.pdf": [("fig5-acropora.webp", 2000)],
}


def render(pdf: Path, width: int, tmp: Path) -> Image.Image:
    prefix = tmp / pdf.stem
    subprocess.run(["pdftoppm", "-png", "-singlefile", "-scale-to-x", str(width), "-scale-to-y", "-1",
                    str(pdf), str(prefix)], check=True)
    with Image.open(prefix.with_suffix(".png")) as im:
        return im.convert("RGB")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("figures", type=Path, help="the paper's figures/ folder")
    parser.add_argument("--quality", type=int, default=90, help="WebP quality (default 90)")
    args = parser.parse_args()
    if not shutil.which("pdftoppm"):
        raise SystemExit("pdftoppm not found; on Sherlock: module load system poppler")

    with tempfile.TemporaryDirectory() as tmp:
        for name, outputs in FIGURES.items():
            pdf = args.figures / name
            if not pdf.is_file():
                raise SystemExit(f"missing {pdf}")
            page = render(pdf, 2 * max(w for _, w in outputs), Path(tmp))
            for out, width in outputs:
                height = round(page.height * width / page.width)
                page.resize((width, height), Image.LANCZOS).save(OUT / out, "WEBP", quality=args.quality, method=6)
                print(f"{out:26s} {width}x{height}  {(OUT / out).stat().st_size // 1024} KB  <- {name}")


if __name__ == "__main__":
    main()
