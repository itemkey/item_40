import io
from queue import Queue
from threading import Event

import pytest
import requests
from PIL import Image

from item40 import pinterest

PIN_URL = "https://www.pinterest.com/pin/123456789/"
IMAGE_URL = "https://i.pinimg.com/originals/example.png"


@pytest.mark.parametrize(("link", "expected"), [
    (" pinterest.com/pin/123456789/?share=1 ", PIN_URL),
    ("http://www.pinterest.co.uk/pin/a-photo--123456789/#share", PIN_URL),
    ("https://fr.pinterest.com/pin/123456789", PIN_URL),
    ("pin.it/AbC123/?share=1", "https://pin.it/AbC123"),
])
def test_normalizes_single_pin_links(link, expected):
    assert pinterest.pin_url(link) == expected


@pytest.mark.parametrize("link", [
    "https://pinterest.com/user/board/", "https://pinterest.com/pin/123456789/extra",
    "https://pinterest.com.example/pin/123456789", "https://user@pinterest.com/pin/123456789",
    "https://www.pinterest.com:123/pin/123456789", "https://pin.it/token/extra",
])
def test_rejects_non_pin_links(link):
    with pytest.raises(ValueError, match="Pinterest"):
        pinterest.pin_url(link)


@pytest.mark.parametrize(("target", "valid"), [
    ("https://www.pinterest.ru/pin/123456789/sent/?invite_code=example", True),
    ("https://example.com/pin/123456789/", False),
    ("https://www.pinterest.com/user/board/", False),
])
def test_short_link_only_follows_pinterest_redirects(monkeypatch, target, valid):
    short = "https://pin.it/AbC123"
    redirect = "https://api.pinterest.com/url_shortener/AbC123/redirect/"
    calls = []

    def get(url, *, allow_redirects, **kwargs):
        assert not allow_redirects
        calls.append(url)
        response = requests.Response()
        response.status_code = 308 if url == short else 302
        response.headers["Location"] = {short: redirect, redirect: target}[url]
        response._content_consumed = True
        return response

    monkeypatch.setattr(pinterest.requests, "get", get)
    if valid:
        assert pinterest.resolve_pin(short, Event()) == PIN_URL
    else:
        with pytest.raises(ValueError, match="Pinterest"):
            pinterest.resolve_pin(short, Event())
    assert calls == [short, redirect]


def test_downloads_original_image_without_installing_video_components(monkeypatch, tmp_path):
    data = {"id": "123456789", "title": "Image Pin", "images": {
        "736x": {"url": "https://i.pinimg.com/736x/example.png", "width": 736},
        "orig": {"url": IMAGE_URL, "width": 1000},
    }}
    monkeypatch.setattr(pinterest, "pin_data", lambda *args: data)

    def unexpected(*args):
        pytest.fail("Image downloads do not need video components")

    monkeypatch.setattr(pinterest, "ensure_media", unexpected)
    events = Queue()
    cancel = Event()
    pinterest.worker(tmp_path, PIN_URL, events, cancel)
    kind, values = list(events.queue)[-1]
    assert kind == "inspected"
    assert values["image"] == pinterest.ImagePin("Image Pin", IMAGE_URL)

    content = io.BytesIO()
    Image.new("RGB", (2, 2), "red").save(content, format="PNG")

    def get(url, *, allow_redirects, **kwargs):
        assert url == IMAGE_URL and not allow_redirects
        response = requests.Response()
        response.status_code = 200
        response.raw = io.BytesIO(content.getvalue())
        return response

    monkeypatch.setattr(pinterest.requests, "get", get)
    pinterest.worker(tmp_path, PIN_URL, events, cancel, (values["image"], None, tmp_path))
    assert list(events.queue)[-1] == ("downloaded", {"source": tmp_path / "source.png", "readable_audio": False})
    assert (tmp_path / "source.png").read_bytes() == content.getvalue()


def test_story_video_is_detected_even_with_an_image_cover():
    data = {"is_video": False, "images": {"orig": {"url": IMAGE_URL}}, "story_pin_data": {"pages": [
        {"blocks": [{"image": {}}, {"video": {"video_list": {"mp4": {"url": "https://v1.pinimg.com/clip.mp4"}}}}]},
    ]}}
    assert pinterest.is_video_pin(data)
