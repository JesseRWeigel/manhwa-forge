"""Re-export saved panels without invoking either model provider."""

from click.testing import CliRunner
from PIL import Image
import pytest

from manhwa_forge.cli import cli
from manhwa_forge.layout import GUTTER_PX


def test_compose_exports_existing_panels_in_argument_order(tmp_path):
    first, second = tmp_path / "panel_09.png", tmp_path / "panel_01.png"
    output = tmp_path / "export" / "chapter.png"
    Image.new("RGB", (80, 10), "red").save(first)
    Image.new("RGB", (80, 10), "blue").save(second)
    result = CliRunner().invoke(
        cli, ["compose", "--out", str(output), "--title", "Test", str(first), str(second)]
    )
    assert result.exit_code == 0, result.output
    with Image.open(output) as chapter:
        assert chapter.size == (80, 140 + 20 + 3 * GUTTER_PX)
        assert chapter.getpixel((0, 140 + GUTTER_PX)) == (255, 0, 0)
        assert chapter.getpixel((0, 150 + 2 * GUTTER_PX)) == (0, 0, 255)


def test_compose_refuses_to_overwrite_a_source_panel(tmp_path):
    panel = tmp_path / "panel.png"
    Image.new("RGB", (8, 4)).save(panel)
    source = panel.read_bytes()
    result = CliRunner().invoke(cli, ["compose", "--out", str(panel), str(panel)])
    assert result.exit_code == 1
    assert "Output must not be one of the input panels" in result.output
    assert panel.read_bytes() == source


def test_compose_reports_bad_input_and_preserves_existing_export(tmp_path):
    panel, output = tmp_path / "panel.png", tmp_path / "chapter.png"
    panel.write_text("not a PNG", encoding="utf-8")
    Image.new("RGB", (8, 4)).save(output)
    previous = output.read_bytes()
    result = CliRunner().invoke(cli, ["compose", "--out", str(output), str(panel)])
    assert result.exit_code == 1
    assert "Could not compose chapter" in result.output
    assert output.read_bytes() == previous


def _save_script_export_fixture(tmp_path, indices):
    import json

    script = tmp_path / "script.json"
    script.write_text(json.dumps({
        "title": "Saved chapter", "synopsis": "", "style": "",
        "panels": [{"idx": idx, "description": ""} for idx in indices],
    }), encoding="utf-8")
    panel_dir = tmp_path / "panels"
    panel_dir.mkdir()
    Image.new("RGB", (80, 10), "red").save(panel_dir / "panel_11.png")
    Image.new("RGB", (80, 10), "blue").save(panel_dir / "panel_02.png")
    Image.new("RGB", (80, 10), "green").save(panel_dir / "panel_99.png")
    return script


def test_compose_script_uses_saved_order_and_title_but_ignores_stale_panels(tmp_path):
    script = _save_script_export_fixture(tmp_path, [11, 2])
    output = tmp_path / "export.png"
    result = CliRunner().invoke(cli, ["compose", "--script", str(script), "--out", str(output)])
    assert result.exit_code == 0, result.output
    with Image.open(output) as chapter:
        assert chapter.size == (80, 140 + 20 + 3 * GUTTER_PX)
        assert chapter.getpixel((0, 140 + GUTTER_PX)) == (255, 0, 0)
        assert chapter.getpixel((0, 150 + 2 * GUTTER_PX)) == (0, 0, 255)


def test_compose_script_missing_panel_does_not_replace_previous_export(tmp_path):
    script = _save_script_export_fixture(tmp_path, [11, 5])
    output = tmp_path / "export.png"
    Image.new("RGB", (8, 4)).save(output)
    previous = output.read_bytes()
    result = CliRunner().invoke(cli, ["compose", "--script", str(script), "--out", str(output)])
    assert result.exit_code == 1, result.output
    assert "Missing saved panel 5" in result.output
    assert output.read_bytes() == previous


