"""Safe image uploads.

We never trust the uploaded file. Pillow must be able to open and decode it,
and we save a brand-new JPEG under a random name instead of the original.
"""
import secrets
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

ALLOWED_FORMATS = {"JPEG", "PNG", "WEBP"}
MAX_PIXELS = 25_000_000   # width x height; blocks "decompression bombs"
MAX_SIDE = 1200           # longest side after resizing, in pixels


class UploadError(Exception):
    """The upload was refused. The message is safe to show to staff."""


def save_menu_image(file_storage, upload_root, folder_name="menu", max_side=MAX_SIDE):
    """Validate and store an uploaded photo. Returns 'menu/<random>.jpg'.

    Returns None when no file was chosen. Raises UploadError if the file is
    not a real, reasonably sized JPG/PNG/WebP image.
    """
    if file_storage is None or not getattr(file_storage, "filename", ""):
        return None

    bad_file = UploadError("That file is not a valid image. Upload a JPG, PNG or WebP photo.")

    try:
        file_storage.stream.seek(0)
        image = Image.open(file_storage.stream)
        if image.format not in ALLOWED_FORMATS:
            raise bad_file
        width, height = image.size
        if width * height > MAX_PIXELS:
            raise UploadError("That image is too large. Please upload a smaller photo.")
        image.load()  # decode every pixel: catches corrupt or truncated files
    except UploadError:
        raise
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        raise bad_file

    image = ImageOps.exif_transpose(image)  # apply the phone's rotation first

    # JPEG has no transparency, so put transparent images on a white background.
    if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
        rgba = image.convert("RGBA")
        flat = Image.new("RGB", rgba.size, (255, 255, 255))
        flat.paste(rgba, mask=rgba.getchannel("A"))
        image = flat
    else:
        image = image.convert("RGB")

    image.thumbnail((max_side, max_side))

    folder = Path(upload_root) / folder_name
    folder.mkdir(parents=True, exist_ok=True)
    filename = f"{secrets.token_hex(16)}.jpg"
    image.save(folder / filename, "JPEG", quality=85, optimize=True)  # no metadata kept
    return f"{folder_name}/{filename}"


def delete_image(relative_path, upload_root):
    """Delete a stored image. Does nothing if the path is empty or unsafe."""
    if not relative_path:
        return
    root = Path(upload_root).resolve()
    target = (root / relative_path).resolve()
    if root not in target.parents:   # never delete outside the uploads folder
        return
    try:
        target.unlink(missing_ok=True)
    except OSError:
        pass