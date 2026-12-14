"""Generate project artifacts with the Easel profile's Codex subscription."""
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

    def __init__(self, agent_runtime="", proxy_env=None):
        self.proxy_env = proxy_env or {}
        self.hermes = agent_runtime == "hermes"

    def _hermes(self, payload, timeout):
        root = Path(os.getenv("HERMES_HOME") or "~/.hermes").expanduser()
        if root.parent.name == "profiles":
            root = root.parents[1]
        home = root / "profiles" / "easel"
        python = root / "hermes-agent" / "venv" / "bin" / "python"
        if not python.is_file() or not (home / "config.yaml").is_file():
            raise MediaError("缺少 Hermes 运行环境或 easel profile")
        env = {k: v for k, v in os.environ.items() if k.upper() in
               ("HOME", "PATH", "LANG", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY")}
        if self.proxy_env:
            env = {k: v for k, v in env.items() if not k.upper().endswith("_PROXY")}
            env.update({k: v for k, v in self.proxy_env.items()
                        if k.upper() in ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY")})
        worker = Path(__file__).with_name("hermes_image_worker.py")
        proc = subprocess.run([str(python), "-I", str(worker)],
                              env={**env, "HERMES_HOME": str(home)}, timeout=timeout,
                              text=True, input=json.dumps(payload), capture_output=True)
        try:
            result = json.loads(proc.stdout.strip().splitlines()[-1])
        except (IndexError, ValueError):
            raise MediaError("Hermes 生图插件未返回有效结果，请检查插件和授权") from None
        if proc.returncode or not result.get("ok"):
            raise MediaError(result.get("detail") or "Hermes 生图失败")
        return result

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
            if self.hermes:
                return self._hermes({"probe": True}, 30)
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
                if self.hermes:
                    result = self._hermes({
                        "count": request.n, "stage": str(stage), "prompt": request.prompt,
                        "size": request.size, "quality": request.quality,
                        "reference": str(request.image.resolve()) if request.image else None,
                    }, timeout * request.n + 30)
                else:
                    result = self._run([*args, "--output", str(stage / ("result." + request.format))],
                                       timeout * request.n + 30)
            except subprocess.TimeoutExpired:
                raise MediaError("订阅生图超时，任务状态未知，请勿自动重交") from None
            files = result.get("outputs", [])
            if len(files) != request.n:
                raise MediaError("订阅生图返回的图片数量与请求不符")
            moves = []
            dimensions = []
            for index, item in enumerate(files, start=1):
                source = Path(item["path"]).resolve()
                if source.parent != stage:
                    raise MediaError("订阅生图返回了意外的输出位置")
                filename = output.stem if output.suffix else "image"
                if request.n > 1 or not output.suffix:
                    filename += f"-{index}"
                path = dest / f"{filename}.{request.format}"
                with Image.open(source) as im:
                    im.load()
                    dimensions.append(f"{im.width}x{im.height}")
                    encoded = stage / f"validated-{index}"
                    (im.convert("RGB") if request.format == "jpeg" else im).save(encoded, format=request.format.upper())
                moves.append((encoded, path))
            for encoded, path in moves:
                os.replace(encoded, path)
        def matches_size(actual):
            if request.size == "auto":
                return True
            if ":" in request.size:
                w, h = map(int, actual.split("x"))
                x, y = map(int, request.size.split(":"))
                return w * y == h * x
            return actual == request.size.lower()

        return {"provider": provider["id"], "model": model, "outputs": [str(path) for _, path in moves],
                "actualSizes": dimensions, "requestedSize": request.size,
                "ignoredOverrides": result.get("ignoredOverrides", []) + (
                    ["size"] if any(not matches_size(s) for s in dimensions) else [])}
