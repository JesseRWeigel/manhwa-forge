"""Assemble panel images into a final chapter.

Two output modes:
  - `webtoon`: one tall PNG scrollable top-to-bottom (standard for Tapas,
    Webtoons, Manta, Lezhin). Panels stacked vertically with a small gutter
    and subtle shadow.
  - `book`: side-by-side 2-page spread (traditional manga/manhwa paperback).

The webtoon mode is the default because that's where manhwa actually gets
read in 2026.
"""
from __future__ import annotations
from collections.abc import Callable
from contextlib import closing
from os import fstat, stat_result
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import BinaryIO
from PIL import ExifTags, Image, ImageDraw, ImageFont, ImageOps

GUTTER_PX = 40
PAGE_BG = (248, 247, 244)  # warm off-white, eye-friendly on mobile
MAX_WIDTH = 1600  # cap width so the chapter file isn't absurdly large
MAX_CHAPTER_PIXELS = 100_000_000  # bound the default canvas across all entry points
MAX_SOURCE_PANEL_PIXELS = 32_000_000  # bound full-resolution decoding, even when downscaling


class ChapterSizeError(ValueError):
    """The proposed output exceeds the caller’s pixel budget."""


def _load_images(paths: list[Path]) -> list[Image.Image]:
    return [Image.open(p).convert("RGB") for p in paths]


def _panel_revision(stream: BinaryIO) -> tuple[int, int, int, int, int]:
    return _file_revision(fstat(stream.fileno()))


def _file_revision(stat: stat_result) -> tuple[int, int, int, int, int]:
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def _panel_changed(path: Path) -> ValueError:
    return ValueError(f"Panel changed while composing: {path}; retry with unchanged input panels")


def _check_source_budget(source: Image.Image, path: Path) -> None:
    width, height = source.size
    if width * height > MAX_SOURCE_PANEL_PIXELS:
        raise ValueError(
            f"{path}: source panel exceeds the {MAX_SOURCE_PANEL_PIXELS:,}-pixel limit; "
            "resize the input panel first"
        )


def _check_output_is_not_panel(panel_paths: list[Path], out_path: Path) -> None:
    destination = out_path.resolve()
    if any(panel.resolve() == destination for panel in panel_paths):
        raise ValueError("Output must not be one of the input panels")


