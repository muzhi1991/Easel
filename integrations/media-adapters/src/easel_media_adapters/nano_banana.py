"""Shared single-image contract for Nano Banana transports."""
from __future__ import annotations

import io
import os
import re
import tempfile
from pathlib import Path

from PIL import Image, ImageOps

from .core import ImageRequest, MediaError

RATIOS = ("1:1", "2:3", "3:2", "3:4", "4:3", "4:5", "5:4", "9:16", "16:9", "21:9")


def reference_png(path):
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
    return out.getvalue()


def aspect_ratio(size):
    m = re.fullmatch(r"([1-9]\d{0,4})[x:]([1-9]\d{0,4})", size)
    if m:
        w, h = map(int, m.groups())
        for ratio in RATIOS:
            a, b = map(int, ratio.split(":"))
            if abs(w * b / (h * a) - 1) < 0.01:
                return ratio
    raise MediaError("不支持该宽高比，请使用 auto 或 " + "、".join(RATIOS))


class NanoBananaAdapter:
    def generate(self, settings: dict, request: ImageRequest, resolution: str) -> tuple[Image.Image, dict]:
        raise NotImplementedError

    def submit(self, provider, capability, request: ImageRequest):
        s = dict(provider["settings"])
        if capability != "generate_image" or not request.prompt.strip():
            raise MediaError("生图需要非空提示词")
        if request.n != 1 or request.format not in ("png", "jpeg", "webp"):
            raise MediaError("Nano Banana 每次支持一张图，格式为 png/jpeg/webp")
        if request.mask or request.quality or (request.image and not s["supports_edit"]):
            raise MediaError("请启用图片编辑，并移除当前适配器不支持的 mask 或 quality 参数")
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
        im, details = self.generate(s, request, resolution)
        with tempfile.TemporaryDirectory(dir=path.parent) as folder:
            temp = Path(folder) / path.name
            (im.convert("RGB") if request.format == "jpeg" else im).save(temp, format=request.format.upper())
            try:
                os.link(temp, path)
            except FileExistsError:
                raise MediaError("输出已存在，请选择新文件名") from None
        return {"provider": provider["id"], "model": s["model"], "outputs": [str(path)],
                "actualSizes": [f"{im.width}x{im.height}"], "resolution": resolution, **details}
