"""Bound renderer responses before downloading or decoding them."""
from io import BytesIO

import pytest
from PIL import Image

from manhwa_forge import render


class ResponseFixture:
    def __init__(self, chunks):
        self.chunks = chunks
        self.read = 0
        self.closed = False

    @property
    def content(self):
        return b"".join(self.chunks)

    def raise_for_status(self):
        pass

    def iter_content(self, chunk_size):
        for chunk in self.chunks:
            self.read += 1
            yield chunk

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.closed = True


def test_renderer_stops_consuming_response_at_byte_budget(monkeypatch):
    monkeypatch.setattr(render, "MAX_PANEL_RESPONSE_BYTES", 10, raising=False)
    response = ResponseFixture([b"123456", b"789012", b"not read"])
    monkeypatch.setattr(render.requests, "post", lambda *_a, **_kw: response)
    with pytest.raises(render.InvalidPanelImageError, match="byte limit"):
        render.ErnieClient().generate("fixture", 16, 16)
    assert response.read == 2
    assert response.closed


def test_renderer_accepts_response_exactly_at_budget(monkeypatch):
    monkeypatch.setattr(render, "MAX_PANEL_RESPONSE_BYTES", 10, raising=False)
    response = ResponseFixture([b"123456", b"", b"7890"])
    def post(*_a, **kwargs):
        assert kwargs.get("stream") is True
        return response
    monkeypatch.setattr(render.requests, "post", post)
    assert render.ErnieClient().generate("fixture", 16, 16) == b"1234567890"
    assert response.closed


def test_panel_pixel_budget_checked_before_decode_and_existing_file_preserved(tmp_path, monkeypatch):
    monkeypatch.setattr(render, "MAX_PANEL_PIXELS", 255, raising=False)
    data = BytesIO()
    Image.new("RGB", (16, 16)).save(data, format="PNG")
    monkeypatch.setattr(render.ErnieClient, "generate", lambda *_a, **_kw: data.getvalue())
    panel = tmp_path / "panel.png"
    panel.write_bytes(b"existing panel")
    def must_not_decode(*_a, **_kw):
        pytest.fail("oversized panel must be rejected before decode")
    monkeypatch.setattr(Image.Image, "load", must_not_decode)
    with pytest.raises(render.InvalidPanelImageError, match="pixel limit"):
        render.ErnieClient().generate_to_file(panel, "fixture", 16, 16)
    assert panel.read_bytes() == b"existing panel"


def test_cli_render_script_respects_renderer_budget_and_preserves_output(tmp_path, monkeypatch):
    from click.testing import CliRunner
    from manhwa_forge.cli import cli
    from manhwa_forge.models import ChapterScript, PanelBeat

    script = ChapterScript(title="Budget", synopsis="Synthetic", style="test",
                           panels=[PanelBeat(idx=0, description="First scene")])
    script_path = tmp_path / "script.json"
    script_path.write_text(script.model_dump_json(), encoding="utf-8")
    out = tmp_path / "out"
    out.mkdir()
    chapter = out / "chapter.png"
    chapter.write_bytes(b"saved chapter")
    monkeypatch.setattr(render.ErnieClient, "health", lambda *_: {})
    monkeypatch.setattr(render, "MAX_PANEL_RESPONSE_BYTES", 10)
    response = ResponseFixture([b"123456", b"789012", b"not read"])
    monkeypatch.setattr(render.requests, "post", lambda *_a, **_kw: response)
    result = CliRunner().invoke(cli, ["render-script", "--script", str(script_path), "--out", str(out)])
    assert result.exit_code != 0
    assert "byte limit" in result.output
    assert response.read == 2 and response.closed
    assert chapter.read_bytes() == b"saved chapter"
    assert not (out / "manifest.json").exists()


def test_panel_exactly_at_pixel_budget_is_saved(tmp_path, monkeypatch):
    monkeypatch.setattr(render, "MAX_PANEL_PIXELS", 256)
    data = BytesIO()
    Image.new("RGB", (16, 16), "blue").save(data, format="PNG")
    response = ResponseFixture([data.getvalue()])
    monkeypatch.setattr(render.requests, "post", lambda *_a, **_kw: response)
    panel = tmp_path / "panel.png"
    assert render.ErnieClient().generate_to_file(panel, "fixture", 16, 16) == panel
    assert panel.read_bytes() == data.getvalue()
    assert response.closed


def test_cli_render_script_rejects_animated_renderer_panel(tmp_path, monkeypatch):
    from click.testing import CliRunner
    from manhwa_forge.cli import cli
    from manhwa_forge.models import ChapterScript, PanelBeat

    script = ChapterScript(title="Still panel", synopsis="Synthetic", style="test",
                           panels=[PanelBeat(idx=0, description="First scene"),
                                   PanelBeat(idx=1, description="Second scene")])
    script_path = tmp_path / "script.json"
    script_path.write_text(script.model_dump_json(), encoding="utf-8")
    out = tmp_path / "out"
    out.mkdir()
    chapter = out / "chapter.png"
    chapter.write_bytes(b"saved chapter")
    data = BytesIO()
    first = Image.new("RGB", (16, 16), "blue")
    second = Image.new("RGB", (16, 16), "red")
    first.save(data, format="PNG", save_all=True, append_images=[second],
               duration=100, loop=0)
    with Image.open(BytesIO(data.getvalue())) as animation:
        assert animation.n_frames == 2
    monkeypatch.setattr(render.ErnieClient, "health", lambda *_: {})
    responses = []
    def post(*_a, **_kw):
        response = ResponseFixture([data.getvalue()])
        responses.append(response)
        return response
    monkeypatch.setattr(render.requests, "post", post)

    result = CliRunner().invoke(cli, ["render-script", "--script", str(script_path), "--out", str(out)])

    assert result.exit_code == 1
    assert "still PNG" in result.output
    assert len(responses) == 1
    assert all(response.closed for response in responses)
    assert chapter.read_bytes() == b"saved chapter"
    assert not (out / "manifest.json").exists()
    assert not (out / "panels").exists()


def test_web_does_not_publish_animated_renderer_panel(tmp_path, monkeypatch):
    from manhwa_forge import web
    from manhwa_forge.models import ChapterScript, PanelBeat

    class InlineWorker:
        def __init__(self, *, target, **kwargs):
            self.target = target

        def start(self):
            self.target()

    script = ChapterScript(title="Still panel", synopsis="Synthetic", style="test",
                           panels=[PanelBeat(idx=0, description="First scene")])
    data = BytesIO()
    Image.new("RGB", (16, 16), "blue").save(
        data, format="PNG", save_all=True,
        append_images=[Image.new("RGB", (16, 16), "red")], duration=100, loop=0)
    response = ResponseFixture([data.getvalue()])
    monkeypatch.setattr(render.requests, "post", lambda *_a, **_kw: response)
    monkeypatch.setattr(web, "wait_for_server", lambda *_a, **_kw: True)
    monkeypatch.setattr(web, "generate_script", lambda *_a: script)
    monkeypatch.setattr(web.threading, "Thread", InlineWorker)
    app = web.create_app(tmp_path)
    client = app.test_client()

    result = client.post("/api/generate", json={"idea": "synthetic"})
    assert result.status_code == 200
    job_id = result.get_json()["job_id"]
    assert client.get(f"/api/jobs/{job_id}").get_json()["status"] == "error"
    stream = client.get(f"/api/stream/{job_id}").data
    assert b"event: panel" not in stream
    assert b"event: error" in stream
    assert b"still PNG" in stream
    assert client.get(f"/api/image/{job_id}/panels/panel_00.png").status_code == 404
    assert response.closed
