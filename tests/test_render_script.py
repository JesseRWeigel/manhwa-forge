"""Exercise saved-script rendering via the CLI without calling a provider."""
from io import BytesIO
import json

import pytest
from click.testing import CliRunner
from PIL import Image

from manhwa_forge import cli
from manhwa_forge.render import ErnieClient


def invoke_render(tmp_path, ids):
    script = tmp_path / "script.json"
    script.write_text(json.dumps({
        "title": "Fixture",
        "synopsis": "A script.",
        "style": "ink",
        "panels": [{"idx": idx, "description": f"Panel {i}"} for i, idx in enumerate(ids)],
    }), encoding="utf-8")
    out = tmp_path / "new-render"
    result = CliRunner().invoke(cli.cli, ["render-script", "--script", str(script), "--out", str(out)])
    return result, out


@pytest.mark.parametrize(("ids", "error"), [
    ([], "Script must contain at least one panel"),
    ([4, 4], "Duplicate panel index: 4"),
])
def test_invalid_saved_script_cannot_start_rendering(tmp_path, monkeypatch, ids, error):
    def unavailable():
        pytest.fail("Invalid script must not initialize the renderer")

    monkeypatch.setattr(cli, "ErnieClient", unavailable)
    result, out = invoke_render(tmp_path, ids)

    assert result.exit_code == 1
    assert error in result.output
    assert not out.exists()


def test_unique_saved_panel_ids_keep_their_filenames_and_seeds(tmp_path, monkeypatch):
    rendered = []

    def generate(_client, _prompt, _height, _width, *, seed):
        rendered.append(seed)
        with BytesIO() as buffer:
            Image.new("RGB", (8, 8)).save(buffer, format="PNG")
            return buffer.getvalue()

    monkeypatch.setattr(ErnieClient, "health", lambda *_: {})
    monkeypatch.setattr(ErnieClient, "generate", generate)
    result, out = invoke_render(tmp_path, [4, 7])

    assert result.exit_code == 0, result.output
    assert rendered == [46, 49]
    assert sorted(path.name for path in (out / "panels").glob("*.png")) == ["panel_04.png", "panel_07.png"]
    assert (out / "chapter.png").is_file()


@pytest.mark.parametrize("payload", [
    b'{"title": "truncated"',
    b'{"title": "A chapter without the required fields"}',
    b'\xff\xff',
])
def test_unreadable_saved_script_reports_file_and_does_not_render(tmp_path, monkeypatch, payload):
    script = tmp_path / "broken.json"
    script.write_bytes(payload)
    out = tmp_path / "saved"
    out.mkdir()
    previous = out / "chapter.png"
    Image.new("RGB", (8, 4), "blue").save(previous)
    original = previous.read_bytes()

    def unavailable():
        pytest.fail("Invalid script must not initialize the renderer")

    monkeypatch.setattr(cli, "ErnieClient", unavailable)
    result = CliRunner().invoke(cli.cli, ["render-script", "--script", str(script), "--out", str(out)])

    assert result.exit_code == 1
    assert "Could not read saved script" in result.output
    assert script.name in result.output
    assert previous.read_bytes() == original
    assert not (out / "panels").exists()


def test_render_script_rejects_a_directory_as_script(tmp_path):
    out = tmp_path / "saved"
    result = CliRunner().invoke(cli.cli, ["render-script", "--script", str(tmp_path), "--out", str(out)])

    assert result.exit_code == 2
    assert "is a directory" in result.output
    assert not out.exists()


@pytest.mark.parametrize("payload", [b"", b'{"error":"generator overloaded"}', b"\x89PNG\r\n\x1a\n"])
def test_invalid_renderer_payload_preserves_existing_panel(tmp_path, monkeypatch, payload):
    out = tmp_path / "new-render"
    (out / "panels").mkdir(parents=True)
    panel = out / "panels" / "panel_04.png"
    chapter = out / "chapter.png"
    Image.new("RGB", (8, 8), "blue").save(panel)
    Image.new("RGB", (8, 8), "red").save(chapter)
    saved = (panel.read_bytes(), chapter.read_bytes())
    monkeypatch.setattr(ErnieClient, "health", lambda *_: {"ok": True})
    monkeypatch.setattr(ErnieClient, "generate", lambda *_args, **_kwargs: payload)

    result, _ = invoke_render(tmp_path, [4])
    assert result.exit_code == 1
    assert (panel.read_bytes(), chapter.read_bytes()) == saved
    assert "panel_04.png" in result.output
    assert "valid PNG" in result.output
    assert list((out / "panels").iterdir()) == [panel]


