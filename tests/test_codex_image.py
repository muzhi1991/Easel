import sys
from pathlib import Path

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "integrations/media-adapters/src"))
from easel_media_adapters import ImageRequest, MediaError
from easel_media_adapters.codex_image import CodexImageAdapter


def test_subscription_edit_returns_project_artifact(tmp_path, monkeypatch):
    adapter = CodexImageAdapter()
    source = tmp_path / "input.png"
    Image.new("RGB", (8, 8)).save(source)
    provider = {"id": "subscription", "settings": {"model": "openai/gpt-image-2", "supports_edit": True}}

    def invoke(args, timeout):
        if args == ["models", "status"]:
            return {"auth": {"oauth": {"profiles": [{"type": "oauth", "provider": "openai", "status": "ok"}]}}}
        assert args[:3] == ["infer", "image", "edit"]
        assert args[args.index("--file") + 1] == str(source)
        dest = Path(args[args.index("--output") + 1])
        dest.write_bytes(source.read_bytes())
        return {"outputs": [{"path": str(dest)}]}

    monkeypatch.setattr(adapter, "_run", invoke)
    output = tmp_path / "edited.webp"
    result = adapter.submit(provider, "generate_image", ImageRequest("draw", output, image=source, format="webp"))
    assert result["outputs"] == [str(output)]
    with Image.open(output) as im:
        assert im.format == "WEBP"


def test_api_key_profile_never_submits(tmp_path, monkeypatch):
    adapter = CodexImageAdapter()

    def status_only(args, timeout):
        assert args == ["models", "status"]
        return {"auth": {"oauth": {"profiles": [{"type": "api_key", "provider": "openai", "status": "static"}]}}}

    monkeypatch.setattr(adapter, "_run", status_only)
    with pytest.raises(MediaError, match="OAuth"):
        adapter.submit({"settings": {}}, "generate_image", ImageRequest("draw", tmp_path / "out.png"))
