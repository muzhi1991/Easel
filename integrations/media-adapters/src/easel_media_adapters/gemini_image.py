"""Google Gemini Images. Only the fixed Google origin receives the image key."""
from __future__ import annotations

import base64
import io
import os
import re
import tempfile
from pathlib import Path

import httpx
from PIL import Image, ImageOps

from .core import ImageRequest, MediaError
from .http import client, json_response

MODELS = "https://generativelanguage.googleapis.com/v1beta/models/"
KEY = "GEMINI_IMAGE_API_KEY"
RATIOS = ("1:1", "2:3", "3:2", "3:4", "4:3", "4:5", "5:4", "9:16", "16:9", "21:9")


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


def _reference(path):
    # Re-encode pixels only, including EXIF orientation but excluding location/metadata.
    try:
        with Image.open(path) as source:
            im = ImageOps.exif_transpose(source)
            rgba = "A" in im.getbands() or "transparency" in im.info
            pixels = im.convert("RGBA" if rgba else "RGB")
            pixels.info.clear()
            out = io.BytesIO()
            pixels.save(out, format="PNG")
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise MediaError("无法读取参考图，请检查图片路径、格式和尺寸") from exc
    if out.tell() > 14 * 1024 * 1024:
        raise MediaError("参考图过大，请缩小后再编辑")
    return {"inlineData": {"mimeType": "image/png", "data": base64.b64encode(out.getvalue()).decode()}}


def _ratio(size):
    m = re.fullmatch(r"([1-9]\d{0,4})[x:]([1-9]\d{0,4})", size)
    if m:
        w, h = map(int, m.groups())
        for ratio in RATIOS:
            a, b = map(int, ratio.split(":"))
            if abs(w * b / (h * a) - 1) < 0.01:
                return ratio
    raise MediaError("不支持该宽高比，请使用 auto 或 " + "、".join(RATIOS))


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


class GeminiImageAdapter:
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

    def submit(self, provider, capability, request: ImageRequest):
        s = dict(provider["settings"])
        if capability != "generate_image" or not request.prompt.strip():
            raise MediaError("生图需要非空提示词")
        if request.n != 1 or request.format not in ("png", "jpeg", "webp"):
            raise MediaError("Google 每次支持一张图，格式为 png/jpeg/webp")
        if request.mask or request.quality or (request.image and not s["supports_edit"]):
            raise MediaError("请启用图片编辑，并移除 Google 不支持的 mask 或 quality 参数")
        if request.timeout is not None:
            if not 1 <= request.timeout <= 3600:
                raise MediaError("超时必须在 1–3600 秒之间")
            s["timeout_seconds"] = request.timeout
        resolution = (request.resolution or s["resolution"]).upper()
        if resolution not in ("1K", "2K", "4K"):
            raise MediaError("分辨率必须为 1K、2K 或 4K")
        path = Path(request.output)
        path = (path if path.suffix else path / "image-1").with_suffix("." + request.format)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() or path.is_symlink():
            raise MediaError("输出已存在，请选择新文件名")
        config = {"imageSize": resolution}
        if request.size != "auto":
            config["aspectRatio"] = _ratio(request.size)
        parts = [_reference(request.image)] if request.image else []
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

        with tempfile.TemporaryDirectory(dir=path.parent) as folder:
            temp = Path(folder) / path.name
            (im.convert("RGB") if request.format == "jpeg" else im).save(temp, format=request.format.upper())
            try:
                os.link(temp, path)
            except FileExistsError:
                raise MediaError("输出已存在，请选择新文件名") from None
        return {"provider": provider["id"], "model": s["model"], "outputs": [str(path)],
                "actualSizes": [f"{im.width}x{im.height}"], "resolution": resolution}