def test_compose_script_rejects_duplicate_indices_and_ambiguous_inputs(tmp_path):
    script = _save_script_export_fixture(tmp_path, [2, 2])
    output = tmp_path / "export.png"
    runner = CliRunner()
    args = ["compose", "--script", str(script), "--out", str(output)]
    duplicate = runner.invoke(cli, args)
    assert duplicate.exit_code == 1, duplicate.output
    assert "Duplicate panel index: 2" in duplicate.output
    ambiguous = runner.invoke(cli, [*args, str(tmp_path / "panels" / "panel_02.png")])
    assert ambiguous.exit_code == 2, ambiguous.output
    assert "either --script or panel paths" in ambiguous.output
    assert not output.exists()


def test_compose_blends_transparent_panels_over_the_page(tmp_path):
    rgba = tmp_path / "rgba.png"
    palette = tmp_path / "palette.png"
    output = tmp_path / "chapter.png"
    # A nonzero hidden RGB value should not bleed through a transparent pixel.
    with Image.new("RGBA", (4, 2), (255, 0, 0, 128)) as panel:
        panel.save(rgba)
    with Image.new("P", (8, 4)) as panel:
        panel.putpalette([0, 0, 255, 0, 255, 0] + [0] * (256 * 3 - 6))
        panel.putpixel((1, 0), 1)
        panel.save(palette, transparency=0)

    result = CliRunner().invoke(
        cli, ["compose", "--out", str(output), str(rgba), str(palette)]
    )

    assert result.exit_code == 0, result.output
    with Image.open(output) as chapter:
        assert chapter.mode == "RGB"
        assert chapter.getpixel((0, GUTTER_PX)) == (252, 123, 122)
        assert chapter.getpixel((0, 2 * GUTTER_PX + 4)) == (248, 247, 244)
        assert chapter.getpixel((1, 2 * GUTTER_PX + 4)) == (0, 255, 0)


def test_compose_honors_jpeg_orientation_for_pixels_and_layout(tmp_path):
    turned, ordinary = tmp_path / "turned.jpg", tmp_path / "ordinary.png"
    output = tmp_path / "chapter.png"
    # Encoded as a landscape panel; EXIF 6 displays it rotated clockwise.
    with Image.new("RGB", (32, 16), "red") as panel:
        panel.paste("blue", (16, 0, 32, 16))
        exif = panel.getexif()
        exif[274] = 6
        panel.save(turned, quality=100, subsampling=0, exif=exif)
    with Image.new("RGB", (24, 8), "green") as panel:
        panel.save(ordinary)

    result = CliRunner().invoke(
        cli, ["compose", "--out", str(output), str(turned), str(ordinary)]
    )

    assert result.exit_code == 0, result.output
    with Image.open(output) as chapter:
        assert chapter.size == (24, 48 + 8 + 3 * GUTTER_PX)
        r, _, b = chapter.getpixel((12, GUTTER_PX + 8))
        assert r > 240 and b < 15
        r, _, b = chapter.getpixel((12, GUTTER_PX + 40))
        assert b > 240 and r < 15
        assert chapter.getpixel((12, 2 * GUTTER_PX + 48)) == (0, 128, 0)


def test_compose_mirrors_jpeg_without_swapping_its_axes(tmp_path):
    mirrored = tmp_path / "mirrored.jpg"
    output = tmp_path / "chapter.png"
    with Image.new("RGB", (32, 16), "red") as panel:
        panel.paste("blue", (16, 0, 32, 16))
        exif = panel.getexif()
        exif[274] = 2
        panel.save(mirrored, quality=100, subsampling=0, exif=exif)

    result = CliRunner().invoke(cli, ["compose", "--out", str(output), str(mirrored)])

    assert result.exit_code == 0, result.output
    with Image.open(output) as chapter:
        assert chapter.size == (32, 16 + 2 * GUTTER_PX)
        r, _, b = chapter.getpixel((4, GUTTER_PX + 8))
        assert b > 240 and r < 15
        r, _, b = chapter.getpixel((27, GUTTER_PX + 8))
        assert r > 240 and b < 15


