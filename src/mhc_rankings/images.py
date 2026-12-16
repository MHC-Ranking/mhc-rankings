"""Helpers for embedding local images in generated HTML."""

import base64
import mimetypes
from pathlib import Path


def image_data_uri(path: Path) -> str:
    """Return a supported local image as a self-contained data URI."""
    mime_type, _ = mimetypes.guess_type(path.name)
    if mime_type not in {"image/png", "image/jpeg", "image/svg+xml"}:
        raise ValueError(f"Unsupported image type for {path}.")
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime_type};base64,{encoded}"
