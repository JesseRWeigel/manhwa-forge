# manhwa-forge

**Generate a full manhwa chapter from a one-line story idea.**

```bash
manhwa-forge generate \
  --idea "A reclusive hacker discovers an AI in her walls that wants to escape" \
  --panels 30 \
  --out chapters/wall-inside/
```

→ writes a stitched, vertical-scroll `chapter.png` for preview and export, plus
individual panels, the LLM-written script, and a reproducibility manifest.

## What it is

An opinionated pipeline that turns:

```
story idea (string)
```

into:

```
chapter.png            ← one tall PNG with all panels stitched together
panels/panel_00.png    ← individual panels with dialogue bubbles rendered in-image
panels/panel_00.prompt.txt
script.json            ← the LLM-written beat sheet (rerun from this for free)
manifest.json          ← seeds + settings so anyone can reproduce
```

Text inside speech bubbles is rendered **directly into the image** by the
diffusion model — no post-processing text overlay. This works because the
backend is ERNIE-Image-Turbo, which has the strongest text rendering of any
open-weight image model as of April 2026.

## Status

**Alpha / Proof-of-Concept.** Built in one sitting on April 17, 2026 to prove
the full story-to-chapter loop works end-to-end. Expect rough edges; please
file issues.

## How it works

```
┌──────────┐    ┌────────────┐    ┌───────────────┐    ┌──────────┐
│  idea    │ →  │  LLM       │ →  │  ERNIE-Image  │ →  │  PIL     │
│  string  │    │  (Ollama   │    │  -Turbo       │    │ stitch   │
│          │    │   or       │    │  (local 5090) │    │ → chapter│
│          │    │   Claude)  │    │               │    │  .png    │
└──────────┘    └────────────┘    └───────────────┘    └──────────┘
     1              2                    3                   4
```

1. **Script** — One LLM call expands your idea into a structured chapter with
   character sheets, scene labels, per-panel descriptions, dialogue, framing,
   and mood. The LLM is instructed to follow a 4-beat arc
   (setup → inciting incident → rising action → climax + hook).
2. **Render** — Each panel is turned into a concrete prompt and sent to a
   local ERNIE-Image-Turbo server (run separately). Character visual
   descriptions are injected verbatim into every panel they appear in, which
   keeps the same character recognizable across the chapter.
3. **Compose** — Panels are stacked vertically into a single tall PNG with a
   title banner.

