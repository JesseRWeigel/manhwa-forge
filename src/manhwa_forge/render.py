"""Thin client for the ERNIE-Image-Turbo Flask server."""
from __future__ import annotations
from io import BytesIO
import os
import time
from pathlib import Path
import requests
from PIL import Image


class InvalidPanelImageError(ValueError):
    """The renderer returned bytes that cannot be decoded as a PNG."""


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
        r = requests.post(f"{self.host}/generate", json=payload, timeout=300)
        r.raise_for_status()
        return r.content

    def generate_to_file(self, path: Path, prompt: str, height: int, width: int, **kwargs) -> Path:
        data = self.generate(prompt, height, width, **kwargs)
        # An HTTP 200 can still contain an error body or a truncated image.
        # Never replace a usable panel with bytes the compositor cannot read.
        try:
            with Image.open(BytesIO(data), formats=["PNG"]) as image:
                image.load()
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
