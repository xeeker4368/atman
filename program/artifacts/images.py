"""The copy of an uploaded image that the model is shown (U1, decision #47).

Only PNG and JPEG are accepted here. Every other type, GIF included, keeps the treatment it had
before: stored and marked ``metadata_only`` by ``extract.py``.

What this module does, in order, and why each step is where it is:

1. **Open lazily and check the format.** Pillow's ``Image.open`` reads the header only. A file
   whose bytes are not the PNG or JPEG its magic number claimed fails here, cleanly.
2. **Refuse over the pixel cap before decoding** (``ingestion.max_image_pixels``). A small file
   can declare an enormous canvas, and the full decode is what costs the memory, so the cap is
   read from the header and enforced before ``load()``.
3. **Decode fully.** A truncated or corrupt body fails at ``load()``, not later.
4. **Apply the EXIF orientation**, so a phone photo is described the right way up.
5. **Downscale** so the longest edge is at most ``ingestion.image_max_edge``. Never upscaled.
6. **Re-encode** in the original's format. Nothing from the original's metadata is passed to the
   encoder, so EXIF (location included) does not reach the model.

**The stored original is never altered.** This module takes bytes and returns new bytes; the
caller writes the original to disk exactly as uploaded.
"""

from __future__ import annotations

import io
import warnings
from dataclasses import dataclass

from PIL import Image, ImageOps, UnidentifiedImageError

from program import config

#: The content types accepted, and the Pillow format each must actually decode as.
ACCEPTED: dict[str, str] = {"image/png": "PNG", "image/jpeg": "JPEG"}


class ImageError(ValueError):
    """The image cannot be used: not really a PNG or JPEG, corrupt, or over the pixel cap."""


class ImageOverCapError(ImageError):
    """Over ``ingestion.max_image_pixels``. ``pixels`` is ``None`` when the canvas is so large
    that Pillow refused it at open, before its size could be read."""

    def __init__(self, message: str, *, pixels: int | None, cap: int):
        super().__init__(message)
        self.pixels = pixels
        self.cap = cap


@dataclass(frozen=True)
class ModelCopy:
    """The downscaled, re-encoded copy, and the sizes before and after."""

    data: bytes
    format: str
    original_size: tuple[int, int]
    size: tuple[int, int]


def is_accepted(content_type: str) -> bool:
    return content_type in ACCEPTED


def prepare_for_model(data: bytes, content_type: str) -> ModelCopy:
    """The copy of ``data`` to send to the model. Raises :class:`ImageError` on any failure."""
    expected = ACCEPTED.get(content_type)
    if expected is None:
        raise ImageError(f"{content_type} is not an accepted image type.")
    cap = config.ingestion_max_image_pixels()
    edge = config.ingestion_image_max_edge()
    try:
        with warnings.catch_warnings():
            # Pillow warns on a large canvas at open; this module's own cap is enforced next.
            warnings.simplefilter("ignore", Image.DecompressionBombWarning)
            image = Image.open(io.BytesIO(data))
        with image:
            if image.format != expected:
                raise ImageError(f"the file does not decode as {expected}.")
            width, height = image.size
            if width * height > cap:
                raise ImageOverCapError(
                    f"the image is {width} x {height} = {width * height:,} pixels, over the "
                    f"{cap:,}-pixel limit.", pixels=width * height, cap=cap)
            image.load()
            upright = ImageOps.exif_transpose(image)
            original_size = upright.size
            upright.thumbnail((edge, edge))
            if expected == "JPEG" and upright.mode not in ("RGB", "L"):
                upright = upright.convert("RGB")
            out = io.BytesIO()
            upright.save(out, format=expected)
            return ModelCopy(out.getvalue(), expected, original_size, upright.size)
    except Image.DecompressionBombError:
        raise ImageOverCapError(
            f"the image is over the {cap:,}-pixel limit.", pixels=None, cap=cap) from None
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as exc:
        if isinstance(exc, ImageError):
            raise
        raise ImageError(f"the image could not be decoded: {exc}") from None