def test_compose_rejects_animated_panel_before_replacing_previous_export(tmp_path):
    animated = tmp_path / "panel.png"
    output = tmp_path / "chapter.png"
    with (
        Image.new("RGB", (8, 4), "red") as cover,
        Image.new("RGB", (8, 4), "blue") as first_frame,
        Image.new("RGB", (8, 4), "green") as second_frame,
    ):
        # The default image is only a poster, not either animation frame.
        cover.save(
            animated, save_all=True, append_images=[first_frame, second_frame],
            default_image=True, duration=100, loop=0,
        )
    with Image.open(animated) as panel:
        assert panel.is_animated and panel.n_frames == 3
    with Image.new("RGB", (8, 4), "purple") as previous:
        previous.save(output)
    previous_bytes = output.read_bytes()

    result = CliRunner().invoke(cli, ["compose", "--out", str(output), str(animated)])

    assert result.exit_code == 1, result.output
    assert "Animated or multi-frame panel" in result.output
    assert str(animated) in result.output
    assert "export one frame" in result.output
    assert output.read_bytes() == previous_bytes


def test_compose_refuses_oversized_layout_before_allocating_canvas(tmp_path, monkeypatch):
    # Each input is small, but matching widths would scale the second panel
    # from 1x40 pixels to 1600x64000 before adding the gutters.
    wide, thin = tmp_path / "wide.png", tmp_path / "thin.png"
    output = tmp_path / "chapter.png"
    with Image.new("RGB", (1600, 1), "red") as panel:
        panel.save(wide)
    with Image.new("RGB", (1, 40), "blue") as panel:
        panel.save(thin)
    with Image.new("RGB", (8, 4), "purple") as previous:
        previous.save(output)
    previous_bytes = output.read_bytes()
    original_new = Image.new

    def prevent_large_allocation(mode, size, *args, **kwargs):
        assert size[0] * size[1] <= 100_000_000, "oversized canvas allocated"
        return original_new(mode, size, *args, **kwargs)

    monkeypatch.setattr(Image, "new", prevent_large_allocation)
    runner = CliRunner()
    args = ["compose", "--out", str(output), str(wide), str(thin)]
    result = runner.invoke(cli, args)

    assert result.exit_code == 1
    assert "100,000,000-pixel limit" in result.output
    assert "102,593,600 pixels" in result.output
    assert "--max-width" in result.output
    assert output.read_bytes() == previous_bytes

    narrow = runner.invoke(cli, [*args, "--max-width", "80"])
    assert narrow.exit_code == 0, narrow.output
    with Image.open(output) as exported:
        assert exported.size == (80, 3321)


def test_compose_max_width_does_not_upscale_all_panels(tmp_path):
    panel, output = tmp_path / "panel.png", tmp_path / "chapter.png"
    with Image.new("RGB", (80, 10), "red") as source:
        source.save(panel)
    result = CliRunner().invoke(
        cli, ["compose", "--max-width", "160", "--out", str(output), str(panel)]
    )
    assert result.exit_code == 0, result.output
    with Image.open(output) as chapter:
        assert chapter.size == (80, 10 + 2 * GUTTER_PX)


@pytest.mark.parametrize(("content", "detail"), [
    (b'{"title":', "Invalid JSON"),
    (b'{"title":"Saved chapter","synopsis":"","style":"","panels":[{}]}', "panels.0.idx"),
    (b"\xff\xfe", "utf-8"),
])
def test_compose_explains_invalid_saved_script_without_touching_previous_export(
    tmp_path, content, detail,
):
    script = tmp_path / "script.json"
    script.write_bytes(content)
    output = tmp_path / "export.png"
    Image.new("RGB", (8, 4)).save(output)
    previous = output.read_bytes()

    result = CliRunner().invoke(cli, ["compose", "--script", str(script), "--out", str(output)])

    assert result.exit_code == 1
    assert f"Could not read saved script {script}" in result.output
    assert detail in result.output
    assert "Traceback" not in result.output
    assert output.read_bytes() == previous
    assert script.read_bytes() == content



@pytest.mark.parametrize(("width", "title"), [
    (420, "The Long Road to the Forgotten Village"),
    (96, "The Long Road to the Forgotten Village"),
    (420, "The Long Road\nto the Forgotten Village"),
])
def test_compose_keeps_visible_title_ink_inside_banner(tmp_path, width, title):
    from PIL import ImageChops

    panel, output = tmp_path / "panel.png", tmp_path / "chapter.png"
    Image.new("RGB", (480, 24), "red").save(panel)
    result = CliRunner().invoke(cli, [
        "compose", "--out", str(output), "--max-width", str(width), "--title", title, str(panel),
    ])

    assert result.exit_code == 0, result.output
    with Image.open(output) as chapter:
        assert chapter.width == width
        assert chapter.getpixel((0, 140 + GUTTER_PX)) == (255, 0, 0)
        banner = chapter.crop((0, 0, width, 140))
        letter_bounds = ImageChops.difference(banner, Image.new("RGB", banner.size, (30, 30, 36))).getbbox()
        assert letter_bounds is not None
        left, top, right, bottom = letter_bounds
        assert 4 <= left < right <= width - 4
        assert 12 <= top < bottom <= 128
        assert abs(left - (width - right)) <= 4