def compose_webtoon(
    panel_paths: list[Path],
    out_path: Path,
    title: str | None = None,
    gutter: int = GUTTER_PX,
    max_width: int = MAX_WIDTH,
    *,
    max_pixels: int | None = MAX_CHAPTER_PIXELS,
    before_publish: Callable[[], None] | None = None,
) -> Path:
    """Stack panels vertically into one tall chapter image."""
    if not panel_paths:
        raise ValueError("no panels to compose")

    _check_output_is_not_panel(panel_paths, out_path)

    # Read only headers to size the canvas. Keeping all decoded panels (and
    # their resized copies) alongside the canvas is costly for long chapters.
    sizes = []
    headers = []
    for path in panel_paths:
        with path.open("rb") as stream, closing(Image.open(stream)) as source:
            _check_source_budget(source, path)
            if getattr(source, "is_animated", False):
                raise ValueError(f"Animated or multi-frame panel: {path}; export one frame as a still image first")
            width, height = source.size
            # JPEG EXIF is in the header. Other formats may decode the pixels
            # when reading EXIF, so leave their existing layout path alone.
            orientation = _jpeg_orientation(source)
            headers.append(((source.size, orientation), _panel_revision(stream)))
            sizes.append((height, width) if orientation in (5, 6, 7, 8) else (width, height))
    target_w = min(max_width, max(width for width, _ in sizes))
    # A valid thin panel may round down to zero rows. Keep one row.
    heights = [max(1, height * target_w // width) for width, height in sizes]

    title_h = 140 if title else 0
    total_h = title_h + sum(heights) + gutter * (len(heights) + 1)
    total_pixels = target_w * total_h
    if max_pixels is not None and total_pixels > max_pixels:
        raise ChapterSizeError(
            f"Chapter would be {target_w:,} × {total_h:,} ({total_pixels:,} pixels), "
            f"over the {max_pixels:,}-pixel limit"
        )
    with closing(Image.new("RGB", (target_w, total_h), PAGE_BG)) as canvas:
        if title:
            _draw_title(canvas, title, target_w, title_h)

        y = title_h + gutter
        for path, target_h, (header, revision) in zip(panel_paths, heights, headers):
            with path.open("rb") as stream, closing(Image.open(stream)) as source:
                _check_source_budget(source, path)
                # A panel can be replaced while the editor is saving. Don't
                # paste against stale dimensions or silently use a newer revision.
                orientation = _jpeg_orientation(source)
                if (
                    _panel_revision(stream) != revision
                    or getattr(source, "is_animated", False)
                    or (source.size, orientation) != header
                ):
                    raise _panel_changed(path)
                if orientation in (2, 3, 4, 5, 6, 7, 8):
                    ImageOps.exif_transpose(source, in_place=True)
                # PNGs may store alpha in a channel or as a transparent
                # palette/color entry. Preserve it through resizing.
                has_alpha = "A" in source.getbands() or "transparency" in source.info
                with closing(source.convert("RGBA" if has_alpha else "RGB")) as panel:
                    if _panel_revision(stream) != revision:
                        raise _panel_changed(path)
                    if panel.width != target_w:
                        with closing(panel.resize((target_w, target_h), Image.LANCZOS)) as resized:
                            _paste_panel(canvas, resized, y)
                    else:
                        _paste_panel(canvas, panel, y)
            y += target_h + gutter

        def check_inputs() -> None:
            # An editor may save an earlier panel while the later ones are
            # decoded or while Pillow is encoding the tall chapter. Compare
            # every original revision immediately before publication, without
            # decoding the panels a second time.
            for path, (_, revision) in zip(panel_paths, headers):
                try:
                    current = _file_revision(path.stat())
                except OSError as error:
                    raise _panel_changed(path) from error
                if current != revision:
                    raise _panel_changed(path)
            if before_publish is not None:
                before_publish()
            _check_output_is_not_panel(panel_paths, out_path)

        _save_chapter(canvas, out_path, check_inputs)
    return out_path


def _jpeg_orientation(source: Image.Image) -> int:
    return source.getexif().get(ExifTags.Base.Orientation, 1) if source.format == "JPEG" else 1


def _paste_panel(canvas: Image.Image, panel: Image.Image, y: int) -> None:
    if panel.mode == "RGBA":
        with closing(panel.getchannel("A")) as alpha:
            canvas.paste(panel, (0, y), alpha)
    else:
        canvas.paste(panel, (0, y))


def _save_chapter(
    canvas: Image.Image, out_path: Path, before_publish: Callable[[], None] | None = None,
) -> None:
    """Replace the published chapter only after encoding has finished."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    # Same directory makes the replacement atomic on the target filesystem.
    # Close the handle first so Pillow and Windows can reopen the staging file.
    with NamedTemporaryFile(
        dir=out_path.parent, prefix=".chapter-", suffix=out_path.suffix, delete=False
    ) as temporary:
        staged = Path(temporary.name)
    try:
        canvas.save(staged, optimize=True)
        if before_publish is not None:
            before_publish()
        staged.replace(out_path)
    finally:
        staged.unlink(missing_ok=True)


def _draw_title(canvas: Image.Image, title: str, width: int, height: int) -> None:
    draw = ImageDraw.Draw(canvas)
    # banner background
    draw.rectangle([(0, 0), (width, height)], fill=(30, 30, 36))
    # try to find a nice serif, fall back to default
    font = None
    for candidate in [
        "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSerif-Bold.ttf",
        "/usr/share/fonts/TTF/DejaVuSerif-Bold.ttf",
    ]:
        try:
            font = ImageFont.truetype(candidate, 56)
            break
        except OSError:
            continue
    if font is None:
        font = ImageFont.load_default()
    title = " ".join(title.split())
    available_width = width - 2 * min(24, max(4, width // 12))
    if not title or available_width <= 0:
        return

    def bounds(text: str) -> tuple[int, int, int, int]:
        return draw.textbbox((0, 0), text, font=font)

    def fits(bbox: tuple[int, int, int, int]) -> bool:
        x, y, right, bottom = bbox
        return right - x <= available_width and bottom - y <= height - 24

    bbox = bounds(title)
    if isinstance(font, ImageFont.FreeTypeFont):
        for size in (48, 40, 32, 24, 18, 14):
            if fits(bbox):
                break
            if size >= font.size:
                continue
            font = font.font_variant(size=size)
            bbox = bounds(title)

    if not fits(bbox):
        # Keep a readable size on narrow output instead of shrinking without
        # limit. Only the banner is abbreviated, not the script or manifest.
        suffix = "..."
        if not fits(bounds(suffix)):
            return
        shortened = suffix
        lo, hi = 1, len(title) - 1
        while lo <= hi:
            mid = (lo + hi) // 2
            candidate = title[:mid].rstrip() + suffix
            if fits(bounds(candidate)):
                shortened = candidate
                lo = mid + 1
            else:
                hi = mid - 1
        title = shortened
        bbox = bounds(title)

    x, y, right, bottom = bbox
    draw.text(
        ((width - (right - x)) // 2 - x, (height - (bottom - y)) // 2 - y),
        title,
        fill=(245, 240, 220),
        font=font,
    )


def compose_book_spread(
    panel_paths: list[Path],
    out_dir: Path,
    gutter: int = GUTTER_PX,
) -> list[Path]:
    """Arrange panels as 2-up spreads. Returns list of spread PNG paths."""
    images = _load_images(panel_paths)
    spread_paths: list[Path] = []
    out_dir.mkdir(parents=True, exist_ok=True)
    for i in range(0, len(images), 2):
        left = images[i]
        right = images[i + 1] if i + 1 < len(images) else None
        h = left.height if right is None else max(left.height, right.height)
        w = left.width + (gutter + right.width if right else 0)
        canvas = Image.new("RGB", (w, h), PAGE_BG)
        canvas.paste(left, (0, (h - left.height) // 2))
        if right is not None:
            canvas.paste(right, (left.width + gutter, (h - right.height) // 2))
        p = out_dir / f"spread_{i//2:02d}.png"
        canvas.save(p, optimize=True)
        spread_paths.append(p)
    return spread_paths
