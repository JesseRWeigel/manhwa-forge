"""All webtoon entry points enforce the same canvas budget without a GPU."""

from io import BytesIO

import pytest
from click.testing import CliRunner
from PIL import Image

from manhwa_forge import cli, pipeline, web
from manhwa_forge.models import ChapterScript, PanelBeat
from manhwa_forge.render import ErnieClient


@pytest.fixture
def oversized_chapter(monkeypatch):
    script = ChapterScript(
        title="Synthetic", synopsis="Synthetic", style="ink",
        panels=[PanelBeat(idx=i, description="Fixture") for i in range(2)],
    )
    # Only ~2,000 input pixels, but the layout scales the narrow panel
    # to 1,024 pixels wide: the resulting canvas exceeds a billion pixels.
    payloads = []
    for size in ((1, 1024), (1024, 1)):
        with BytesIO() as buffer:
            Image.new("RGB", size).save(buffer, format="PNG")
            payloads.append(buffer.getvalue())

    original_new = Image.new

    def limited_new(mode, size, *args, **kwargs):
        assert size[0] * size[1] <= 100_000_000, "Oversized canvas allocated"
        return original_new(mode, size, *args, **kwargs)

    monkeypatch.setattr(Image, "new", limited_new)
    monkeypatch.setattr(ErnieClient, "health", lambda *_: {})
    monkeypatch.setattr(
        ErnieClient, "generate",
        lambda *_args, seed, **_kwargs: payloads[seed - 42],
    )
    monkeypatch.setattr(pipeline, "generate_script", lambda *args: script)
    monkeypatch.setattr(web, "generate_script", lambda *args: script)
    return script


@pytest.mark.parametrize("command", ["generate", "render-script"])
def test_cli_render_rejects_oversized_canvas(tmp_path, oversized_chapter, command):
    out = tmp_path / "chapter"
    out.mkdir()
    prior = out / "chapter.png"
    prior.write_bytes(b"previous chapter")
    if command == "generate":
        args = ["generate", "--idea", "Synthetic", "--panels", "2"]
    else:
        script = tmp_path / "script.json"
        script.write_text(oversized_chapter.model_dump_json())
        args = ["render-script", "--script", str(script)]
    result = CliRunner().invoke(cli.cli, [*args, "--out", str(out)])
    assert result.exit_code == 1
    assert "over the 100,000,000-pixel limit" in result.output
    assert prior.read_bytes() == b"previous chapter"
    assert not (out / "manifest.json").exists()
    assert not list(out.glob(".*-*"))


def test_web_job_rejects_oversized_canvas(tmp_path, oversized_chapter):
    app = web.create_app(tmp_path)
    job = web.Job("synthetic-budget", "Synthetic", 2, None)
    app.extensions["manhwa_jobs"][job.id] = job
    web._run_job(job, tmp_path)
    assert job.status == "error"
    assert "over the 100,000,000-pixel limit" in job.error
    assert not (tmp_path / job.id / "chapter.png").exists()
    response = app.test_client().get(f"/api/stream/{job.id}")
    assert b"event: error" in response.data
    assert b"event: done" not in response.data
