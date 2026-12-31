"""Keep bounded local story responses from exhausting memory."""
import json

import pytest
import requests
from click.testing import CliRunner

from manhwa_forge import story, pipeline
from manhwa_forge.cli import cli


class Reply:
    def __init__(self, chunks):
        self.chunks = chunks
        self.read = 0
        self.closed = False

    def raise_for_status(self):
        pass

    def json(self):
        return json.loads(b"".join(self.chunks))

    def iter_content(self, chunk_size):
        for chunk in self.chunks:
            self.read += 1
            yield chunk

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.closed = True


def test_story_response_stops_at_budget(monkeypatch):
    monkeypatch.setattr(story, "MAX_STORY_RESPONSE_BYTES", 10, raising=False)
    reply = Reply([b"123456", b"789012", b"not read"])
    monkeypatch.setattr(requests, "post", lambda *_a, **_kw: reply)
    with pytest.raises(ValueError, match="byte limit"):
        story.OllamaClient().complete("system", "user")
    assert reply.read == 2 and reply.closed


def test_story_response_at_exact_budget_preserves_unicode_and_options(monkeypatch):
    content = "雪"
    body = json.dumps({"message": {"content": content}}, ensure_ascii=False).encode()
    monkeypatch.setattr(story, "MAX_STORY_RESPONSE_BYTES", len(body), raising=False)
    reply = Reply([body[:4], b"", body[4:]])
    def post(*_a, **kwargs):
        assert kwargs.get("stream") is True
        assert kwargs["json"]["stream"] is False  # Ollama still returns one JSON object
        assert kwargs["json"]["keep_alive"] == 0
        assert kwargs["json"]["options"]["num_predict"] == 8192
        return reply
    monkeypatch.setattr(requests, "post", post)
    assert story.OllamaClient().complete("system", "user") == content
    assert reply.read == 3 and reply.closed


def test_generate_cli_preserves_previous_chapter_on_oversized_story(tmp_path, monkeypatch):
    previous = tmp_path / "chapter.png"
    previous.write_bytes(b"previous chapter")
    monkeypatch.setattr(story, "get_default_client", story.OllamaClient)
    monkeypatch.setattr(story, "MAX_STORY_RESPONSE_BYTES", 10, raising=False)
    monkeypatch.setattr(pipeline, "wait_for_server", lambda *_a, **_kw: True)
    reply = Reply([b"123456", b"789012", b"not read"])
    monkeypatch.setattr(requests, "post", lambda *_a, **_kw: reply)
    result = CliRunner().invoke(cli, ["generate", "--idea", "fixture", "--panels", "1", "--out", str(tmp_path)])
    assert result.exit_code == 1
    assert "byte limit" in result.output
    assert reply.read == 2 and reply.closed
    assert previous.read_bytes() == b"previous chapter"
    assert not (tmp_path / "script.json").exists()
    assert not (tmp_path / "manifest.json").exists()
