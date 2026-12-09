from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import requests
from PIL import Image

from .components import ensure_media
from .downloads import Cancelled, check_cancel
from .i18n import tr
from .youtube import ToolError, contain_processes, download, run_tool, video_metadata, ytdlp_args
from .youtube_tools import ffmpeg_formats

TOOL_ID = "pinterest.download"
EXTRACTOR = "Pinterest"
PIN_HOST = re.compile(
    r"(?:[a-z]{2,3}\.)?pinterest\.(?:com|fr|de|ch|jp|cl|ca|it|co\.uk|nz|ru|com\.au|at|pt|co\.kr|es|com\.mx|"
    r"dk|ph|th|com\.uy|co|nl|info|kr|ie|vn|com\.vn|ec|mx|in|pe|co\.at|hu|co\.in|co\.nz|id|com\.ec|"
    r"com\.py|tw|be|uk|com\.bo|com\.pe)"
)
PIN_PATH = re.compile(r"/pin/(?:[\w%-]+--)?([0-9]+)(?:/sent)?/?")
SHORT_PATH = re.compile(r"/[A-Za-z0-9]+/?")
REDIRECT_PATH = re.compile(r"/url_shortener/[A-Za-z0-9]+/redirect/?")
IMAGE_EXTENSIONS = {"JPEG": ".jpg", "PNG": ".png", "GIF": ".gif", "WEBP": ".webp", "AVIF": ".avif"}
TIMEOUT = (10, 20)


@dataclass(frozen=True)
class ImagePin:
    title: str
    url: str


def split_url(value):
    if any(character.isspace() or ord(character) < 32 or character == "\\" for character in value):
        raise ValueError
    url = urlsplit(value)
    if url.scheme not in {"http", "https"} or not url.hostname or url.netloc.lower() != url.hostname:
        raise ValueError
    return url


def pin_url(value: str) -> str:
    value = value.strip()
    if "://" not in value:
        value = "https://" + value
    try:
        url = split_url(value)
        if PIN_HOST.fullmatch(url.hostname) and (match := PIN_PATH.fullmatch(url.path)):
            return f"https://www.pinterest.com/pin/{match[1]}/"
        if url.hostname in {"pin.it", "www.pin.it"} and SHORT_PATH.fullmatch(url.path):
            return f"https://pin.it{url.path.rstrip('/')}"
    except ValueError:
        pass
    raise ValueError(tr('Вставьте ссылку на отдельный пин Pinterest или короткую ссылку pin.it.'))


def resolve_pin(url, cancel):
    url = pin_url(url)
    if not url.startswith("https://pin.it/"):
        return url
    for _ in range(4):
        check_cancel(cancel)
        with requests.get(url, timeout=TIMEOUT, allow_redirects=False, stream=True) as response:
            response.raise_for_status()
            if not response.is_redirect:
                break
            target = urljoin(url, response.headers["Location"])
        try:
            redirect = split_url(target)
        except ValueError:
            break
        if redirect.scheme == "https" and redirect.hostname == "api.pinterest.com" and REDIRECT_PATH.fullmatch(
                redirect.path):
            url = target
        else:
            try:
                resolved = pin_url(target)
            except ValueError:
                break
            if not resolved.startswith("https://pin.it/"):
                return resolved
            url = resolved
    raise ValueError(tr('Не удалось открыть короткую ссылку Pinterest. Вставьте полную ссылку на пин.'))


def pin_data(url, cancel):
    check_cancel(cancel)
    pin_id = url.split("/")[-2]
    options = {"field_set_key": "unauth_react_main_pin", "id": pin_id}
    with requests.get("https://www.pinterest.com/resource/PinResource/get/",
                      params={"data": json.dumps({"options": options})},
                      headers={"X-Pinterest-PWS-Handler": "www/[username].js"},
                      timeout=TIMEOUT, allow_redirects=False) as response:
        response.raise_for_status()
        resource = response.json().get("resource_response") if response.status_code == 200 else None
        data = (resource or {}).get("data")
    if not isinstance(data, dict) or str(data.get("id")) != pin_id:
        raise ValueError(tr('Пин Pinterest недоступен, удалён или требует входа в аккаунт.'))
    return data


def is_video_pin(data):
    return bool(data.get("is_video") or (data.get("videos") or {}).get("video_list") or any(
        (block.get("video") or {}).get("video_list")
        for page in (data.get("story_pin_data") or {}).get("pages") or []
        for block in page.get("blocks") or []
    ))


def cdn_url(value, *hosts):
    try:
        url = split_url(value or "")
        return url.scheme == "https" and url.hostname in hosts
    except ValueError:
        return False


def image_pin(data):
    images = (data.get("images") or {}).items()
    candidates = sorted(((size, image) for size, image in images if isinstance(image, dict)),
                        key=lambda item: (item[0] == "orig", item[1].get("width") or 0), reverse=True)
    for _, image in candidates:
        url = image.get("url")
        if cdn_url(url, "i.pinimg.com"):
            title = (data.get("title") or "").strip() or (data.get("grid_title") or "").strip()
            return ImagePin(title or f"Pinterest {data['id']}", url)
    raise ValueError(tr('В этом пине Pinterest нет доступного изображения.'))


