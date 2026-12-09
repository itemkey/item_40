from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
from math import ceil, floor

from PIL import Image, ImageCms, ImageFile, ImageOps, UnidentifiedImageError

from .downloads import check_cancel
from .i18n import tr

TOOL_ID = "photos.social"
PHOTO_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp", ".avif", ".tif", ".tiff", ".bmp")
PHOTO_FORMATS = ("JPEG", "PNG", "WEBP", "AVIF", "TIFF", "BMP")
JPEG_QUALITY = 95


@dataclass(frozen=True)
class PhotoProfile:
    title: str
    size: tuple[int, int]
    extension: str = "jpg"
    aspect_range: tuple[float, float] | None = None
    preserve_aspect: bool = False
    byte_limit: int | None = None

    def canvas(self, source_size):
        if self.aspect_range:
            min_aspect, max_aspect = self.aspect_range
            width = min(source_size[0], self.size[0])
            height = round(width * source_size[1] / source_size[0])
            return width, max(ceil(width / max_aspect), min(height, floor(width / min_aspect)))
        return self.size


def photo_profiles():
    return {
        "instagram-feed": PhotoProfile(tr('Instagram · Лента (исходные пропорции)'), (1080, 1440),
                                       aspect_range=(3 / 4, 1.91)),
        "instagram-portrait": PhotoProfile(tr('Instagram · Портрет 3:4'), (1080, 1440)),
        "instagram-4x5": PhotoProfile(tr('Instagram · Портрет 4:5'), (1080, 1350)),
        "instagram-square": PhotoProfile(tr('Instagram · Квадрат 1:1'), (1080, 1080)),
        "instagram-story": PhotoProfile("Instagram · Stories 9:16", (1080, 1920)),
        "tiktok-photo": PhotoProfile(tr('TikTok · Фото 9:16'), (1080, 1920)),
        "pinterest-pin": PhotoProfile(tr('Pinterest · Пин 2:3'), (1000, 1500), "png"),
        "x-post": PhotoProfile(tr('X · Пост (исходные пропорции)'), (4096, 4096),
                               preserve_aspect=True, byte_limit=5_000_000),
    }


def to_srgb(image, srgb):
    profile = image.info.get("icc_profile")
    alpha = None
    if "A" in image.getbands():
        alpha = image.getchannel("A")
    elif image.has_transparency_data:
        alpha = image.convert("RGBA").getchannel("A")
    if image.mode.startswith("I;16"):
        image = image.convert("I").point(lambda value: value / 257).convert("L")
    elif image.mode == "LA":
        image = image.getchannel("L")
    elif image.mode not in {"L", "RGB", "CMYK", "LAB"}:
        image = image.convert("RGB")

    if profile:
        try:
            image = ImageCms.profileToProfile(image, BytesIO(profile), srgb, outputMode="RGB")
        except (ImageCms.PyCMSError, OSError, ValueError) as error:
            raise ValueError(tr('Не удалось преобразовать встроенный цветовой профиль.')) from error
    else:
        image = image.convert("RGB")
    if alpha is not None:
        image.putalpha(alpha)
    return image


def frame_photo(image, profile, crop, background):
    resampling = Image.Resampling.LANCZOS
    size = profile.canvas(image.size)
    if profile.preserve_aspect:
        image.thumbnail(size, resampling, reducing_gap=3)
        size = image.size
    elif crop:
        image = ImageOps.fit(image, size, method=resampling)
    else:
        image.thumbnail(size, resampling, reducing_gap=3)
    canvas = Image.new("RGB", size, background)
    offset = ((size[0] - image.width) // 2, (size[1] - image.height) // 2)
    canvas.paste(image, offset, image.getchannel("A") if image.mode == "RGBA" else None)
    return canvas


def save_photo(image, output, profile, srgb, cancel):
    icc = srgb.tobytes()
    if profile.extension == "png":
        image.save(output, "PNG", icc_profile=icc)
        return
    # Pillow's default buffer can be too small for optimized 4:4:4 JPEGs with dense detail.
    block_size = ImageFile.MAXBLOCK
    ImageFile.MAXBLOCK = max(block_size, image.width * image.height * 4 + len(icc))
    try:
        for quality in range(JPEG_QUALITY, 0, -5):
            check_cancel(cancel)
            image.save(output, "JPEG", quality=quality, subsampling=0, optimize=True, icc_profile=icc)
            if profile.byte_limit is None or output.stat().st_size <= profile.byte_limit:
                return
    finally:
        ImageFile.MAXBLOCK = block_size
    raise ValueError(tr('Не удалось уложить фото в лимит размера файла.'))


def export_photo(source, profile, output, cancel, *, crop=False, background="black"):
    srgb = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB"))
    try:
        with Image.open(source, formats=PHOTO_FORMATS) as original:
            if getattr(original, "is_animated", False):
                raise ValueError(tr('Выберите статичное изображение.'))
            image = to_srgb(ImageOps.exif_transpose(original), srgb)
    except UnidentifiedImageError as error:
        raise ValueError(tr('Не удалось открыть фото. Проверьте формат и целостность файла.')) from error
    except Image.DecompressionBombError as error:
        raise ValueError(tr('Слишком большое разрешение исходного изображения.')) from error
    check_cancel(cancel)
    image = frame_photo(image, profile, crop, background)
    check_cancel(cancel)
    save_photo(image, output, profile, srgb, cancel)
