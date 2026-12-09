from io import BytesIO
from threading import Event

import numpy as np
import pytest
from PIL import Image, ImageCms, JpegImagePlugin

from item40.social_photos import export_photo, photo_profiles


@pytest.mark.parametrize(
    "profile_key, size",
    [("instagram-feed", (1080, 608)), ("instagram-portrait", (1080, 1440)),
     ("instagram-4x5", (1080, 1350)), ("instagram-square", (1080, 1080)),
     ("instagram-story", (1080, 1920)), ("tiktok-photo", (1080, 1920)),
     ("pinterest-pin", (1000, 1500)), ("x-post", (1600, 900))],
)
def test_profiles_export_correct_dimensions_and_color(tmp_path, profile_key, size):
    source = tmp_path / "wide.png"
    Image.new("RGB", (1600, 900), "blue").save(source)
    profile = photo_profiles()[profile_key]
    output = tmp_path / f"output.{profile.extension}"
    export_photo(source, profile, output, Event())

    with Image.open(output) as image:
        assert image.size == size
        assert image.mode == "RGB"
        assert ImageCms.getProfileName(BytesIO(image.info["icc_profile"])).strip() == "sRGB built-in"
        if profile.extension == "jpg":
            assert JpegImagePlugin.get_sampling(image) == 0
        else:
            assert image.format == "PNG"
        assert image.getpixel((image.width // 2, image.height // 2))[2] > 250
        if profile_key not in {"instagram-feed", "x-post"}:
            assert image.getpixel((0, 0)) == (0, 0, 0)


def test_feed_applies_exif_orientation_before_resizing(tmp_path):
    source = tmp_path / "rotated.jpg"
    exif = Image.Exif()
    exif[274] = 6
    Image.new("RGB", (1280, 960), "red").save(source, exif=exif)
    output = tmp_path / "output.jpg"
    export_photo(source, photo_profiles()["instagram-feed"], output, Event())
    with Image.open(output) as image:
        assert image.size == (960, 1280)
        assert not image.getexif()


def test_portrait_crop_fills_canvas_and_flattens_transparency(tmp_path):
    source = tmp_path / "wide.png"
    image = Image.new("RGBA", (1600, 900), (0, 0, 255, 255))
    image.paste((255, 0, 0, 0), (600, 300, 1000, 600))
    image.save(source)

    output = tmp_path / "portrait.png"
    export_photo(source, photo_profiles()["pinterest-pin"], output, Event(), crop=True, background="white")
    with Image.open(output) as result:
        assert result.getpixel((0, 0)) == (0, 0, 255)
        assert result.getpixel((500, 750)) == (255, 255, 255)


def test_x_post_stays_under_file_limit_for_high_detail_input(tmp_path):
    source = tmp_path / "noise.png"
    pixels = np.random.default_rng(42).integers(0, 256, (2400, 2400, 3), dtype=np.uint8)
    Image.fromarray(pixels).save(source)
    output = tmp_path / "output.jpg"
    export_photo(source, photo_profiles()["x-post"], output, Event())
    assert output.stat().st_size <= 5_000_000
    with Image.open(output) as image:
        assert image.size == (2400, 2400)
