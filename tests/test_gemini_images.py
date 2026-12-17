"""Offline Gemini, editing defaults, and per-conversation references."""
import asyncio
import base64
import io
import json
from pathlib import Path
import sys

import httpx
import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'integrations/media-adapters/src'))
sys.path.insert(0, str(ROOT / 'skills/shared/scripts'))
import ai_image
from easel.hermes_history import image_context
from easel_media_adapters import ImageRequest, MediaError, MediaRuntime, gemini_image


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    monkeypatch.setenv('EASEL_MEDIA_CONFIG', str(tmp_path / 'instances.json'))
    monkeypatch.setenv('GEMINI_IMAGE_API_KEY', 'private-test-key')
    rt = MediaRuntime()
    rt.save_provider(dict(id='chat', name='GPT', adapter='codex-image'), ['image'])
    rt.save_provider(dict(id='banana', name='Google', adapter='gemini-image'), ['image_edit'])
    return rt


def png():
    data = io.BytesIO()
    Image.new('RGB', (48, 32), 'red').save(data, 'PNG')
    return data.getvalue()


def mock_api(monkeypatch, handler):
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(gemini_image, 'client', lambda settings: httpx.Client(transport=transport))


def test_end_to_end_cli_edit(runtime, tmp_path, monkeypatch, capsys):
    original = tmp_path / 'poster.png'
    original.write_bytes(png())
    calls = []

    def handle(request):
        assert str(request.url) == 'https://generativelanguage.googleapis.com/v1beta/models/gemini-nano-banana-3:generateContent'
        assert request.headers['x-goog-api-key'] == 'private-test-key'
        body = json.loads(request.content)
        assert 'private-test-key' not in str(body)
        ref, prompt = body['contents'][0]['parts']
        assert Image.open(io.BytesIO(base64.b64decode(ref['inlineData']['data']))).size == (48, 32)
        assert prompt == {'text': '改日期'}
        calls.append(body['generationConfig']['imageConfig'])
        return httpx.Response(200, json={'candidates': [{'content': {'parts': [
            {'thought': True, 'inlineData': {}}, {'text': 'ok'}, ref,
        ]}}]})

    mock_api(monkeypatch, handle)
    for extra in ([], ['--resolution', '2k', '--size', '3:2']):
        assert ai_image.run_media_instance(ai_image.parse_args([
            'img2img', '--prompt', '改日期', '--image', str(original), '-o', str(original), *extra]))
    assert calls == [{'imageSize': '1K'}, {'aspectRatio': '3:2', 'imageSize': '2K'}]
    assert original.read_bytes() == png()
    assert sorted(p.name for p in tmp_path.glob('*.png')) == ['poster-v2.png', 'poster-v3.png', 'poster.png']
    assert 'private-test-key' not in capsys.readouterr().out
    assert 'private-test-key' not in runtime.path.read_text()


def test_explicit_selection_reference_and_follow_default(runtime, tmp_path, monkeypatch, capsys):
    for options, expected in [([], 'chat'), (['--edit'], 'banana'), (['--edit', '--provider', 'chat'], 'chat')]:
        ai_image.run_media_instance(ai_image.parse_args(['check', *options]))
        assert json.loads(capsys.readouterr().out)['provider'] == expected
    from easel_media_adapters.codex_image import CodexImageAdapter
    monkeypatch.setattr(CodexImageAdapter, 'submit', lambda self, p, c, r: p['id'])
    src = tmp_path / 'photo.png'
    for opts, pid in [({}, None), ({'image': src}, 'chat'), ({'image': src, 'reference_only': True}, None)]:
        assert runtime.submit('image', 'generate_image', ImageRequest('p', tmp_path / 'out.png', **opts), pid) == 'chat'
    with pytest.raises(MediaError, match='默认'):
        runtime.remove_provider('banana')
    with pytest.raises(MediaError):
        runtime.save_provider(dict(id='banana', name='Google', adapter='gemini-image', settings={'supports_edit': False}))
    with pytest.raises(MediaError):
        runtime.save_provider(dict(id='bad', name='bad', adapter='codex-image', settings={'supports_edit': False}), ['image_edit'])
    from web.app import api_clear_image_editor
    assert asyncio.run(api_clear_image_editor())['defaults'] == {'image': 'chat'}
    assert runtime.resolve('image', editing=True)[0]['id'] == 'chat'
    runtime.remove_provider('banana')


@pytest.mark.parametrize('status', [200, 403, 429, 500])
def test_failed_edit_never_resubmits_or_leaks(runtime, tmp_path, monkeypatch, status):
    calls = []

    def handle(request):
        calls.append(request.url.host)
        return httpx.Response(status, json={'error': 'private-test-key', 'candidates': []})

    mock_api(monkeypatch, handle)
    ref = tmp_path / 'photo.png'
    ref.write_bytes(png())
    with pytest.raises(MediaError) as error:
        runtime.submit('image', 'generate_image', ImageRequest('p', ref, image=ref))
    assert 'private-test-key' not in str(error.value)
    assert calls == ['generativelanguage.googleapis.com']
    assert ref.read_bytes() == png() and not (tmp_path / 'photo-v2.png').exists()


def test_key_source_and_fixed_endpoint(runtime, tmp_path, monkeypatch):
    monkeypatch.delenv('GEMINI_IMAGE_API_KEY')
    monkeypatch.setattr(Path, 'home', lambda: tmp_path)
    key = tmp_path / '.config/hermes/gemini-image.env'
    key.parent.mkdir(parents=True)
    key.write_text('GEMINI_IMAGE_API_KEY=local-only\n')
    key.chmod(0o644)
    with pytest.raises(MediaError):
        gemini_image._api_key()
    key.chmod(0o600)
    assert gemini_image._api_key() == 'local-only'
    for settings in ({'model': 'https://other.test'}, {'base_url': 'https://other.test'}, {'api_key_env': 'OTHER'}):
        with pytest.raises(MediaError):
            runtime.validate(dict(id='x', name='x', adapter='gemini-image', settings=settings))


def test_recent_deliveries_only_from_assistant(tmp_path):
    for name in ('咖啡/1.png', '咖啡/2.png', '咖啡/3.png', '_inbox/x.png', 'other/4.png'):
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(png())
    (tmp_path / '咖啡/link.png').symlink_to(tmp_path / 'other/4.png')
    history = [
        {'role': 'assistant', 'content': '![原图](outputs/咖啡/1.png)'},
        {'role': 'assistant', 'content': '![新图](/api/media/%E5%92%96%E5%95%A1/2.png) ![对照](outputs/咖啡/3.png)'},
        {'role': 'assistant', 'content': '![x](outputs/_inbox/x.png) ![x](outputs/咖啡/link.png) ![no](outputs/咖啡/../other/4.png)'},
        {'role': 'user', 'content': '![x](outputs/other/4.png)'},
    ]
    context = image_context(history, tmp_path)
    assert context.index('2.png') < context.index('3.png') < context.index('1.png')
    assert not any(s in context for s in ('link.png', '_inbox', 'other'))
    assert not image_context([], tmp_path)
