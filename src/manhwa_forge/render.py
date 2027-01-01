"""Thin client for the ERNIE-Image-Turbo Flask server."""
from __future__ import annotations
from io import BytesIO
import os
import time
from pathlib import Path
import requests
from PIL import Image

# Normal ERNIE panels are about one megapixel. Leave generous headroom,
# but bound the remote response and decoded image independently.
MAX_PANEL_RESPONSE_BYTES = 32 * 1024 * 1024
MAX_PANEL_PIXELS = 16_000_000


class InvalidPanelImageError(ValueError):
    """The renderer returned bytes that cannot be decoded as a still PNG."""


class ErnieClient:
    def __init__(self, host: str | None = None):
        self.host = host or os.environ.get("ERNIE_HOST", "http://127.0.0.1:7860")

    def health(self) -> dict:
        r = requests.get(f"{self.host}/health", timeout=5)
        r.raise_for_status()
        return r.json()

    def generate(
        self,
        prompt: str,
        height: int,
        width: int,
        seed: int | None = None,
        steps: int = 8,
        use_pe: bool = True,
    ) -> bytes:
        payload = {
            "prompt": prompt,
            "height": height,
            "width": width,
            "seed": seed,
            "steps": steps,
            "use_pe": use_pe,
        }
        # Stream decoded HTTP body bytes: Content-Length can be missing or
        # describe a compressed transfer rather than the actual PNG bytes.
        data = bytearray()
        with requests.post(f"{self.host}/generate", json=payload, timeout=300, stream=True) as r:
            r.raise_for_status()
            for chunk in r.iter_content(chunk_size=64 * 1024):
                if len(data) + len(chunk) > MAX_PANEL_RESPONSE_BYTES:
                    raise InvalidPanelImageError(
                        f"Renderer response exceeds the {MAX_PANEL_RESPONSE_BYTES:,} byte limit"
                    )
                data.extend(chunk)
        return bytes(data)

    def generate_to_file(self, path: Path, prompt: str, height: int, width: int, **kwargs) -> Path:
        data = self.generate(prompt, height, width, **kwargs)
        # An HTTP 200 can still contain an error body or a truncated image.
        # Never replace a usable panel with bytes the compositor cannot read.
        try:
            with Image.open(BytesIO(data), formats=["PNG"]) as image:
                # The compositor accepts only still images. Reject an animated
                # response here, before writing the panel, streaming its preview
                # to the browser, or requesting any remaining panels.
                if getattr(image, "is_animated", False):
                    raise InvalidPanelImageError(
                        f"Renderer did not return a still PNG for {path.name}"
                    )
                width, height = image.size
                if width * height > MAX_PANEL_PIXELS:
                    raise InvalidPanelImageError(
                        f"Renderer panel exceeds the {MAX_PANEL_PIXELS:,} pixel limit"
                    )
                image.load()
        except InvalidPanelImageError:
            raise
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as error:
            raise InvalidPanelImageError(f"Renderer did not return a valid PNG for {path.name}") from error
        path.write_bytes(data)
        return path


def wait_for_server(client: ErnieClient, timeout_s: int = 60) -> bool:
    """Poll /health until the server responds. Useful if the caller just launched it."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            client.health()
            return True
        except (requests.ConnectionError, requests.Timeout):
            pass
        except requests.HTTPError as error:
            # A warming renderer or its local proxy can answer HTTP before
            # the actual model is ready. Do not retry configuration/auth errors.
            if error.response is None or error.response.status_code not in (502, 503, 504):
                raise
        remaining = deadline - time.monotonic()
        if remaining > 0:
            time.sleep(min(2, remaining))
    return False
