"""Exercise the generation command through Click without model services."""
import json
from pathlib import Path

import pytest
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



@pytest.mark.parametrize("name", ["script.json", "chapter.png", "manifest.json"])
def test_generate_detects_fixed_collision_before_provider_setup(tmp_path, monkeypatch, name):
    output = tmp_path / "latest"
    collision = output / name
    collision.mkdir(parents=True)
    prior = output / "keep.txt"
    prior.write_bytes(b"previous export")
    calls = []
    monkeypatch.setattr(pipeline, "ErnieClient", lambda: calls.append("renderer"))
    monkeypatch.setattr(pipeline, "generate_script", lambda *args: calls.append("story"))

    result = run_generate(output)

    assert not calls
    assert result.exit_code == 1
    assert isinstance(result.exception, IsADirectoryError)
    assert str(collision) in str(result.exception)
    assert collision.is_dir()
    assert prior.read_bytes() == b"previous export"
    assert not list(output.glob(".generate-*"))


@pytest.mark.parametrize("name", ["panel_01.png", "panel_01.prompt.txt"])
def test_generate_detects_panel_collision_before_first_render(tmp_path, monkeypatch, name):
    output = tmp_path / "latest"
    prior = previous_export(output)
    collision = output / "panels" / name
    collision.mkdir()
    configure_generation(monkeypatch)
    renderer = pipeline.ErnieClient
    calls = []

    def tracked_renderer():
        client = renderer()
        generate = client.generate_to_file

        def track(*args, **kwargs):
            calls.append(kwargs["seed"])
            return generate(*args, **kwargs)

        client.generate_to_file = track
        return client

    monkeypatch.setattr(pipeline, "ErnieClient", tracked_renderer)
    result = run_generate(output)

    assert not calls
    assert result.exit_code == 1
    assert isinstance(result.exception, IsADirectoryError)
    assert str(collision) in str(result.exception)
    assert collision.is_dir()
    assert {file: file.read_bytes() for file in prior} == prior
    assert not list(output.glob(".generate-*"))


def test_generate_rechecks_destinations_after_rendering(tmp_path, monkeypatch):
    output = tmp_path / "latest"
    prior = previous_export(output)
    configure_generation(monkeypatch)
    collision = output / "panels" / "panel_01.prompt.txt"
    compose = pipeline.compose_webtoon

    def make_late_collision(*args, **kwargs):
        composed = compose(*args, **kwargs)
        collision.mkdir()
        return composed

    monkeypatch.setattr(pipeline, "compose_webtoon", make_late_collision)
    result = run_generate(output)

    assert result.exit_code == 1
    assert isinstance(result.exception, IsADirectoryError)
    assert str(collision) in str(result.exception)
    assert {file: file.read_bytes() for file in prior} == prior
    assert not list(output.glob(".generate-*"))


def test_generate_cli_rejects_truncated_story_before_render_or_export_change(tmp_path, monkeypatch):
    from manhwa_forge import story

    output = tmp_path / "latest"
    prior = previous_export(output)
    calls = []

    class FakeStoryClient:
        def complete(self, system, user):
            calls.append("story")
            return json.dumps({
                "title": "Truncated chapter", "synopsis": "A test story",
                "panels": [{"description": "First scene"}],
            })

    class RendererMustNotBeCalled:
        def health(self):
            return {}

        def generate_to_file(self, *args, **kwargs):
            calls.append("render")
            raise AssertionError("A truncated chapter should never reach image generation")

    monkeypatch.setattr(story, "get_default_client", FakeStoryClient)
    monkeypatch.setattr(pipeline, "ErnieClient", RendererMustNotBeCalled)

    result = CliRunner().invoke(cli, ["generate", "--idea", "test", "--panels", "30", "--out", str(output)])

    assert calls == ["story"]
    assert result.exit_code == 1
    assert isinstance(result.exception, ValueError)
    assert "returned 1 panels; requested 30, minimum 28" in str(result.exception)
    assert {file: file.read_bytes() for file in prior} == prior
    assert sorted(path for path in output.rglob("*") if path.is_file()) == sorted(prior)
    assert not list(output.glob(".generate-*"))


@pytest.mark.parametrize("idea,panels", [("valid", 0), ("valid", -1), ("   ", 2)])
def test_generate_rejects_empty_request_before_provider_or_output(tmp_path, monkeypatch, idea, panels):
    output = tmp_path / "new-output"
    calls = []
    monkeypatch.setattr(pipeline, "ErnieClient", lambda: calls.append("renderer"))
    result = CliRunner().invoke(cli, [
        "generate", "--idea", idea, "--panels", str(panels), "--out", str(output),
    ])
    assert not calls
    assert result.exit_code == 2, result.output
    assert "Invalid value" in result.output
    assert not output.exists()


@pytest.mark.parametrize("late", [False, True])
def test_generate_preserves_other_chapter_when_panel_directory_is_linked(tmp_path, monkeypatch, late):
    output = tmp_path / "latest"
    prior = previous_export(output)
    other = tmp_path / "other-chapter"
    other_prior = previous_export(other)
    panels = output / "panels"
    saved_panels = output / "original-panels"
    original_compose = pipeline.compose_webtoon
    configure_generation(monkeypatch)
    calls = []
    renderer = pipeline.ErnieClient
    def track():
        calls.append("renderer")
        return renderer()
    monkeypatch.setattr(pipeline, "ErnieClient", track)

    def redirect():
        panels.rename(saved_panels)
        try:
            panels.symlink_to(other / "panels", target_is_directory=True)
        except OSError:
            pytest.skip("Local filesystem does not allow symlinks")

    if late:
        def redirect_after_composition(*args, **kwargs):
            result = original_compose(*args, **kwargs)
            redirect()
            return result
        monkeypatch.setattr(pipeline, "compose_webtoon", redirect_after_composition)
    else:
        redirect()
    result = run_generate(output)

    assert result.exit_code == 1
    assert "panels must not be a symbolic link" in result.output
    assert calls == (["renderer"] if late else [])
    assert {file: file.read_bytes() for file in other_prior} == other_prior
    for file, data in prior.items():
        preserved = saved_panels / file.name if file.parent == panels else file
        assert preserved.read_bytes() == data
    assert not list(output.glob(".generate-*"))
