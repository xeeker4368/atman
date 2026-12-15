"""Uploaded images (U1, decision #47): the model copy, and the description written at upload.

No live model here: ``ollama.chat`` is stubbed wherever a description is written.
"""

from __future__ import annotations

import io
import struct
import zlib

import pytest
from PIL import Image

from program import config
from program.artifacts import images


def png_bytes(size=(40, 20), color="red") -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, format="PNG")
    return out.getvalue()


def jpeg_bytes(size=(40, 20), color="blue", orientation=None) -> bytes:
    out = io.BytesIO()
    image = Image.new("RGB", size, color)
    if orientation is None:
        image.save(out, format="JPEG")
    else:
        exif = Image.Exif()
        exif[0x0112] = orientation
        exif[0x010F] = "CameraMaker"  # Make: present so the test can see EXIF is dropped
        image.save(out, format="JPEG", exif=exif)
    return out.getvalue()


def png_header_only(width: int, height: int) -> bytes:
    """A PNG whose header declares ``width x height`` and whose image data is garbage."""
    def chunk(kind: bytes, body: bytes) -> bytes:
        return (struct.pack(">I", len(body)) + kind + body
                + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF))
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", b"xx")


# --- the model copy ------------------------------------------------------------------------


def test_a_png_and_a_jpeg_are_accepted_and_keep_their_format():
    for data, content_type, fmt in ((png_bytes(), "image/png", "PNG"),
                                    (jpeg_bytes(), "image/jpeg", "JPEG")):
        copy = images.prepare_for_model(data, content_type)
        assert copy.format == fmt
        assert Image.open(io.BytesIO(copy.data)).format == fmt
        assert copy.size == copy.original_size == (40, 20)


def test_gif_and_other_types_are_not_accepted():
    assert not images.is_accepted("image/gif")
    assert not images.is_accepted("application/octet-stream")
    with pytest.raises(images.ImageError):
        images.prepare_for_model(b"GIF89a....", "image/gif")


def test_a_corrupt_image_fails_cleanly():
    data = jpeg_bytes(size=(200, 200))
    with pytest.raises(images.ImageError, match="could not be decoded"):
        images.prepare_for_model(data[: len(data) // 2], "image/jpeg")
    with pytest.raises(images.ImageError, match="could not be decoded"):
        images.prepare_for_model(b"\x89PNG\r\n\x1a\n" + b"not a png at all", "image/png")


def test_bytes_that_decode_as_another_format_are_refused():
    with pytest.raises(images.ImageError, match="does not decode as PNG"):
        images.prepare_for_model(jpeg_bytes(), "image/png")


def test_the_pixel_cap_is_enforced_from_the_header_before_decoding(monkeypatch):
    """The header-only PNG's body is garbage, so a full decode would fail with a decode error.
    Getting the cap's message instead shows the cap was checked first."""
    monkeypatch.setattr(config, "ingestion_max_image_pixels", lambda: 1_000_000)

    with pytest.raises(images.ImageError, match="over the 1,000,000-pixel limit"):
        images.prepare_for_model(png_header_only(2000, 1000), "image/png")
    with pytest.raises(images.ImageError, match="could not be decoded"):
        images.prepare_for_model(png_header_only(500, 500), "image/png")


def test_the_exif_orientation_is_applied():
    """Orientation 6 means the stored pixels must be turned 90 degrees to stand upright."""
    copy = images.prepare_for_model(jpeg_bytes(size=(40, 20), orientation=6), "image/jpeg")

    assert copy.size == (20, 40)


def test_the_model_copy_carries_no_exif():
    copy = images.prepare_for_model(jpeg_bytes(orientation=6), "image/jpeg")

    assert not Image.open(io.BytesIO(copy.data)).getexif()


def test_the_longest_edge_is_downscaled_and_a_small_image_is_not_upscaled(monkeypatch):
    monkeypatch.setattr(config, "ingestion_image_max_edge", lambda: 100)

    big = images.prepare_for_model(png_bytes(size=(400, 200)), "image/png")
    small = images.prepare_for_model(png_bytes(size=(50, 30)), "image/png")

    assert big.original_size == (400, 200)
    assert big.size == (100, 50)
    assert small.size == (50, 30)


def test_the_original_bytes_are_not_altered():
    data = jpeg_bytes(orientation=6)
    before = bytes(data)

    images.prepare_for_model(data, "image/jpeg")

    assert data == before


def test_the_image_config_defaults():
    assert config.ingestion_max_image_pixels() == 40_000_000
    assert config.ingestion_image_max_edge() == 1024
    assert config.ingestion_image_description_timeout_seconds() == 120
