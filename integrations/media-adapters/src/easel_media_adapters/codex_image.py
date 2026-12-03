"""Generate project artifacts with the Easel OpenClaw profile's Codex subscription."""
import json
import os
import subprocess
import tempfile
from pathlib import Path

from PIL import Image

from .core import ImageRequest, MediaError


class CodexImageAdapter:
    descriptor = {
        "name": "ChatGPT 订阅（Codex OAuth）", "interface_version": 1,
        "channels": ["image"], "capabilities": ["generate_image"],
        "fields": [
            {"key": "model", "label": "模型", "type": "text", "default": "openai/gpt-image-2",
             "choices": ["openai/gpt-image-2"]},
            {"key": "supports_edit", "label": "启用图片编辑", "type": "boolean", "default": True},
        ],
    }

    def _run(self, args, timeout):
        home = Path(os.getenv("EASEL_OPENCLAW_STATE_DIR") or "~/.openclaw-easel").expanduser()
        config = home / "openclaw.json"
        env = {**os.environ, "OPENCLAW_STATE_DIR": str(home), "OPENCLAW_CONFIG_PATH": str(config)}
        env.pop("OPENAI_API_KEY", None)
        # Dedicated OAuth route. An explicit provider override could select API billing.
        if json.loads(config.read_text()).get("models", {}).get("providers", {}).get("openai"):
            raise MediaError("订阅生图要求 Easel profile 使用默认 OpenAI 路由，请检查 OpenAI provider 配置")
        proc = subprocess.run(["openclaw", "--profile", "easel", *args, "--json"], env=env,
                              capture_output=True, text=True, timeout=timeout)
        try:
            result = json.loads(proc.stdout)
        except ValueError:
            raise MediaError("OpenClaw 未返回有效结果，请检查 Easel profile 日志") from None
        if proc.returncode or result.get("ok") is False:
            raise MediaError("OpenClaw 调用失败：" + str(result.get("error", {}).get("message", "请检查授权与日志"))[:400])
        return result

    def probe(self, provider):
        try:
            profiles = self._run(["models", "status"], 30)["auth"]["oauth"]["profiles"]
            modes = [p for p in profiles if p.get("provider") == "openai"]
            ready = (bool(modes) and all(p.get("type") == "oauth" for p in modes)
                     and any(p.get("status") in ("ok", "expiring") for p in modes))
            return {"ok": ready, "detail": "Codex OAuth 已配置" if ready else "请检查 Easel profile 的 Codex OAuth 登录"}
        except (OSError, KeyError, ValueError, subprocess.SubprocessError, MediaError) as exc:
            return {"ok": False, "detail": str(exc)}

    def submit(self, provider, capability, request: ImageRequest):
        if capability != "generate_image" or not request.prompt.strip():
            raise MediaError("生图需要提示词")
        if request.mask or (request.image and not provider["settings"]["supports_edit"]):
            raise MediaError("此订阅实例不支持所请求的编辑方式")
        if not 1 <= request.n <= 4 or request.format not in ("png", "jpeg", "webp"):
            raise MediaError("订阅生图支持 1–4 张，格式为 png/jpeg/webp")
        timeout = request.timeout if request.timeout is not None else 180
        if not 1 <= timeout <= 3600:
            raise MediaError("生图超时需为 1–3600 秒")
        auth = self.probe(provider)
        if not auth["ok"]:
            raise MediaError(auth["detail"])
        output = Path(request.output)
        dest = output.parent if output.suffix else output
        dest.mkdir(parents=True, exist_ok=True)
        model = provider["settings"]["model"]
        args = ["infer", "image", "edit" if request.image else "generate",
                "--model", model, "--prompt", request.prompt, "--count", str(request.n),
                "--output-format", request.format, "--size", request.size, "--timeout-ms", str(int(timeout * 1000))]
        if request.image:
            args.extend(["--file", str(request.image.resolve())])
        if request.quality:
            args.extend(["--quality", request.quality])
        with tempfile.TemporaryDirectory(dir=dest) as temp:
            stage = Path(temp).resolve()
            try:
                result = self._run([*args, "--output", str(stage / ("result." + request.format))],
                                   timeout * request.n + 30)
            except subprocess.TimeoutExpired:
                raise MediaError("OpenClaw 生图超时，任务状态未知，请勿自动重交") from None
            files = result.get("outputs", [])
            if len(files) != request.n:
                raise MediaError("OpenClaw 返回的图片数量与请求不符")
            moves = []
            for index, item in enumerate(files, start=1):
                source = Path(item["path"]).resolve()
                if source.parent != stage:
                    raise MediaError("OpenClaw 返回了意外的输出位置")
                filename = output.stem if output.suffix else "image"
                if request.n > 1 or not output.suffix:
                    filename += f"-{index}"
                path = dest / f"{filename}.{request.format}"
                with Image.open(source) as im:
                    im.load()
                    encoded = stage / f"validated-{index}"
                    (im.convert("RGB") if request.format == "jpeg" else im).save(encoded, format=request.format.upper())
                moves.append((encoded, path))
            for encoded, path in moves:
                os.replace(encoded, path)
        return {"provider": provider["id"], "model": model, "outputs": [str(path) for _, path in moves],
                "ignoredOverrides": result.get("ignoredOverrides", [])}
