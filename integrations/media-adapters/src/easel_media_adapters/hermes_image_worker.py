"""One-shot worker in the Hermes Python environment. Only provider results cross stdio."""
import importlib
import json
import os
from pathlib import Path
import re
import shutil
import sys


def resolve_size(value):
    if value == "auto":
        return "square", None
    matched = re.fullmatch(r"([1-9][0-9]{0,4})([x:])([1-9][0-9]{0,4})", str(value).lower())
    if not matched:
        raise ValueError("生图尺寸应为 auto、宽x高或宽:高")
    width, separator, height = matched.groups()
    w, h = int(width), int(height)
    aspect = "landscape" if w > h else "portrait" if h > w else "square"
    return aspect, f"{w}x{h}" if separator == "x" else None


def main():
    root = Path(os.environ["HERMES_HOME"]).parents[1]
    sys.path.insert(0, str(root / "hermes-agent"))
    module = importlib.import_module("plugins.image_gen.openai-codex")
    provider = module.OpenAICodexImageGenProvider()
    data = json.load(sys.stdin)
    if not provider.is_available():
        return {"ok": False, "detail": "请在 Hermes easel profile 完成 Codex 授权"}
    if data.get("probe"):
        return {"ok": True, "detail": "Hermes Codex 订阅生图插件可用"}
    from plugins.image_gen._common import OPENAI_SIZES
    quality = data.get("quality") or "medium"
    if quality == "auto":
        quality = "medium"
    if quality not in ("low", "medium", "high"):
        return {"ok": False, "detail": "不支持的生图质量"}
    os.environ["OPENAI_IMAGE_MODEL"] = f"gpt-image-2-{quality}"
    try:
        aspect, pixels = resolve_size(data["size"])
    except ValueError as exc:
        return {"ok": False, "detail": str(exc)}
    # Keep the provider's native dimensions for automatic and ratio requests.
    if pixels:
        OPENAI_SIZES[aspect] = pixels
    files = []
    for i in range(data["count"]):
        result = provider.generate(data["prompt"], aspect, image_url=data.get("reference"))
        if not result.get("success"):
            return {"ok": False, "detail": "Hermes 订阅生图未完成，请检查授权、额度和参数，勿自动重交"}
        target = Path(data['stage']) / f"result-{i}.png"
        shutil.copyfile(result["image"], target)
        files.append({"path": str(target)})
    return {"ok": True, "outputs": files}


if __name__ == "__main__":
    print(json.dumps(main()))
