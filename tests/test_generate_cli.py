"""Exercise the generation command through Click without model services."""
import json
from pathlib import Path

from click.testing import CliRunner
from PIL import Image

from manhwa_forge import pipeline
from manhwa_forge.cli import cli
from manhwa_forge.models import ChapterScript, PanelBeat
from manhwa_forge.render import InvalidPanelImageError


def configure_generation(monkeypatch, *, fail_panel=False):
    script = ChapterScript(
        title="New Chapter", synopsis="A test story", style="test art",
        panels=[PanelBeat(idx=i, description=f"Scene {i}") for i in range(2)],
    )

    class Renderer:
        def health(self):
            return {}

        def generate_to_file(self, path, *, prompt, height, width, seed):
            if fail_panel and seed == 43:
                raise InvalidPanelImageError("Could not render test panel")
            Image.new("RGB", (25 + seed - 42, 30), "blue").save(path)

    monkeypatch.setattr(pipeline, "generate_script", lambda *args: script)
    monkeypatch.setattr(pipeline, "ErnieClient", Renderer)


def previous_export(output):
    files = {}
    for name in (
        "script.json", "manifest.json", "chapter.png",
        "panels/panel_00.png", "panels/panel_00.prompt.txt",
    ):
        file = output / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(f"prior {name}".encode())
        files[file] = file.read_bytes()
    return files


def run_generate(output):
    return CliRunner().invoke(cli, ["generate", "--idea", "test", "--panels", "2", "--out", str(output)])


def test_generate_preserves_previous_export_when_second_panel_fails(tmp_path, monkeypatch):
    output = tmp_path / "latest"
    prior = previous_export(output)
    configure_generation(monkeypatch, fail_panel=True)

    result = run_generate(output)

    assert result.exit_code == 1
    assert {file: file.read_bytes() for file in prior} == prior
    assert sorted(path for path in output.rglob("*") if path.is_file()) == sorted(prior)
    assert not list(output.glob(".generate-*"))


def test_generate_preserves_previous_export_when_composition_fails(tmp_path, monkeypatch):
    output = tmp_path / "latest"
    prior = previous_export(output)
    configure_generation(monkeypatch)

    def fail_composition(*args, **kwargs):
        raise OSError("test composition failure")

    monkeypatch.setattr(pipeline, "compose_webtoon", fail_composition)
    result = run_generate(output)

    assert result.exit_code == 1
    assert {file: file.read_bytes() for file in prior} == prior
    assert sorted(path for path in output.rglob("*") if path.is_file()) == sorted(prior)
    assert not list(output.glob(".generate-*"))


def test_generate_replaces_previous_export_and_keeps_public_manifest_paths(tmp_path, monkeypatch):
    output = tmp_path / "latest"
    prior = previous_export(output)
    configure_generation(monkeypatch)

    result = run_generate(output)

    assert result.exit_code == 0, repr(result.exception)
    assert all(file.read_bytes() != old for file, old in prior.items())
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["script"]["title"] == "New Chapter"
    assert Path(manifest["final_chapter_path"]) == output / "chapter.png"
    assert [Path(path) for path in manifest["image_paths"]] == [
        output / "panels" / f"panel_{i:02}.png" for i in range(2)
    ]
    for path in [*manifest["image_paths"], manifest["final_chapter_path"]]:
        with Image.open(path) as image:
            image.verify()
    assert (output / "panels/panel_01.prompt.txt").is_file()
    assert not list(output.glob(".generate-*"))


def test_generate_checks_all_destination_types_before_replacing_any_artifacts(tmp_path, monkeypatch):
    output = tmp_path / "latest"
    prior = previous_export(output)
    collision = output / "panels/panel_01.prompt.txt"
    collision.mkdir()
    configure_generation(monkeypatch)

    result = run_generate(output)

    assert result.exit_code == 1
    assert isinstance(result.exception, IsADirectoryError)
    assert str(collision) in str(result.exception)
    assert collision.is_dir()
    assert {file: file.read_bytes() for file in prior} == prior
    assert not list(output.glob(".generate-*"))
