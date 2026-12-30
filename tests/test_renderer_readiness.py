"""Synthetic health endpoint responses; no network or GPU."""
import pytest
import requests

from manhwa_forge import render


def response(status):
    result = requests.Response()
    result.status_code = status
    result.url = "http://localhost:7860/health"
    result._content = b'{"ok": true}'
    return result


@pytest.mark.parametrize("status", [502, 503, 504])
def test_renderer_waits_for_transient_http_readiness(monkeypatch, status):
    responses = iter([response(status), response(200)])
    monkeypatch.setattr(render.requests, "get", lambda *_a, **_kw: next(responses))
    monkeypatch.setattr(render.time, "sleep", lambda _: None)
    assert render.wait_for_server(render.ErnieClient(), timeout_s=10)


def test_renderer_does_not_retry_permanent_http_errors(monkeypatch):
    calls = []
    def get(*_a, **_kw):
        calls.append(1)
        return response(401)
    monkeypatch.setattr(render.requests, "get", get)
    with pytest.raises(requests.HTTPError):
        render.wait_for_server(render.ErnieClient(), timeout_s=10)
    assert calls == [1]


def test_renderer_stops_waiting_when_startup_deadline_passes(monkeypatch):
    ticks = [0.0]
    monkeypatch.setattr(render.time, "monotonic", lambda: ticks[0])
    monkeypatch.setattr(render.time, "time", lambda: ticks[0])
    monkeypatch.setattr(render.time, "sleep", lambda seconds: ticks.__setitem__(0, ticks[0] + seconds))
    calls = []
    def get(*_a, **_kw):
        calls.append(1)
        return response(503)
    monkeypatch.setattr(render.requests, "get", get)
    assert not render.wait_for_server(render.ErnieClient(), timeout_s=3)
    assert calls == [1, 1]
    assert ticks[0] == 3


def test_generate_cli_survives_renderer_startup(tmp_path, monkeypatch):
    from io import BytesIO
    from click.testing import CliRunner
    from PIL import Image
    from manhwa_forge import pipeline
    from manhwa_forge.cli import cli
    from manhwa_forge.models import ChapterScript, PanelBeat

    responses = iter([response(503), response(200)])
    monkeypatch.setattr(render.requests, "get", lambda *_a, **_kw: next(responses))
    monkeypatch.setattr(render.time, "sleep", lambda _: None)

    buffer = BytesIO()
    Image.new("RGB", (16, 16), "blue").save(buffer, format="PNG")
    monkeypatch.setattr(render.ErnieClient, "generate", lambda *_a, **_kw: buffer.getvalue())
    script = ChapterScript(title="Startup", synopsis="Synthetic", style="test",
                           panels=[PanelBeat(idx=0, description="First scene")])
    monkeypatch.setattr(pipeline, "generate_script", lambda *_a: script)
    result = CliRunner().invoke(cli, ["generate", "--idea", "test", "--panels", "1",
                                        "--out", str(tmp_path)])
    assert result.exit_code == 0, repr(result.exception)
    with Image.open(tmp_path / "chapter.png") as chapter:
        chapter.verify()
    assert (tmp_path / "manifest.json").is_file()