def test_later_renderer_timeout_preserves_entire_previous_chapter(tmp_path, monkeypatch):
    from requests import Timeout

    out = tmp_path / "new-render"
    panels = out / "panels"
    panels.mkdir(parents=True)
    previous = [panels / "panel_04.png", panels / "panel_07.png", out / "chapter.png"]
    for path in previous:
        Image.new("RGB", (8, 8), "blue").save(path)
    old_script = out / "script.json"
    old_script.write_text('{"title": "Old script"}', encoding="utf-8")
    metadata = [out / "manifest.json", panels / "panel_04.prompt.txt", panels / "panel_07.prompt.txt"]
    for path in metadata:
        path.write_bytes(b"previous metadata")
    saved = {path: path.read_bytes() for path in [*previous, old_script, *metadata]}
    attempted = []

    def generate(_client, _prompt, _height, _width, *, seed):
        attempted.append(seed)
        if seed == 49:
            raise Timeout("fixture timeout")
        with BytesIO() as buffer:
            Image.new("RGB", (8, 8), "red").save(buffer, format="PNG")
            return buffer.getvalue()

    monkeypatch.setattr(ErnieClient, "health", lambda *_: {})
    monkeypatch.setattr(ErnieClient, "generate", generate)
    result, _ = invoke_render(tmp_path, [4, 7])

    assert result.exit_code == 1
    assert attempted == [46, 49]
    assert {path: path.read_bytes() for path in saved} == saved
    assert "panel_07.png" in result.output
    assert "fixture timeout" in result.output
    assert sorted(out.iterdir()) == [out / "chapter.png", out / "manifest.json", panels, old_script]


@pytest.mark.parametrize("existing", ["missing", "stale", "symlink"])
def test_render_script_outputs_a_recomposable_chapter(tmp_path, monkeypatch, existing):
    out = tmp_path / "new-render"
    if existing != "missing":
        out.mkdir()
    if existing == "symlink":
        try:
            (out / "script.json").symlink_to(tmp_path / "script.json")
        except OSError:
            pytest.skip("Local filesystem does not allow symlinks")
    elif existing == "stale":
        (out / "script.json").write_text('{"title": "Old draft"}', encoding="utf-8")

    def generate(_client, _prompt, _height, _width, *, seed):
        with BytesIO() as buffer:
            Image.new("RGB", (8, 8), "red" if seed == 49 else "blue").save(buffer, format="PNG")
            return buffer.getvalue()

    monkeypatch.setattr(ErnieClient, "health", lambda *_: {})
    monkeypatch.setattr(ErnieClient, "generate", generate)
    result, _ = invoke_render(tmp_path, [7, 4])
    assert result.exit_code == 0, result.output

    def unavailable():
        pytest.fail("Saved-panel composition must not initialize the renderer")

    monkeypatch.setattr(cli, "ErnieClient", unavailable)
    recovered = out / "recovered.png"
    composed = CliRunner().invoke(
        cli.cli,
        ["compose", "--script", str(out / "script.json"), "--out", str(recovered)],
    )
    assert composed.exit_code == 0, composed.output
    assert not (out / "script.json").is_symlink()
    assert (out / "script.json").read_bytes() == (tmp_path / "script.json").read_bytes()
    with Image.open(out / "chapter.png") as original, Image.open(recovered) as rebuilt:
        assert rebuilt.size == original.size
        assert rebuilt.tobytes() == original.tobytes()



def test_render_script_rejects_script_destination_directory_before_rendering(tmp_path, monkeypatch):
    out = tmp_path / "new-render"
    (out / "script.json").mkdir(parents=True)
    previous = out / "chapter.png"
    previous.write_bytes(b"previous chapter")

    def unavailable():
        pytest.fail("Incompatible output must not initialize the renderer")

    monkeypatch.setattr(cli, "ErnieClient", unavailable)
    result, _ = invoke_render(tmp_path, [4])

    assert result.exit_code == 1, result.output
    assert "script.json is a directory" in result.output
    assert previous.read_bytes() == b"previous chapter"
    assert not (out / "panels").exists()


