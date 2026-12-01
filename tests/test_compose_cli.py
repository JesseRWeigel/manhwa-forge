"""Re-export saved panels without invoking either model provider."""

from click.testing import CliRunner
from PIL import Image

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