@pytest.mark.parametrize("replacement_kind", ["size change", "animation", "same-size replacement", "in-place edit"])
def test_compose_refuses_panel_replaced_after_sizing(tmp_path, monkeypatch, replacement_kind):
    panel, output = tmp_path / "panel.png", tmp_path / "chapter.png"
    with Image.new("RGB", (80, 10), "red") as source:
        source.save(panel)
    with Image.new("RGB", (8, 4), "purple") as previous:
        previous.save(output)
    previous_bytes = output.read_bytes()

    replacement = tmp_path / "replacement.png"
    if replacement_kind == "animation":
        with Image.new("RGB", (80, 10), "green") as a, Image.new("RGB", (80, 10), "blue") as b:
            a.save(replacement, save_all=True, append_images=[b], duration=100)
    else:
        size = (80, 50) if replacement_kind == "size change" else (80, 10)
        with Image.new("RGB", size, "blue") as source:
            source.save(replacement)

    original_new = Image.new
    replaced = False

    def replace_when_sizing_canvas(*args, **kwargs):
        nonlocal replaced
        if not replaced:
            if replacement_kind == "in-place edit":
                panel.write_bytes(replacement.read_bytes())
            else:
                replacement.replace(panel)
            replaced = True
        return original_new(*args, **kwargs)

    monkeypatch.setattr(Image, "new", replace_when_sizing_canvas)
    result = CliRunner().invoke(cli, ["compose", "--out", str(output), str(panel)])

    assert replaced, "fixture did not replace the panel during export"
    assert result.exit_code == 1, result.output
    assert "Panel changed while composing" in result.output
    assert str(panel) in result.output
    assert output.read_bytes() == previous_bytes


def test_compose_keeps_previous_export_when_panel_changes_during_decode(tmp_path, monkeypatch):
    panel, output = tmp_path / "panel.png", tmp_path / "chapter.png"
    replacement = tmp_path / "edited.png"
    for path, color in [(panel, "red"), (replacement, "blue"), (output, "purple")]:
        with Image.new("RGB", (80, 10), color) as image:
            image.save(path)
    previous_bytes = output.read_bytes()
    replacement_bytes = replacement.read_bytes()
    original_convert = Image.Image.convert
    edited = False

    def edit_after_decode(image, *args, **kwargs):
        nonlocal edited
        decoded = original_convert(image, *args, **kwargs)
        if image.format == "PNG" and not edited:
            panel.write_bytes(replacement_bytes)
            edited = True
        return decoded

    monkeypatch.setattr(Image.Image, "convert", edit_after_decode)
    result = CliRunner().invoke(cli, ["compose", "--out", str(output), str(panel)])
    assert edited
    assert result.exit_code == 1, result.output
    assert "Panel changed while composing" in result.output
    assert panel.read_bytes() == replacement_bytes
    assert output.read_bytes() == previous_bytes


def test_compose_refuses_to_replace_saved_script_with_chapter(tmp_path):
    script = _save_script_export_fixture(tmp_path, [11, 2])
    renamed = script.with_suffix('.png')
    script.rename(renamed)
    previous = renamed.read_bytes()
    result = CliRunner().invoke(cli, ['compose', '--script', str(renamed), '--out', str(renamed)])
    assert result.exit_code == 1, result.output
    assert 'Output must not be the saved script' in result.output
    assert renamed.read_bytes() == previous


