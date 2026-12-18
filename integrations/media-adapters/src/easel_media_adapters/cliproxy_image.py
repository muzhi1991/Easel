"""CLIProxy Nano Banana via the OpenAI Images endpoints."""
from __future__ import annotations

import base64
import io

import httpx
from PIL import Image, ImageOps

from .core import ImageRequest, MediaError
from .http import client, json_response
from .image import OpenAIImageAdapter
from .nano_banana import NanoBananaAdapter, aspect_ratio, reference_png


def _decode(data: dict) -> Image.Image:
    # A vector result may have a separate raster preview. Inspect the bytes of each candidate.
    items = data.get("data")
    if data.get("error") or not isinstance(items, list):
        raise MediaError("网关未返回有效图片，请检查任务状态，勿自动重交")
    for item in items:
        encoded = item.get("b64_json") if isinstance(item, dict) else None
        if not isinstance(encoded, str) or not encoded:
            continue
        try:
            raw = base64.b64decode(encoded, validate=True)
            with Image.open(io.BytesIO(raw), formats=["PNG", "JPEG", "WEBP"]) as source:
                if getattr(source, "is_animated", False):
                    continue
                view = ImageOps.exif_transpose(source)
                alpha = "A" in view.getbands() or "transparency" in view.info
                return view.convert("RGBA" if alpha else "RGB")
        except (ValueError, OSError, SyntaxError, Image.DecompressionBombError):
            continue
    raise MediaError("网关未返回可解码的静态图片，未自动重交")


class CLIProxyImageAdapter(NanoBananaAdapter):
    descriptor = {
        "name": "CLIProxy Nano Banana", "interface_version": 1,
        "channels": ["image"], "capabilities": ["generate_image"],
        "preserve_aspect": True, "default_size": "1:1",
        "fields": [
            {"key": "base_url", "label": "Base URL（含 /v1）", "type": "url", "required": True},
            {"key": "model", "label": "模型", "type": "text", "default": "nano-banana-3",
             "choices": ["nano-banana-3"]},
            {"key": "api_key_env", "label": "网关凭证环境变量", "type": "secret_ref", "required": True},
            {"key": "supports_edit", "label": "启用图片编辑", "type": "boolean", "default": True},
            {"key": "resolution", "label": "输出分辨率", "type": "text", "default": "1K",
             "choices": ["1K", "2K", "4K"]},
            {"key": "use_proxy", "label": "使用环境代理", "type": "boolean", "default": False},
        ],
    }

    def probe(self, provider):
        return OpenAIImageAdapter().probe(provider)

    def generate(self, settings, request: ImageRequest, resolution: str):
        payload = {"model": settings["model"], "prompt": request.prompt,
                   "image_size": resolution, "response_format": "b64_json"}
        edge = int(resolution[0]) * 1024
        bounds = (edge, edge)
        if request.size != "auto":
            payload["aspect_ratio"] = aspect_ratio(request.size)
            if "x" in request.size:
                width, height = request.size.split("x")
                bounds = (int(width), int(height))

        url = settings["base_url"] + "/images/"
        try:
            with client(settings) as c:
                if request.image:
                    files = {"image": ("image.png", reference_png(request.image), "image/png")}
                    response = c.post(url + "edits", data=payload, files=files)
                else:
                    response = c.post(url + "generations", json=payload)
            im = _decode(json_response(response))
        except httpx.HTTPError:
            raise MediaError("网关请求超时或连接失败，提交状态未知，请勿自动重交") from None

        received = f"{im.width}x{im.height}"
        im.thumbnail(bounds, Image.Resampling.LANCZOS)
        return im, {"receivedSizes": [received]}
