"""The saved-script CLI must not read arbitrary-size transfers from disk."""
import json

import pytest
from click.testing import CliRunner
from PIL import Image

from manhwa_forge import cli


@pytest.mark.parametrize("command", ["compose", "render-script"])
@pytest.mark.parametrize("padding", [0, 1])
def test_saved_script_byte_budget(tmp_path, monkeypatch, command, padding):
    script = tmp_path / "script.json"
    payload = json.dumps({
        "title": "Fixture", "synopsis": "", "style": "",
        "panels": [{"idx": 0, "description": "A panel"}],
    }).encode()
    monkeypatch.setattr(cli, "MAX_SAVED_SCRIPT_BYTES", len(payload))
    script.write_bytes(payload + b" " * padding)
    panels = tmp_path / "panels"
    panels.mkdir()
    Image.new("RGB", (8, 8)).save(panels / "panel_00.png")
    output = tmp_path / "chapter.png"
    Image.new("RGB", (4, 4)).save(output)
    previous = output.read_bytes()
    calls = []
    class Renderer:
        def __init__(self):
            calls.append("initialized")
        def health(self):
            return {}
        def generate_to_file(self, path, **kwargs):
            Image.new("RGB", (8, 8)).save(path)
    monkeypatch.setattr(cli, "ErnieClient", Renderer)
    args = [command, "--script", str(script), "--out",
            str(output if command == "compose" else tmp_path)]
    result = CliRunner().invoke(cli.cli, args)
    if padding:
        assert result.exit_code == 1, result.output
        assert "byte limit" in result.output
        assert calls == []
        assert output.read_bytes() == previous
    else:
        assert result.exit_code == 0, result.output
        assert output.read_bytes() != previous


@pytest.mark.parametrize("command", ["compose", "render-script"])
def test_recheck_reads_at_most_original_length_plus_one(tmp_path, monkeypatch, command):
    script = tmp_path / "script.json"
    payload = json.dumps({
        "title": "Fixture", "synopsis": "", "style": "",
        "panels": [{"idx": 0, "description": "A panel"}],
    }).encode()
    script.write_bytes(payload)
    panels = tmp_path / "panels"
    panels.mkdir()
    Image.new("RGB", (8, 8)).save(panels / "panel_00.png")
    output = tmp_path / "chapter.png"
    Image.new("RGB", (4, 4)).save(output)
    previous = output.read_bytes()
    original_save = Image.Image.save
    def edit_after_save(image, path, *args, **kwargs):
        result = original_save(image, path, *args, **kwargs)
        script.write_bytes(payload + b" " * 512)
        return result
    monkeypatch.setattr(Image.Image, "save", edit_after_save)
    original_open = type(script).open
    reads = []
    class Spy:
        def __init__(self, inner):
            self.inner = inner
        def __enter__(self):
            self.inner.__enter__()
            return self
        def __exit__(self, *args):
            return self.inner.__exit__(*args)
        def read(self, size=-1):
            reads.append(size)
            return self.inner.read(size)
    def spy_open(path, mode="r", *args, **kwargs):
        stream = original_open(path, mode, *args, **kwargs)
        return Spy(stream) if path == script and mode == "rb" else stream
    monkeypatch.setattr(type(script), "open", spy_open)
    class Renderer:
        def health(self):
            return {}
        def generate_to_file(self, path, **kwargs):
            Image.new("RGB", (8, 8)).save(path)
    monkeypatch.setattr(cli, "ErnieClient", Renderer)
    result = CliRunner().invoke(cli.cli, [command, "--script", str(script), "--out",
        str(output if command == "compose" else tmp_path)])
    assert result.exit_code == 1, result.output
    assert "Saved script changed" in result.output
    assert reads[-1] == len(payload) + 1
    assert output.read_bytes() == previous
