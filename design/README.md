# Sequora visual identity

The website carries the preprint's design onto the screen. Everything here
derives from the manuscript template (`genex-paper/reference/Sequora_LaTeX_template.zip`,
`sequora.sty`): its four colors, its running head, its abstract box and its
caption style. When the two disagree, the paper wins.

Files in this folder:

| File | What it is |
|---|---|
| `tokens.json` | Colors, type scale, radii and spacing as data |
| `mark.svg` | The mark: three aligned sequence rows, one copper segment |
| `wordmark.svg` | Mark plus name, for slides and headers |
| `index.html` | Live specimen, served at `/design/` by the demo server |

The CSS source of truth is `web/assets/css/tokens.css`; keep `tokens.json` in step with it.

## Color

| Token | Hex | Template name | Use |
|---|---|---|---|
| `accent` | `#275E60` | Accent | Links, primary buttons, rules, evidence markers |
| `ink` | `#253238` | Ink | Text and headings |
| `mist` | `#EFF5F4` | Mist | Abstract box, summary panel, highlighted table cells |
| `copper` | `#B47743` | Copper | Claims, and nothing else |

Tints follow xcolor's mixing with white, so `accent-55` on screen matches
`Accent!55` in print: `accent-55` `#88A6A8` is the header rule, `accent-35`
`#B3C7C7` frames boxes, `accent-10` `#E9EFEF` fills citation chips and title
bars. Secondary text is `muted` `#5E6B70` (5.4:1 on white).

Copper is the only warm color, and it stays rare: it marks a claim (the
left rule and type label on a claim card), as the claim box does in Figure 1B.
Evidence is always teal. Do not introduce new hues; use tints instead. Status
red (`#A2433B`) appears only for failures.

## Type

Inter Display throughout, self-hosted in `web/assets/fonts` (SIL Open Font
License, `LICENSE.txt`). Weights: 400 body, 500 emphasis, 600 headings, 700
labels and the name. System monospace for sequences, accessions and tool names.

| Role | Size | Weight | Tracking |
|---|---|---|---|
| Display (name) | 52–88 px, fluid | 600 | −0.045em |
| Section heading | 30–40 px, fluid | 600 | −0.02em |
| Card heading | 21 px | 600 | −0.02em |
| Lead | 19–23 px | 400 | −0.018em |
| Body | 16.5 px / 1.6 | 400 | +0.003em |
| Label | 12.5 px, uppercase | 700 | +0.12em |

Labels in small capitals stand in for the template's sans-serif `ABSTRACT`
heading: accent color, wide tracking, optionally followed by a short accent rule.

## Components from the template

- **Running head.** Name in accent, thin `accent-55` rule under the header.
- **Abstract box.** `mist` ground, 2 px accent rule on the left, `ABSTRACT` label with a short rule.
- **Technical box.** White body, `accent-75` frame, `accent-10` title bar with ink title. Used for the sign-in card.
- **Takeaway box.** Accent title bar with white text over a `mist-65` body.
- **Captions.** Bold label, a thin vertical bar, bold title sentence, then plain text: **Figure 1** | **Sequora overview.** (A) …
- **Tables.** Booktabs: heavy top and bottom rules, light rule under the header, no verticals. The Sequora column sits on `mist`, like `\methodrow`.
- **Link line.** Bold accent links separated by thin `accent-60` bars, as in `\paperLinks`.

## Components for the demo

- **Claim card.** Copper left rule, uppercase copper type label, statement in ink, confidence as a thin accent bar with a two-decimal value. "calibrated" appears only when the calibration head changed the score.
- **Citation chip.** Inline `[Source:ID]` becomes a rounded `accent-10` chip linking to the source database.
- **Evidence row.** Teal dot, source in bold, linked accession in monospace, evidence type right-aligned in muted text.
- **Trace row.** Status dot (copper running, teal done, red failed, hollow blocked), tool name in monospace, server in muted text, elapsed time right-aligned.

## Mark

Three rounded bars, like aligned reads, with a copper segment for the claim
drawn from them. Clear space of one bar height on every side. Minimum size
16 px. Use it in accent and copper on white or mist; on dark grounds use the
white variant (all bars `#FFFFFF`, copper kept).

## Voice

Plain and specific, as in the paper: numbers with their denominators ("105
of 111"), no superlatives the results do not support, and every capability
paired with its limit. Claims are "computational hypotheses grounded in the
cited evidence"; say so wherever results are shown.

## Motion

One entrance (claims rising into the specimen card) and one progress line while
an analysis runs. Everything honors `prefers-reduced-motion`.
