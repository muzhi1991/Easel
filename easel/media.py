"""Thin Easel seam to the independently installed media adapter package.

No model endpoints or provider-specific logic belong in this module.
"""
from __future__ import annotations

import argparse
import json
import os
import tempfile
from pathlib import Path

from easel.instance import data_root


def runtime():
    try:
        from easel_media_adapters import MediaRuntime
    except ImportError as exc:
        raise RuntimeError("媒体适配包未安装，请运行 .venv/bin/python -m pip install -e integrations/media-adapters") from exc
    from easel.direct_api import read_settings
    from easel.harnesses.store import settings
    root = Path(__file__).resolve().parents[1]
    runtime_id = settings(data_root(root) / 'outputs', read_settings(data_root(root) / '.env'))['runtime']
    from easel.runtime_env import proxy_environment
    env = proxy_environment(dict(os.environ), "127.0.0.1,localhost", env_file=data_root(root) / '.env')
    proxies = {k: v for k, v in env.items() if k.lower() in
               ("http_proxy", "https_proxy", "all_proxy", "no_proxy")}
    return MediaRuntime(agent_runtime=runtime_id, proxy_env=proxies)


def transcribe(source: Path, *, language: str = "auto", provider: str | None = None,
               model: str | None = None, max_line_chars: int = 18) -> dict:
    rt = runtime()  # Produce the installation hint before importing request types.
    from easel_media_adapters import TranscriptionRequest
    if not 1 <= max_line_chars <= 200:
        raise ValueError("max_line_chars 需介于 1 和 200")
    return rt.submit("transcribe", "transcribe",
                            TranscriptionRequest(Path(source), language, model, max_line_chars), provider)


def recognize_text(source: Path, *, provider: str | None = None) -> dict:
    rt = runtime()
    from easel_media_adapters import OCRRequest
    return rt.submit("ocr", "recognize_text", OCRRequest(Path(source)), provider)


def video_provider(provider: str | None = None) -> tuple[dict, dict]:
    instance, adapter = runtime().resolve("video", provider)
    describe = getattr(adapter, "capabilities", None)
    return instance, describe(instance) if describe else {}


def generate_video(prompt: str, output: Path, *, provider: str | None = None, **options) -> dict:
    rt = runtime()
    from easel_media_adapters import VideoRequest
    return rt.submit("video", "generate_video", VideoRequest(prompt, Path(output), **options), provider)


def generate_image(prompt: str, output: Path, *, provider: str | None = None, **options) -> dict:
    rt = runtime()
    from easel_media_adapters import ImageRequest
    return rt.submit("image", "generate_image", ImageRequest(prompt, Path(output), **options), provider)


def generate_speech(text: str, output: Path, *, provider: str | None = None,
                    voice: str | None = None, language: str | None = None,
                    instructions: str | None = None) -> dict:
    rt = runtime()
    from easel_media_adapters import SpeechRequest
    return rt.submit("speech", "generate_speech",
                     SpeechRequest(text, Path(output), voice, language, instructions), provider)


def music_provider(provider: str | None = None) -> tuple[dict, dict]:
    instance, adapter = runtime().resolve("music", provider)
    return instance, adapter.descriptor


def generate_music(prompt: str, output: Path, *, provider: str | None = None, **options) -> dict:
    rt = runtime()
    from easel_media_adapters import MusicRequest
    return rt.submit("music", "generate_music", MusicRequest(prompt, Path(output), **options), provider)


def speech_voices(provider: str | None = None) -> list[str]:
    instance, adapter = runtime().resolve("speech", provider)
    method = getattr(adapter, "voices", None)
    if not method:
        raise RuntimeError("此语音供应商不支持音色查询")
    return method(instance)


def write_transcript(result: dict, path: Path) -> None:
    """Never leave a partial transcript if recognition/alignment fails."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".transcript-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as out:
            json.dump(result, out, ensure_ascii=False, indent=2)
            out.write("\n")
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Easel 统一媒体入口")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("providers", help="显示适配器、实例和默认配置")
    probe = sub.add_parser("probe", help="连接探活（不代表效果验证）")
    probe.add_argument("provider")
    task = sub.add_parser("transcribe")
    task.add_argument("--src", required=True)
    task.add_argument("--out", required=True)
    task.add_argument("--lang", default="auto")
    task.add_argument("--provider")
    task.add_argument("--model")
    task.add_argument("--max-line-chars", type=int, default=18)
    args = parser.parse_args()
    try:
        if args.command == "providers":
            print(json.dumps({"adapters": runtime().describe(), **runtime().load()}, ensure_ascii=False, indent=2))
        elif args.command == "probe":
            result = runtime().probe(args.provider)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result["ok"] else 1
        else:
            result = transcribe(Path(args.src), language=args.lang, provider=args.provider, model=args.model,
                                max_line_chars=args.max_line_chars)
            write_transcript(result, Path(args.out))
            print(f"转写完成：{len(result['segments'])} 段，provider={result['provider']}，{args.out}")
            for note in result.get("warnings", []):
                print(f"警告：{note}")
        return 0
    except (RuntimeError, ValueError, OSError) as exc:
        print(f"媒体任务失败：{exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
