"""Exercise the story-provider boundary with synthetic chapter replies."""
import json

import pytest

from manhwa_forge.story import generate_script


class FakeStoryClient:
    def __init__(self, chapter):
        self.chapter = chapter

    def complete(self, system, user):
        return json.dumps(self.chapter)


@pytest.mark.parametrize("panel_fields", [{}, {"panels": None}, {"panels": []}, {"panels": {}}])
def test_invalid_panel_lists_fail_at_story_boundary(panel_fields):
    client = FakeStoryClient({"title": "Fixture", "synopsis": "A story.", **panel_fields})

    with pytest.raises(ValueError, match="Story provider returned no usable panel list"):
        generate_script("fixture", client=client)


def test_one_panel_is_accepted_and_renumbered_even_when_target_is_higher():
    client = FakeStoryClient({
        "title": "Fixture",
        "synopsis": "A story.",
        "panels": [{"idx": 9, "description": "A lantern turns on."}],
    })

    script = generate_script("fixture", n_panels=3, client=client)
    assert [(panel.idx, panel.description) for panel in script.panels] == [
        (0, "A lantern turns on."),
    ]


def test_empty_provider_reply_does_not_save_an_invalid_script(tmp_path, monkeypatch):
    from manhwa_forge import pipeline

    monkeypatch.setattr(pipeline, "wait_for_server", lambda *args, **kwargs: True)

    class RendererMustNotBeCalled:
        def generate_to_file(self, *args, **kwargs):
            pytest.fail("An empty script should not reach the renderer")

    client = FakeStoryClient({"title": "Fixture", "synopsis": "A story.", "panels": []})
    with pytest.raises(ValueError, match="Story provider returned no usable panel list"):
        pipeline.generate_chapter(
            "fixture", tmp_path, llm=client, ernie=RendererMustNotBeCalled(), verbose=False,
        )

    assert not (tmp_path / "script.json").exists()
    assert not (tmp_path / "chapter.png").exists()
    assert not (tmp_path / "manifest.json").exists()


def test_story_keeps_panels_within_the_prompt_allowance():
    client = FakeStoryClient({
        "title": "Fixture", "synopsis": "A story.",
        "panels": [{"description": str(index)} for index in range(8)],
    })

    script = generate_script("fixture", n_panels=6, client=client)
    assert len(script.panels) == 8


def test_oversized_story_stops_before_any_image_render_or_artifact_change(tmp_path, monkeypatch):
    from manhwa_forge import pipeline

    monkeypatch.setattr(pipeline, "wait_for_server", lambda *args, **kwargs: True)

    class RendererMustNotBeCalled:
        def generate_to_file(self, *args, **kwargs):
            pytest.fail("An oversized script should not reach the renderer")

    path = tmp_path / "script.json"
    path.write_text("previous script", encoding="utf-8")
    client = FakeStoryClient({
        "title": "Fixture", "synopsis": "A story.",
        "panels": [{"description": str(index)} for index in range(9)],
    })

    with pytest.raises(ValueError, match="returned 9 panels; requested 6, maximum 8"):
        pipeline.generate_chapter(
            "fixture", tmp_path, n_panels=6, llm=client,
            ernie=RendererMustNotBeCalled(), verbose=False,
        )

    assert path.read_text(encoding="utf-8") == "previous script"
    assert not (tmp_path / "chapter.png").exists()
    assert not list((tmp_path / "panels").iterdir())


@pytest.mark.parametrize("count", [1, 27])
def test_story_rejects_panel_counts_below_the_prompt_allowance(count):
    client = FakeStoryClient({
        "title": "Fixture",
        "synopsis": "A story.",
        "panels": [{"description": str(index)} for index in range(count)],
    })

    with pytest.raises(ValueError, match=rf"returned {count} panels; requested 30, minimum 28"):
        generate_script("fixture", n_panels=30, client=client)


@pytest.mark.parametrize(("target", "count"), [(1, 1), (2, 1), (30, 28), (30, 30), (30, 32)])
def test_story_accepts_valid_panel_counts_at_and_within_the_allowance(target, count):
    client = FakeStoryClient({
        "title": "Fixture",
        "synopsis": "A story.",
        "panels": [{"idx": 99, "description": str(index)} for index in range(count)],
    })

    script = generate_script("fixture", n_panels=target, client=client)
    assert [panel.idx for panel in script.panels] == list(range(count))


@pytest.mark.parametrize("idea,count", [("valid", 0), ("valid", -1), ("valid", 1.5), ("valid", True), ("  ", 2)])
def test_invalid_generation_requests_do_not_start_services_or_create_output(tmp_path, monkeypatch, idea, count):
    from manhwa_forge import story, pipeline

    def fail(*args, **kwargs):
        pytest.fail("Invalid input must not start a provider")

    monkeypatch.setattr(story, "get_default_client", fail)
    monkeypatch.setattr(pipeline, "ErnieClient", fail)
    with pytest.raises(ValueError, match="positive integer|nonempty"):
        story.generate_script(idea, n_panels=count)
    output = tmp_path / "new"
    with pytest.raises(ValueError, match="positive integer|nonempty"):
        pipeline.generate_chapter(idea, output, n_panels=count)
    assert not output.exists()