def download_image(image, folder, emit, cancel):
    check_cancel(cancel)
    emit("progress", stage=tr('Скачивание · {0}', "Pinterest"), progress=None)
    partial = folder / "source.part"
    with requests.get(image.url, timeout=TIMEOUT, allow_redirects=False, stream=True) as response:
        response.raise_for_status()
        if response.status_code != 200:
            raise RuntimeError(tr('Не удалось скачать изображение Pinterest.'))
        with partial.open("wb") as stream:
            for block in response.iter_content(256 * 1024):
                check_cancel(cancel)
                stream.write(block)
    try:
        with Image.open(partial) as original:
            suffix = IMAGE_EXTENSIONS.get(original.format)
            original.verify()
    except (OSError, SyntaxError, Image.DecompressionBombError) as error:
        raise ValueError(tr('Pinterest вернул повреждённое или неподдерживаемое изображение.')) from error
    if suffix is None:
        raise ValueError(tr('Pinterest вернул повреждённое или неподдерживаемое изображение.'))
    check_cancel(cancel)
    source = partial.with_suffix(suffix)
    partial.rename(source)
    return source


def inspect_video(url, tools, cancel):
    result = run_tool([*ytdlp_args(tools, extractors=EXTRACTOR),
                       "--dump-single-json", "--skip-download", "--", url], cancel)
    info = json.loads(result)
    formats = info.get("formats", [])
    if not any(item.get("vcodec") not in {None, "", "none"} and not item.get("has_drm") for item in formats):
        # Pinterest's direct MP4 formats can omit both codecs in yt-dlp's metadata.
        for item in reversed(formats):
            if item.get("has_drm") or item.get("ext") != "mp4" or not cdn_url(item.get("url"), "v1.pinimg.com"):
                continue
            probe = run_tool([tools[2] / "ffprobe.exe", "-v", "error", "-rw_timeout", "20000000", "-f", "mov",
                              "-show_entries", "stream=codec_type,codec_name", "-of", "json", item["url"]], cancel)
            codecs = {stream["codec_type"]: stream.get("codec_name") for stream in json.loads(probe)["streams"]}
            item.update(vcodec=codecs.get("video"), acodec=codecs.get("audio"))
            if item["vcodec"]:
                break
    return video_metadata(info, "Pinterest"), ffmpeg_formats(tools[2])


def worker(root, url, events, cancel, request=None):
    def emit(kind, **values):
        events.put((kind, values))

    try:
        check_cancel(cancel)
        if request is not None and isinstance(request[0], ImagePin):
            image, _, folder = request
            source = download_image(image, folder, emit, cancel)
            check_cancel(cancel)
            emit("downloaded", source=source, readable_audio=False)
            return

        if request is None:
            emit("progress", stage=tr('Получение сведений о пине Pinterest'), progress=None)
        url = resolve_pin(url, cancel)
        if request is None:
            data = pin_data(url, cancel)
            if not is_video_pin(data):
                image = image_pin(data)
                check_cancel(cancel)
                emit("inspected", image=image)
                return
            if (data.get("embed") or {}).get("src") and (data.get("domain") or "").lower() != "uploaded by user":
                raise ValueError(tr('Видео этого пина находится на внешнем сайте.'))

        contain_processes()
        tools = ensure_media(Path(root), emit, cancel, ("yt-dlp", "deno", "ffmpeg"))
        if request is None:
            emit("progress", stage=tr('Получение списка форматов Pinterest'), progress=None)
            video, muxers = inspect_video(url, tools, cancel)
            check_cancel(cancel)
            emit("inspected", video=video, muxers=muxers)
        else:
            source, readable_audio = download(url, *request, tools, emit, cancel,
                                              service="Pinterest", extractors=EXTRACTOR)
            check_cancel(cancel)
            emit("downloaded", source=source, readable_audio=readable_audio)
    except Cancelled:
        emit("cancelled")
    except requests.RequestException as error:
        status = error.response.status_code if error.response is not None else None
        if status in {401, 403, 404, 410}:
            message = tr('Пин Pinterest недоступен, удалён или требует входа в аккаунт.')
        else:
            message = tr('Не удалось получить данные с Pinterest. Проверьте подключение и повторите попытку.')
        emit("failed", error=message)
    except ToolError as error:
        detail = str(error)
        lowered = detail.lower()
        if "requested format is not available" in lowered:
            message = tr('Выбранный поток недоступен. Обновите список форматов.')
        elif "no space left on device" in lowered or "not enough space" in lowered:
            message = tr('На диске не хватает места для скачивания или конвертации.')
        else:
            message = tr('Не удалось обработать ссылку. Проверьте подключение и повторите попытку.')
        logging.warning("Pinterest: %s", detail)
        emit("failed", error=message, detail=detail)
    except (ValueError, RuntimeError) as error:
        emit("failed", error=str(error))
    except OSError as error:
        emit("failed", error=tr('Не удалось запустить загрузку или записать файл. {0}', error))
    except Exception:
        logging.exception("Pinterest worker failed")
        emit("failed", error=tr('Не удалось завершить загрузку. Повторите попытку.'))
