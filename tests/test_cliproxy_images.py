"""Offline coverage of CLIProxy's interchangeable Nano Banana backends."""
import base64
import io
import json
import sys
from email.parser import BytesParser
from email.policy import default
from pathlib import Path

import httpx
import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "integrations/media-adapters/src"))
sys.path.insert(0, str(ROOT / "skills/shared/scripts"))
import ai_image
from easel_media_adapters import ImageRequest, MediaError, MediaRuntime


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    monkeypatch.setenv("EASEL_MEDIA_CONFIG", str(tmp_path / "media.json"))
    monkeypatch.setenv("EASEL_MEDIA_TEST_KEY", "test-proxy-key")
    monkeypatch.delenv("GEMINI_IMAGE_API_KEY", raising=False)
    rt = MediaRuntime()
    rt.save_provider(dict(id="chat", name="GPT", adapter="codex-image"), ["image"])
    rt.save_provider(dict(id="proxy", name="Proxy", adapter="cliproxy-nano-banana", settings={
        "base_url": "https://proxy.test/v1/", "api_key_env": "EASEL_MEDIA_TEST_KEY",
    }), ["image_edit"])
    return rt


def respond(monkeypatch, body, status=200):
    calls = []

    def handle(req):
        calls.append(req)
        return httpx.Response(status, json=body)

    transport = httpx.MockTransport(handle)
    real_client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: real_client(transport=transport, **kw))
    return calls


def encoded(size, fmt="PNG"):
    buf = io.BytesIO()
    im = Image.new("RGBA", size, (255, 0, 0, 128))
    (im.convert("RGB") if fmt == "JPEG" else im).save(buf, fmt)
    return base64.b64encode(buf.getvalue()).decode()


def test_default_edit_minimal_response(runtime, monkeypatch, tmp_path, capsys):
    src = tmp_path / "poster.png"
    original = base64.b64decode(encoded((64, 40)))
    src.write_bytes(original)
    calls = respond(monkeypatch, {"data": [{"b64_json": encoded((2496, 1664))}]})
    assert ai_image.run_media_instance(ai_image.parse_args([
        "img2img", "--image", str(src), "-o", str(src), "--prompt", "换背景",
    ]))
    req, = calls
    assert str(req.url) == "https://proxy.test/v1/images/edits"
    assert req.headers["authorization"] == "Bearer test-proxy-key"
    assert "x-goog-api-key" not in req.headers
    form = BytesParser(policy=default).parsebytes(
        f"Content-Type: {req.headers['content-type']}\r\n\r\n".encode() + req.content)
    parts = {p.get_param("name", header="content-disposition"): p for p in form.iter_parts()}
    pic = parts.pop("image")
    assert pic.get_content_type() == "image/png"
    assert Image.open(io.BytesIO(pic.get_payload(decode=True))).size == (64, 40)
    assert {k: p.get_payload(decode=True).decode() for k, p in parts.items()} == {
        "model": "nano-banana-3", "image_size": "1K", "prompt": "换背景", "response_format": "b64_json"}
    assert src.read_bytes() == original
    with Image.open(tmp_path / "poster-v2.png") as saved:
        assert saved.size == (1024, 683)
        assert saved.getchannel("A").getextrema() == (128, 128)
    report = capsys.readouterr().out
    assert "2496x1664" in report and "1024x683" in report and "test-proxy-key" not in report
    assert runtime.resolve("image")[0]["id"] == "chat"


@pytest.mark.parametrize("size,tier,received,expected", [
    ("1536x1024", "1k", (2496, 1664), (1536, 1024)),
    ("3:2", "2k", (1536, 1024), (1536, 1024)),
    ("3:2", "1k", (2048, 2048), (1024, 1024)),
])
def test_generation_uses_bytes_and_bounds(runtime, tmp_path, monkeypatch, size, tier, received, expected):
    calls = respond(monkeypatch, {"data": [{"b64_json": "PHN2Zy8+"}, {
        "b64_json": encoded(received, "JPEG"), "output_format": "png", "size": "16x16",
    }]})
    target = tmp_path / "result.webp"
    result = runtime.submit("image", "generate_image", ImageRequest(
        "paint", target, size=size, resolution=tier, format="webp"), "proxy")
    req, = calls
    assert req.url.path == "/v1/images/generations"
    assert json.loads(req.content) == {"prompt": "paint", "model": "nano-banana-3",
                                      "image_size": tier.upper(), "aspect_ratio": "3:2",
                                      "response_format": "b64_json"}
    with Image.open(target) as im:
        assert im.size == expected and im.format == "WEBP"
    assert result["actualSizes"] == ["%dx%d" % expected]


@pytest.mark.parametrize("status,body", [
    (200, {"data": []}), (200, {"data": [{"b64_json": "???"}]}),
    (200, {"data": [{"b64_json": "YWJj"}]}), (200, {"data": [{"url": "https://other.test/"}]}),
    (200, {"error": "private", "data": [{"b64_json": encoded((8, 8))}]}),
    (403, {"error": "private"}),
])
def test_failure_no_retry_or_overwrite(runtime, tmp_path, monkeypatch, status, body):
    calls = respond(monkeypatch, body, status)
    src = tmp_path / "photo.png"
    original = base64.b64decode(encoded((32, 32)))
    src.write_bytes(original)
    with pytest.raises(MediaError) as error:
        runtime.submit("image", "generate_image", ImageRequest("edit", src, image=src))
    assert len(calls) == 1 and "private" not in str(error.value)
    assert src.read_bytes() == original and not (tmp_path / "photo-v2.png").exists()
