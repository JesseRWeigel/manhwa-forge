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