@pytest.mark.parametrize(
    ("collision", "expected"),
    [
        ("chapter.png", "chapter.png is a directory"),
        ("panels/panel_07.png", "panel_07.png is a directory"),
        ("panels", "panels is not a directory"),
        ("manifest.json", "manifest.json is a directory"),
        ("panels/panel_07.prompt.txt", "panel_07.prompt.txt is a directory"),
    ],
)
def test_render_script_rejects_output_collisions_before_rendering(
    tmp_path, monkeypatch, collision, expected
):
    out = tmp_path / "new-render"
    out.mkdir()
    blocker = out / collision
    if collision == "panels":
        blocker.write_bytes(b"not a directory")
        previous = out / "chapter.png"
    else:
        blocker.mkdir(parents=True)
        previous = out / "panels" / "panel_04.png"
        previous.parent.mkdir(exist_ok=True)
    previous.write_bytes(b"previous output")

    def unavailable():
        pytest.fail("Incompatible output must not initialize the renderer")

    monkeypatch.setattr(cli, "ErnieClient", unavailable)
    result, _ = invoke_render(tmp_path, [4, 7])

    assert result.exit_code == 1, result.output
    assert expected in result.output
    assert previous.read_bytes() == b"previous output"


@pytest.mark.parametrize("collision", [
    "chapter.png", "panels/panel_07.png", "script.json",
    "manifest.json", "panels/panel_07.prompt.txt",
])
def test_render_script_rechecks_destinations_before_publishing(tmp_path, monkeypatch, collision):
    out = tmp_path / "new-render"
    panels = out / "panels"
    panels.mkdir(parents=True)
    previous = panels / "panel_04.png"
    Image.new("RGB", (8, 8), "blue").save(previous)
    blocker = out / collision
    artifacts = [previous, panels / "panel_04.prompt.txt",
                 panels / "panel_07.png", panels / "panel_07.prompt.txt",
                 out / "script.json", out / "chapter.png", out / "manifest.json"]
    for path in artifacts:
        if path != blocker and path != previous:
            path.write_bytes(b"previous artifact")
    saved = {path: path.read_bytes() for path in artifacts if path != blocker}

    def generate(_client, _prompt, _height, _width, *, seed):
        if seed == 49:
            blocker.mkdir()
        with BytesIO() as buffer:
            Image.new("RGB", (8, 8), "red").save(buffer, format="PNG")
            return buffer.getvalue()

    monkeypatch.setattr(ErnieClient, "health", lambda *_: {})
    monkeypatch.setattr(ErnieClient, "generate", generate)
    result, _ = invoke_render(tmp_path, [4, 7])

    assert result.exit_code == 1, result.output
    assert {path: path.read_bytes() for path in saved} == saved
    assert f"{blocker} is a directory" in result.output
    assert blocker.is_dir()
    assert not list(out.glob(".render-*"))


@pytest.mark.parametrize("edit", ["unchanged", "changed", "removed"])
def test_render_in_place_checks_that_the_local_script_is_still_current(tmp_path, monkeypatch, edit):
    out = tmp_path / "work"
    (out / "panels").mkdir(parents=True)
    script = out / "script.json"
    original = json.dumps({
        "title": "Original", "synopsis": "A test", "style": "ink",
        "panels": [{"idx": 4, "description": "Original panel"}],
    }).encode()
    script.write_bytes(original)
    edited = original.replace(b"Original", b"New")
    panel = out / "panels/panel_04.png"
    chapter = out / "chapter.png"
    for path in (panel, chapter):
        Image.new("RGB", (8, 8), "blue").save(path)
    prior = {path: path.read_bytes() for path in (panel, chapter)}

    def generate(*args, **kwargs):
        if edit == "changed":
            script.write_bytes(edited)
        elif edit == "removed":
            script.unlink()
        with BytesIO() as buffer:
            Image.new("RGB", (8, 8), "red").save(buffer, format="PNG")
            return buffer.getvalue()

    monkeypatch.setattr(ErnieClient, "health", lambda *_: {})
    monkeypatch.setattr(ErnieClient, "generate", generate)
    result = CliRunner().invoke(cli.cli, ["render-script", "--script", str(script), "--out", str(out)])

    if edit == "unchanged":
        assert result.exit_code == 0, result.output
        assert all(path.read_bytes() != data for path, data in prior.items())
        assert script.read_bytes() == original
    else:
        assert result.exit_code == 1, result.output
        assert "Saved script changed during rendering" in result.output
        assert {path: path.read_bytes() for path in prior} == prior
        if edit == "changed":
            assert script.read_bytes() == edited
        else:
            assert not script.exists()
    assert not list(out.glob(".render-*"))

