"""Offline checks for chapter export with deterministic, tiny panel images."""

from pathlib import Path

import pytest
from PIL import Image

from manhwa_forge.layout import PAGE_BG, compose_webtoon


def test_webtoon_downscales_a_thin_panel_without_discarding_it(tmp_path):
    panel = tmp_path / "thin.png"
    Image.new("RGB", (32, 1), (255, 0, 0)).save(panel)
    result = compose_webtoon(
        [panel], tmp_path / "chapter.png", gutter=2, max_width=4
    )
    with Image.open(result) as chapter:
        assert chapter.size == (4, 5)
        assert chapter.getpixel((0, 2)) == (255, 0, 0)
        assert chapter.getpixel((0, 1)) == PAGE_BG
        assert chapter.getpixel((0, 3)) == PAGE_BG


def test_webtoon_keeps_proportional_height_and_panel_order(tmp_path):
    first, second = tmp_path / "red.png", tmp_path / "blue.png"
    Image.new("RGB", (8, 4), (255, 0, 0)).save(first)
    Image.new("RGB", (2, 3), (0, 0, 255)).save(second)
    result = compose_webtoon(
        [first, second], tmp_path / "chapter.png", gutter=1, max_width=4
    )
    with Image.open(result) as chapter:
        assert chapter.size == (4, 11)
        assert chapter.getpixel((0, 1)) == (255, 0, 0)
        assert chapter.getpixel((0, 3)) == PAGE_BG
        assert chapter.getpixel((0, 4)) == (0, 0, 255)


def test_webtoon_releases_decoded_panels_before_opening_next(tmp_path, monkeypatch):
    paths = []
    for i in range(4):
        path = tmp_path / f"panel-{i}.png"
        Image.new("RGB", (8 - i, 3 + i), (10 * i, 0, 0)).save(path)
        paths.append(path)

    converted = []
    resized = []
    convert = Image.Image.convert
    resize = Image.Image.resize

    def assert_closed(images):
        for image in images:
            try:
                image.getpixel((0, 0))
            except ValueError as error:
                assert "closed" in str(error).lower()
            else:
                raise AssertionError("a prior panel is still decoded")

    def track_convert(self, *args, **kwargs):
        assert_closed(converted)
        assert_closed(resized)
        image = convert(self, *args, **kwargs)
        converted.append(image)
        return image

    def track_resize(self, *args, **kwargs):
        image = resize(self, *args, **kwargs)
        resized.append(image)
        return image

    monkeypatch.setattr(Image.Image, "convert", track_convert)
    monkeypatch.setattr(Image.Image, "resize", track_resize)
    result = compose_webtoon(paths, tmp_path / "chapter.png", gutter=1, max_width=4)
    assert len(converted) == len(resized) == 4
    assert_closed(converted)
    assert_closed(resized)
    with Image.open(result) as chapter:
        assert chapter.size == (4, 15)


def test_webtoon_failed_encode_does_not_replace_existing_chapter(tmp_path, monkeypatch):
    panel = tmp_path / "panel.png"
    output = tmp_path / "chapter.png"
    Image.new("RGB", (8, 4), (255, 0, 0)).save(panel)
    compose_webtoon([panel], output)
    previous = output.read_bytes()
    failed_output = tmp_path / "new_chapter.png"

    def fail_after_start(_canvas, path, **_kwargs):
        Path(path).write_bytes(b"partial image")
        raise OSError("fictional interrupted encode")

    monkeypatch.setattr(Image.Image, "save", fail_after_start)
    for target in (output, failed_output):
        with pytest.raises(OSError, match="interrupted encode"):
            compose_webtoon([panel], target)
    assert output.read_bytes() == previous
    assert not failed_output.exists()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["chapter.png", "panel.png"]


@pytest.mark.parametrize("symlink", [False, True])
def test_webtoon_never_overwrites_an_input_panel(tmp_path, symlink):
    panel = tmp_path / "panel.png"
    Image.new("RGB", (8, 4), (255, 0, 0)).save(panel)
    previous = panel.read_bytes()
    output = panel
    if symlink:
        output = tmp_path / "chapter.png"
        # An input symlink to the requested output is particularly dangerous:
        # replacing the output changes the original panel behind the link.
        panel.rename(output)
        panel.symlink_to(output)

    with pytest.raises(ValueError, match="Output must not be one of the input panels"):
        compose_webtoon([panel], output)
    assert panel.read_bytes() == previous
    assert output.read_bytes() == previous
