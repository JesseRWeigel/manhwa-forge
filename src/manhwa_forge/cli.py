"""Click-based CLI."""
from __future__ import annotations
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import click
from pydantic import ValidationError
from requests import RequestException

from .layout import ChapterSizeError, MAX_WIDTH
from .models import ChapterManifest, ChapterScript
from .pipeline import PanelDirectoryError, check_panel_directory, generate_chapter
from .render import ErnieClient, InvalidPanelImageError
from .story import StoryResponseTooLarge


# A saved, pretty-printed chapter has more overhead than the provider response.
MAX_SAVED_SCRIPT_BYTES = 4 * 1024 * 1024


def _read_snapshot(path: Path, limit: int) -> bytes:
    """Read no more than the permitted snapshot plus one sentinel byte."""
    with path.open("rb") as stream:
        return stream.read(limit + 1)


def _read_saved_script(script_path: Path) -> tuple[ChapterScript, bytes]:
    """Read a saved UTF-8 script and identify malformed input for the caller."""
    try:
        script_bytes = _read_snapshot(script_path, MAX_SAVED_SCRIPT_BYTES)
        if len(script_bytes) > MAX_SAVED_SCRIPT_BYTES:
            raise click.ClickException(
                f"Saved script {script_path} exceeds the {MAX_SAVED_SCRIPT_BYTES:,} byte limit"
            )
        script = ChapterScript.model_validate_json(script_bytes.decode("utf-8"))
    except (OSError, UnicodeError) as error:
        raise click.ClickException(f"Could not read saved script {script_path}: {error}") from error
    except ValidationError as error:
        first = error.errors(include_input=False, include_url=False)[0]
        field = ".".join(str(part) for part in first["loc"])
        detail = f"{field}: {first['msg']}" if field else first["msg"]
        raise click.ClickException(f"Could not read saved script {script_path}: {detail}") from error
    return script, script_bytes


@click.group()
@click.version_option(package_name="manhwa-forge")
def cli() -> None:
    """manhwa-forge — story idea → full manhwa chapter."""


@cli.command()
@click.option("--idea", required=True, help="One-line story idea.")
@click.option("--panels", default=30, show_default=True, type=click.IntRange(min=1), help="Number of panels.")
@click.option("--style", default=None, help="Art-style hint, e.g. 'murim cultivation, stormy palette'.")
@click.option("--out", "out_dir", default="outputs/latest", show_default=True,
              type=click.Path(path_type=Path), help="Output directory.")
@click.option("--seed", default=42, show_default=True, type=int, help="Base seed for reproducibility.")
def generate(idea: str, panels: int, style: str | None, out_dir: Path, seed: int) -> None:
    """Generate a chapter from scratch."""
    if not idea.strip():
        raise click.BadParameter("Story idea must be nonempty text", param_hint="--idea")
    try:
        manifest = generate_chapter(
            idea=idea, out_dir=out_dir, n_panels=panels, style_hint=style, seed_base=seed,
        )
    except ChapterSizeError as error:
        raise click.ClickException(f"{error}. Generate a shorter chapter.") from error
    except (PanelDirectoryError, StoryResponseTooLarge) as error:
        raise click.ClickException(str(error)) from error
    click.secho(f"\n✓ {manifest.final_chapter_path}", fg="green")


@cli.command()
@click.option("--script", "script_path", required=True,
              type=click.Path(exists=True, dir_okay=False, path_type=Path),
              help="Existing script.json (skip the LLM step).")
@click.option("--out", "out_dir", default="outputs/latest", show_default=True,
              type=click.Path(path_type=Path), help="Output directory.")