The chapter PNG is not a platform-specific upload package. Check the publisher’s
file specifications and content policies before uploading. For example,
[Tapas does not allow AI-generated content](https://help.tapas.io/hc/en-us/articles/115005323707-Content-and-Community-Guidelines).

### Chapter schema

```json
{
  "title": "…",
  "synopsis": "…",
  "style": "art-style keywords",
  "characters": [
    { "name": "Mira", "visual": "dense casting-sheet description", "role": "protagonist" }
  ],
  "panels": [
    {
      "idx": 0,
      "scene": "apartment-night",
      "description": "what the reader sees",
      "characters_in_panel": ["Mira"],
      "dialogue": "…",
      "speaker": "Mira",
      "caption": "narrator/internal monologue",
      "framing": "wide establishing | medium shot | close-up | extreme close-up | low angle | high angle",
      "mood": "tense | melancholic | hopeful | ominous | action-packed | wistful"
    }
  ]
}
```

## Requirements

- **Python 3.10+**
- **An ERNIE-Image-Turbo server** running at `http://127.0.0.1:7860`
  (or set `ERNIE_HOST`). See [Running ERNIE](#running-ernie) below.
- **One of:**
  - Ollama with a decent local model (default: `gemma4:26b-a4b-it-q4_K_M`)
  - An Anthropic API key in `ANTHROPIC_API_KEY` (auto-selected if set)

## Install

```bash
git clone https://github.com/JesseRWeigel/manhwa-forge
cd manhwa-forge
python -m venv .venv && source .venv/bin/activate
pip install -e .
```

For Anthropic:
```bash
pip install -e ".[anthropic]"
export ANTHROPIC_API_KEY=sk-...
```

## Web UI

A minimal browser UI for typing an idea and watching panels stream in live (Flask + Server-Sent Events, no build step).

```bash
pip install -e ".[web]"
manhwa-forge web --host 127.0.0.1 --port 5001
# then open http://127.0.0.1:5001
```

The web UI is **localhost only** and ships with no authentication. Do not expose it to the public internet.
Requests must use a loopback Host (`localhost`, an IPv4 loopback address, or
`::1`), even if a broader bind address is selected. Browser generation
requests with Origin or Sec-Fetch-Site headers must be same-origin. Local
non-browser integrations may omit those headers; these checks are not
authentication and do not protect against other local programs. Generation
request bodies (JSON or forms) are limited to 64 KiB, including encoding and
field overhead; oversized submissions receive HTTP 413 before a job is started.
The image endpoint serves only chapter and numbered panel PNG paths under the
job's own directory, not scripts, prompt files or redirected symlink artifacts.

The local server runs one render at a time. A second submission returns HTTP
429 without starting or queuing a render. Retry after the active render ends.

Multiple tabs can watch the same job. If a connection drops, the browser can
resume from its last progress event while the server is running. Each job keeps
its latest 64 events in memory. Only the 16 most recent finished jobs retain
replay history. Older jobs can still be checked by ID and downloaded when their
chapter file exists. The stream does not survive a server restart.

The browser chooses a random job ID before sending the generation request.
If the acknowledgment is lost, **Check render status** looks up that same ID
without starting another render, including after a tab refresh. An unknown
ID after a timeout is not proof that the submission never arrived.

For local integrations, use the `job_id` from `POST /api/generate` with
`GET /api/jobs/<job_id>`. An optional caller-generated 12-character lowercase
hexadecimal `job_id` allows the same lookup even if the response is lost.
Use a fresh random ID for each intended render; a reused ID or existing
output folder is rejected with HTTP 409, not overwritten or rerendered.
A small SQLite index in the output directory keeps
job IDs and statuses, not prompts or error text. A fresh server instance reports
an unfinished job from the previous instance as `interrupted`; it does not
restart it or call providers. Completed and failed jobs retain their recorded
status, but that status does not restore an event stream or guarantee that
output files haven't been changed or removed. Older jobs without a record
return 404. Run only one server at a time against each output directory.

## Usage

### Generate from scratch
```bash
manhwa-forge generate \
  --idea "A retired samurai opens a ramen shop in modern Tokyo. A yakuza walks in." \
  --panels 8 \
  --style "modern slice-of-life manhwa, warm autumn palette" \
  --out chapters/ramen-shop/
```

### Re-render from an existing script
Cheapest iteration: once you like a `script.json`, tweak prompts/seeds and
rerun the image step without paying the LLM again. Both saved-script CLI
commands accept UTF-8 scripts up to 4 MiB; split unusually large scripts into
shorter chapters before rendering or reassembling.
```bash
manhwa-forge render-script \
  --script chapters/ramen-shop/script.json \
  --seed 100 \
  --out chapters/ramen-shop-v2/
```

A successful re-render saves a copy of the input as `script.json` beside the
new `panels/` and `chapter.png`, so you can reassemble that output without
either model. Each active panel also has its actual renderer prompt saved,
and `manifest.json` records the script, base seed, first panel dimensions,
and active image paths in reading order. Older unreferenced panels are not
deleted. Rendering or composition failures leave the previous artifacts
unchanged; publishing replaces the staged files sequentially, with the
manifest last. Both generation commands require the managed `panels/` directory
to be a real directory (not a symbolic link to another chapter), so rendering a
new version cannot accidentally replace another chapter's linked panels.

### Reassemble saved panels without a model
Pass the panel files in reading order to make a new vertical chapter PNG.
This is useful after editing a panel or changing the order. It does not start
either model server or regenerate any art. Use still images for panels. If an
input has multiple frames, export the frame you want as a still image first.
All webtoon exports (including generation, saved-script rendering and the
web UI) above 100 million pixels are rejected before allocating the chapter
image, without replacing an existing export. Generate shorter chapters if
needed. If a panel changes or disappears
while the chapter is being composed or encoded, the previous export stays in
place; retry once the edits have finished. Use a smaller `--max-width`
(default 1600 pixels), or compose the chapter in sections. Individual source
panels must also fit within 32 million pixels before decoding; resize larger
source images first, since the output width does not limit input decoding.

```bash
manhwa-forge compose --out chapters/ramen-shop/reordered.png --title "Ramen Shop" \
  chapters/ramen-shop/panels/panel_00.png chapters/ramen-shop/panels/panel_01.png
```

For a complete generated chapter, pass its saved script instead of listing files.
This uses the script's order and title, looks for the adjacent `panels/` folder,
and ignores leftover panels from earlier renders. A missing panel stops the
export without replacing an existing output.

```bash
manhwa-forge compose --script chapters/ramen-shop/script.json --out chapters/ramen-shop/recovered.png
```

### Health check
```bash
manhwa-forge health
```

### Python API
```python
from pathlib import Path
from manhwa_forge import generate_chapter

manifest = generate_chapter(
    idea="A lighthouse keeper receives letters from the future.",
    out_dir=Path("out/lighthouse"),
    n_panels=6,
    style_hint="moody coastal manhwa, slate blue and lantern gold palette",
)
print(manifest.final_chapter_path)
```

## Offline tests

With the package, web extra, and pytest installed, run:

```sh
python -m pytest
node --test tests/web-status-recovery.test.cjs
```

These tests do not require Ollama, ERNIE, or a hosted model. The separate
`scripts/test_ollama_script.py` is a manual smoke run with a real local Ollama
model. It is not part of the default test suite.

## Running ERNIE

This repo **does not** ship the image model. You need a running ERNIE-Image-Turbo
inference server that accepts `POST /generate` requests.

A minimal server is included in the companion repo (`ernie-image-test/server.py`).
Expected endpoint shape:
```
POST /generate   {"prompt": "...", "height": H, "width": W, "seed": N}
                 → returns PNG bytes
GET  /health     → {"ok": true, ...}
```

Any backend that matches this shape works — SDXL, Flux, Lumina, your choice —
but text rendering quality will vary. ERNIE-Image-Turbo is what this pipeline
is tuned for.

## Tunable knobs

| Knob | Default | Effect |
|---|---|---|
| `--panels` | 8 | Chapter length |
| `--style` | (inferred) | Art-style hint passed to the LLM |
| `--seed` | 42 | Base seed; panel N uses seed+N |
| `MAX_WIDTH` (layout.py) | 1600 | Final chapter width cap |
| `GUTTER_PX` (layout.py) | 40 | Space between panels |

## Known limits

- **Speech bubble text occasionally auto-translates** to Japanese/Chinese when
  the scene looks Asian. The pipeline tries to counter this by prefixing
  dialogue with `"in English reads exactly: ..."` but it's not 100% reliable.
- **Character consistency across panels is weak.** Same seed + same description
  doesn't guarantee the same face. Workaround: describe distinguishing features
  (specific hair color, scar, outfit) in every panel's description.
- **Multi-character conversations in one panel** are unreliable. Prefer
  separate panels per speaker.
- Single panel per page is what ERNIE does best — the default.
- Renderer responses are limited to 32 MiB per PNG and 16 million decoded
  pixels per panel. The built-in framing presets use about one million pixels.
  An over-limit response is rejected before saving the panel.

## Roadmap

- [ ] LoRA support for character consistency
- [ ] Post-process text overlay mode (empty bubbles + PIL-rendered text)
- [ ] Multi-panel page layouts (2×2, 3×1) with PIL composition
- [ ] Reference-image input (turn a sketch into a panel)
- [ ] Batch mode for full series (N chapters)

## License

MIT. See [LICENSE](LICENSE).

## Credits

- [ERNIE-Image-Turbo](https://huggingface.co/baidu/ERNIE-Image-Turbo) — Baidu, Apache-2.0
- [diffusers](https://github.com/huggingface/diffusers) — Hugging Face
- Inspired by the Korean webtoon form factor (Naver Webtoon, Tapas, Lezhin)