def test_render_script_metadata_tracks_actual_render_and_rerender(tmp_path, monkeypatch):
    from manhwa_forge.models import ChapterManifest
    from manhwa_forge.prompts import build_panel_prompt

    requests = []

    def generate(_client, prompt, _height, _width, *, seed):
        requests.append((prompt, seed))
        with BytesIO() as buffer:
            Image.new("RGB", (11, 9), (seed % 256, 0, 0)).save(buffer, format="PNG")
            return buffer.getvalue()

    monkeypatch.setattr(ErnieClient, "health", lambda *_: {})
    monkeypatch.setattr(ErnieClient, "generate", generate)
    result, out = invoke_render(tmp_path, [7, 4])
    assert result.exit_code == 0, result.output
    manifest_path = out / "manifest.json"
    panel_paths = [out / "panels" / f"panel_{idx:02d}.png" for idx in (7, 4)]

    def verify(seed):
        manifest = ChapterManifest.model_validate_json(manifest_path.read_text())
        assert (manifest.width, manifest.height, manifest.seed_base) == (11, 9, seed)
        assert manifest.image_paths == [str(path) for path in panel_paths]
        assert manifest.final_chapter_path == str(out / "chapter.png")
        assert manifest.script.model_dump() == cli._read_saved_script(out / "script.json")[0].model_dump()
        for path, beat, (prompt, called_seed) in zip(panel_paths, manifest.script.panels, requests):
            assert called_seed == seed + beat.idx
            assert path.with_suffix(".prompt.txt").read_text() == prompt
            assert prompt == build_panel_prompt(beat, manifest.script)
        return manifest

    old = verify(42)
    old_prompts = [path.with_suffix(".prompt.txt").read_bytes() for path in panel_paths]
    old_panels = [path.read_bytes() for path in panel_paths]
    data = json.loads((out / "script.json").read_text())
    data["style"] = "blue watercolor"
    data["panels"][0]["description"] = "A different scene"
    (out / "script.json").write_text(json.dumps(data), encoding="utf-8")
    requests.clear()
    stale = out / "panels" / "panel_99.png"
    stale.write_bytes(b"unrelated older panel")
    result = CliRunner().invoke(cli.cli, [
        "render-script", "--script", str(out / "script.json"), "--out", str(out), "--seed", "100",
    ])
    assert result.exit_code == 0, result.output
    revised = verify(100)
    assert revised.script != old.script
    assert [path.with_suffix(".prompt.txt").read_bytes() for path in panel_paths] != old_prompts
    assert [path.read_bytes() for path in panel_paths] != old_panels
    assert stale.read_bytes() == b"unrelated older panel"


@pytest.mark.parametrize("late", [False, True])
def test_render_preserves_other_chapter_when_panel_directory_is_linked(tmp_path, monkeypatch, late):
    out = tmp_path / "new-render"
    panels = out / "panels"
    panels.mkdir(parents=True)
    saved_panels = out / "original-panels"
    other_panels = tmp_path / "other-chapter" / "panels"
    other_panels.mkdir(parents=True)
    old = {}
    for path in (panels / "panel_04.png", other_panels / "panel_04.png",
                 out / "chapter.png", out / "manifest.json"):
        path.write_bytes(b"previous artifact")
        old[path] = path.read_bytes()
    calls = []

    def redirect():
        panels.rename(saved_panels)
        try:
            panels.symlink_to(other_panels, target_is_directory=True)
        except OSError:
            pytest.skip("Local filesystem does not allow symlinks")

    def generate(*args, **kwargs):
        calls.append(kwargs["seed"])
        if late:
            redirect()
        with BytesIO() as buffer:
            Image.new("RGB", (8, 8), "red").save(buffer, format="PNG")
            return buffer.getvalue()

    if not late:
        redirect()
    monkeypatch.setattr(ErnieClient, "health", lambda *_: {})
    monkeypatch.setattr(ErnieClient, "generate", generate)
    result, _ = invoke_render(tmp_path, [4])
    assert result.exit_code == 1, result.output
    assert "panels must not be a symbolic link" in result.output
    assert calls == ([46] if late else [])
    for file, data in old.items():
        preserved = saved_panels / file.name if file.parent == panels else file
        assert preserved.read_bytes() == data
    assert not list(out.glob(".render-*"))