@pytest.mark.parametrize("remove_script", [False, True])
def test_compose_preserves_previous_export_when_script_changes_during_encode(tmp_path, monkeypatch, remove_script):
    script = _save_script_export_fixture(tmp_path, [11, 2])
    output = tmp_path / 'export.png'
    Image.new('RGB', (8, 4), 'purple').save(output)
    previous = output.read_bytes()
    updated = script.read_text().replace('Saved chapter', 'Updated chapter')
    original_save = Image.Image.save

    def edit_script_after_encode(image, path, *args, **kwargs):
        result = original_save(image, path, *args, **kwargs)
        if remove_script:
            script.unlink()
        else:
            script.write_text(updated, encoding='utf-8')
        return result

    monkeypatch.setattr(Image.Image, 'save', edit_script_after_encode)
    result = CliRunner().invoke(cli, ['compose', '--script', str(script), '--out', str(output)])
    assert result.exit_code == 1, result.output
    assert 'Saved script changed while composing' in result.output
    assert output.read_bytes() == previous
    if remove_script:
        assert not script.exists()
    else:
        assert script.read_text() == updated
    assert not list(tmp_path.glob('.chapter-*'))


@pytest.mark.parametrize("change", ["replace", "in-place", "remove"])
@pytest.mark.parametrize("script_mode", [False, True])
def test_compose_keeps_previous_export_if_panel_changes_during_encode(
    tmp_path, monkeypatch, change, script_mode,
):
    script = _save_script_export_fixture(tmp_path, [11, 2])
    first = tmp_path / "panels/panel_11.png"
    second = tmp_path / "panels/panel_02.png"
    replacement = tmp_path / "replacement.png"
    output = tmp_path / "export.png"
    with Image.new("RGB", (80, 10), "green") as edited:
        edited.save(replacement)
    with Image.new("RGB", (8, 4), "purple") as previous:
        previous.save(output)
    previous_bytes = output.read_bytes()
    replacement_bytes = replacement.read_bytes()
    original_save = Image.Image.save

    def edit_panel_after_encode(image, path, *args, **kwargs):
        result = original_save(image, path, *args, **kwargs)
        if change == "replace":
            replacement.replace(first)
        elif change == "in-place":
            first.write_bytes(replacement_bytes)
        else:
            first.unlink()
        return result

    args = ["compose", "--out", str(output)]
    args += ["--script", str(script)] if script_mode else [str(first), str(second)]
    monkeypatch.setattr(Image.Image, "save", edit_panel_after_encode)
    result = CliRunner().invoke(cli, args)

    assert not first.exists() if change == "remove" else first.read_bytes() == replacement_bytes
    assert result.exit_code == 1, result.output
    assert "Panel changed while composing" in result.output
    assert str(first) in result.output
    assert output.read_bytes() == previous_bytes
    assert not list(tmp_path.glob(".chapter-*"))


def test_compose_checks_source_pixels_before_decode(tmp_path, monkeypatch):
    from manhwa_forge import layout

    panel = tmp_path / "panel.png"
    output = tmp_path / "chapter.png"
    Image.new("RGB", (16, 16), "blue").save(panel)
    output.write_bytes(b"previous chapter")
    monkeypatch.setattr(layout, "MAX_SOURCE_PANEL_PIXELS", 255, raising=False)
    converted = []
    original_convert = Image.Image.convert

    def track_convert(self, *args, **kwargs):
        converted.append(self.size)
        return original_convert(self, *args, **kwargs)

    monkeypatch.setattr(Image.Image, "convert", track_convert)
    result = CliRunner().invoke(
        cli, ["compose", "--max-width", "4", "--out", str(output), str(panel)]
    )
    assert result.exit_code == 1, result.output
    assert "source panel exceeds the 255-pixel limit" in result.output
    assert not converted
    assert output.read_bytes() == b"previous chapter"


def test_compose_accepts_panel_at_source_pixel_limit(tmp_path, monkeypatch):
    from manhwa_forge import layout

    panel = tmp_path / "panel.png"
    output = tmp_path / "chapter.png"
    Image.new("RGB", (16, 16), "blue").save(panel)
    monkeypatch.setattr(layout, "MAX_SOURCE_PANEL_PIXELS", 256, raising=False)
    result = CliRunner().invoke(
        cli, ["compose", "--max-width", "4", "--out", str(output), str(panel)]
    )
    assert result.exit_code == 0, result.output
    with Image.open(output) as page:
        assert page.size == (4, 4 + 2 * GUTTER_PX)
        assert page.getpixel((0, GUTTER_PX)) == (0, 0, 255)