@click.option("--seed", default=42, show_default=True, type=int)
def render_script(script_path: Path, out_dir: Path, seed: int) -> None:
    """Render panels + composite from an already-written script.json."""
    from .prompts import build_panel_prompt, size_for_framing
    from .layout import compose_webtoon
    import time
    from PIL import Image

    script, script_bytes = _read_saved_script(script_path)
    if not script.panels:
        raise click.ClickException("Script must contain at least one panel")
    seen_indices: set[int] = set()
    for beat in script.panels:
        if beat.idx in seen_indices:
            raise click.ClickException(f"Duplicate panel index: {beat.idx}")
        seen_indices.add(beat.idx)

    saved_script = out_dir / "script.json"
    final = out_dir / "chapter.png"
    panels_dir = out_dir / "panels"
    manifest_path = out_dir / "manifest.json"
    target_panels = [panels_dir / f"panel_{beat.idx:02d}.png" for beat in script.panels]
    destinations = [saved_script, final, manifest_path, *(
        artifact for panel in target_panels for artifact in (panel, panel.with_suffix(".prompt.txt"))
    )]

    def check_destinations() -> None:
        try:
            check_panel_directory(panels_dir)
        except PanelDirectoryError as error:
            raise click.ClickException(f"Could not save render: {error}") from error
        for path in destinations:
            if path.is_dir():
                raise click.ClickException(f"Could not save render: {path} is a directory")

    check_destinations()

    out_dir.mkdir(parents=True, exist_ok=True)

    ernie = ErnieClient()
    try:
        ernie.health()
    except Exception as e:
        raise click.ClickException(f"ERNIE server unreachable: {e}")

    t0 = time.time()
    # Keep the last complete render intact until all new panels and the
    # composite have been produced. Stage on the destination filesystem.
    with TemporaryDirectory(prefix=".render-", dir=out_dir) as scratch:
        staging = Path(scratch)
        staged_script = staging / saved_script.name
        try:
            # Do not follow the output filename if it is a symlink. An export
            # should not depend on a script in another directory staying put.
            copy_script = script_path.resolve() != saved_script.parent.resolve() / saved_script.name
            if copy_script:
                staged_script.write_bytes(script_bytes)
        except OSError as error:
            raise click.ClickException(f"Could not stage saved script for {out_dir}: {error}") from error
        panel_paths = []
        for beat in script.panels:
            h, w = size_for_framing(beat.framing)
            prompt = build_panel_prompt(beat, script)
            panel = staging / f"panel_{beat.idx:02d}.png"
            t = time.time()
            try:
                ernie.generate_to_file(panel, prompt=prompt, height=h, width=w, seed=seed + beat.idx)
                panel.with_suffix(".prompt.txt").write_text(prompt, encoding="utf-8")
            except InvalidPanelImageError as error:
                raise click.ClickException(str(error)) from error
            except (RequestException, OSError) as error:
                raise click.ClickException(f"Could not render {panel.name}: {error}") from error
            panel_paths.append(panel)
            click.echo(f"  [{beat.idx:02d}] {time.time()-t:.1f}s")

        staged_chapter = staging / final.name
        try:
            compose_webtoon(panel_paths, staged_chapter, title=script.title)
        except ChapterSizeError as error:
            raise click.ClickException(f"{error}. Split the saved script into shorter chapters.") from error
        except (OSError, ValueError, Image.DecompressionBombError) as error:
            raise click.ClickException(f"Could not compose chapter: {error}") from error

        staged_manifest = staging / manifest_path.name
        try:
            with Image.open(panel_paths[0]) as first:
                width, height = first.size
            manifest = ChapterManifest(
                script=script,
                width=width,
                height=height,
                seed_base=seed,
                image_paths=[str(path) for path in target_panels],
                final_chapter_path=str(final),
                total_elapsed_s=round(time.time() - t0, 1),
            )
            staged_manifest.write_text(manifest.model_dump_json(indent=2), encoding="utf-8")
        except (OSError, ValueError, Image.DecompressionBombError) as error:
            raise click.ClickException(f"Could not stage manifest: {error}") from error

        # The destination may have changed while the renderer was working.
        try:
            check_destinations()
            if not copy_script:
                # In-place renders leave the edited script alone. Do not pair
                # output rendered from our old snapshot with a newer script.
                try:
                    current_script = _read_snapshot(saved_script, len(script_bytes))
                except FileNotFoundError:
                    current_script = None
                if current_script != script_bytes:
                    raise click.ClickException(
                        f"Saved script changed during rendering: {saved_script}. "
                        "No new output was saved; rerun with the current script."
                    )
            panels_dir.mkdir(exist_ok=True)
            for panel in panel_paths:
                panel.replace(panels_dir / panel.name)
                prompt_path = panel.with_suffix(".prompt.txt")
                prompt_path.replace(panels_dir / prompt_path.name)
            staged_chapter.replace(final)
            if copy_script:
                staged_script.replace(saved_script)
            staged_manifest.replace(manifest_path)
        except OSError as error:
            raise click.ClickException(f"Could not save render to {out_dir}: {error}") from error

    click.secho(f"\n✓ {final}  ({time.time()-t0:.1f}s)", fg="green")


