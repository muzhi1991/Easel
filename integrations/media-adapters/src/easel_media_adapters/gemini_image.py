"""Google Gemini Images. Only the fixed Google origin receives the image key."""
from __future__ import annotations

import base64
import io
import os
import re
from pathlib import Path

import httpx
from PIL import Image

from .core import ImageRequest, MediaError
from .http import client, json_response
from .nano_banana import NanoBananaAdapter, aspect_ratio, reference_png

MODELS = "https://generativelanguage.googleapis.com/v1beta/models/"
KEY = "GEMINI_IMAGE_API_KEY"


def _api_key():
    key = os.getenv(KEY, "").strip()
    # Web and previously started workers may not inherit Hermes's secret source.
    if not key:
        path = Path.home() / ".config/hermes/gemini-image.env"
        try:
            if not path.is_symlink() and path.is_file() and not path.stat().st_mode & 0o077:
                for line in path.read_text().splitlines():
                    if line.startswith(KEY + "="):
                        key = line.partition("=")[2].strip()
                        break
        except (OSError, UnicodeError):
            pass
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", key):
        raise MediaError(f"请配置 {KEY} 或检查共享凭证文件权限（0600）")
    return key


def _image_part(data):
    try:
        candidate, = data["candidates"]
        parts = candidate["content"]["parts"]
        image, = [p["inlineData"] for p in parts if not p.get("thought") and "inlineData" in p]
        if not image["mimeType"].startswith("image/"):
            raise ValueError
        raw = base64.b64decode(image["data"], validate=True)
        with Image.open(io.BytesIO(raw)) as result:
            result.load()
            return result.copy()
    except (ValueError, KeyError, TypeError, AttributeError, OSError, Image.DecompressionBombError):
        raise MediaError("Google 未返回一张有效图片，可能已被过滤；未自动重交") from None


class GeminiImageAdapter(NanoBananaAdapter):
    descriptor = {
        "name": "Google Gemini（Nano Banana）", "interface_version": 1,
        "channels": ["image"], "capabilities": ["generate_image"],
        "credential_label": "共享密钥", "preserve_aspect": True,
        "fields": [
            {"key": "model", "label": "模型", "type": "text", "default": "gemini-nano-banana-3",
             "choices": ["gemini-nano-banana-3", "gemini-nano-banana-2.1", "gemini-3.1-flash-image"]},
            {"key": "supports_edit", "label": "启用图片编辑", "type": "boolean", "default": True},
            {"key": "resolution", "label": "输出分辨率", "type": "text", "default": "1K",
             "choices": ["1K", "2K", "4K"]},
            {"key": "use_proxy", "label": "使用环境代理", "type": "boolean", "default": True},
        ],
    }

    def check_credentials(self):
        _api_key()

    def probe(self, provider):
        try:
            s = provider["settings"]
            with client(s) as c:
                data = json_response(c.get(MODELS + s["model"], headers={"x-goog-api-key": _api_key()}))
            ok = data.get("name") == "models/" + s["model"]
            return {"ok": ok, "detail": "模型可访问，未消耗生图额度" if ok else "未找到配置的模型"}
        except (MediaError, httpx.HTTPError):
            return {"ok": False, "detail": "无法查询 Google 模型，请检查图像密钥、网络和模型权限"}

    def generate(self, s, request: ImageRequest, resolution: str):
        config = {"imageSize": resolution}
        if request.size != "auto":
            config["aspectRatio"] = aspect_ratio(request.size)
        parts = []
        if request.image:
            encoded = base64.b64encode(reference_png(request.image)).decode()
            parts.append({"inlineData": {"mimeType": "image/png", "data": encoded}})
        parts.append({"text": request.prompt})
        body = {"contents": [{"role": "user", "parts": parts}],
                "generationConfig": {"responseModalities": ["IMAGE"], "imageConfig": config}}
        try:
            with client(s) as c:
                response = c.post(MODELS + s["model"] + ":generateContent",
                                  headers={"x-goog-api-key": _api_key()}, json=body)
            im = _image_part(json_response(response))
        except httpx.HTTPError:
            raise MediaError("Google 请求超时或连接失败，提交状态未知，请勿自动重交") from None
        return im, {}