@cli.command()
@click.argument("panels", nargs=-1,
                type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--script", "script_path", type=click.Path(exists=True, dir_okay=False, path_type=Path),
              help="Read order and title from script.json beside the panels directory.")
@click.option("--out", "output", required=True, type=click.Path(dir_okay=False, path_type=Path),
              help="Destination chapter PNG.")
@click.option("--title", default=None, help="Optional chapter title banner.")
@click.option("--max-width", default=MAX_WIDTH, show_default=True,
              type=click.IntRange(1, MAX_WIDTH), help="Limit the exported chapter width in pixels.")
def compose(
    panels: tuple[Path, ...], output: Path, title: str | None, script_path: Path | None,
    max_width: int,
) -> None:
    """Build a webtoon PNG from saved panels in the order given. No model needed."""
    from PIL import Image

    from .layout import compose_webtoon

    if bool(panels) == (script_path is not None):
        raise click.UsageError("Provide either --script or panel paths, not both")
    if output.suffix.lower() != ".png":
        raise click.BadParameter("Destination must end in .png", param_hint="--out")
    try:
        before_publish = None
        if script_path is not None:
            script, script_bytes = _read_saved_script(script_path)
            if script_path.resolve() == output.resolve():
                raise click.ClickException("Output must not be the saved script")

            def check_script() -> None:
                # Composition uses a snapshot of the script order and title.
                # Recheck after encoding so a concurrent editor save cannot
                # silently publish a chapter using an outdated script.
                if script_path.resolve() == output.resolve():
                    raise click.ClickException("Output must not be the saved script")
                try:
                    current_script = _read_snapshot(script_path, len(script_bytes))
                except OSError:
                    current_script = None
                if current_script != script_bytes:
                    raise click.ClickException(
                        f"Saved script changed while composing: {script_path}; retry with the current script"
                    )

            before_publish = check_script
            indices = [beat.idx for beat in script.panels]
            if not indices:
                raise click.ClickException("Script must contain at least one panel")
            seen: set[int] = set()
            for idx in indices:
                if idx in seen:
                    raise click.ClickException(f"Duplicate panel index: {idx}")
                seen.add(idx)
            panel_dir = script_path.parent / "panels"
            panels = tuple(panel_dir / f"panel_{idx:02d}.png" for idx in indices)
            for idx, panel in zip(indices, panels):
                if not panel.is_file():
                    raise click.ClickException(f"Missing saved panel {idx}: {panel}")
            if title is None:
                title = script.title
        destination = output.resolve()
        if any(panel.resolve() == destination for panel in panels):
            raise click.ClickException("Output must not be one of the input panels")
        compose_webtoon(
            list(panels), output, title=title, max_width=max_width,
            before_publish=before_publish,
        )
    except ChapterSizeError as error:
        raise click.ClickException(f"{error}. Try a smaller --max-width or split the chapter.") from error
    except (OSError, ValueError, Image.DecompressionBombError) as error:
        raise click.ClickException(f"Could not compose chapter: {error}") from error
    click.secho(f"✓ {output}", fg="green")


@cli.command()
def health() -> None:
    """Ping the ERNIE server."""
    client = ErnieClient()
    try:
        h = client.health()
        click.echo(json.dumps(h, indent=2))
    except Exception as e:
        raise click.ClickException(f"ERNIE server unreachable at {client.host}: {e}")


@cli.command()
@click.option("--host", default="127.0.0.1", show_default=True, help="Bind address. Keep on localhost — no auth.")
@click.option("--port", default=5001, show_default=True, type=int)
def web(host: str, port: int) -> None:
    """Launch the local web UI (Flask + SSE). Install with: pip install -e '.[web]'."""
    try:
        from .web import create_app
    except ImportError as e:
        raise click.ClickException(
            f"Web UI deps missing ({e}). Install with: pip install -e '.[web]'"
        )
    app = create_app()
    click.secho(f"→ http://{host}:{port}  (Ctrl-C to stop)", fg="green")
    # debug=False is deliberate: exposing the Werkzeug debugger is a known RCE.
    app.run(host=host, port=port, debug=False, threaded=True)


if __name__ == "__main__":
    cli()
