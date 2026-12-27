"""No network or actual push subscriptions used in these tests."""
import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sys

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
import pytest
import requests

from easel import web_push

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'web'))
import app as web


@pytest.fixture
def device(tmp_path, monkeypatch):
    monkeypatch.setenv('EASEL_PUBLIC_URL', 'https://easel.example:8443')
    monkeypatch.setattr(web, 'ENV_FILE', tmp_path / '.env')
    monkeypatch.setattr(web, 'SESSIONS_DIR', tmp_path / 'sessions')
    public = ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    def encode(value):
        return base64.urlsafe_b64encode(value).decode().rstrip('=')
    return web_push.Subscription(endpoint='https://web.push.apple.com/test-subscription',
                                 keys={'p256dh': encode(public), 'auth': encode(os.urandom(16))})


def test_public_key_persistent_private_and_encrypted_delivery(tmp_path, device, monkeypatch):
    with ThreadPoolExecutor(max_workers=4) as pool:
        keys = list(pool.map(web_push.public_key, [tmp_path] * 8))
    assert len(set(keys)) == 1
    if os.name == 'posix':
        assert not web_push._key_path(tmp_path).stat().st_mode & 0o077
    response = TestClient(web.app, base_url='http://localhost:7860').get('/api/push/public-key')
    assert response.json() == {'key': keys[0]}
    assert len(base64.urlsafe_b64decode(keys[0] + '=')) == 65

    calls = []
    def send(self, request, **kwargs):
        calls.append((request, kwargs))
        response = requests.Response()
        response.status_code = 201
        response._content = b''
        return response
    monkeypatch.setattr(requests.Session, 'send', send)
    web_push._send(tmp_path, device, 'shared_private', 'turn1')
    assert len(calls) == 1
    request, options = calls[0]
    assert request.url == device.endpoint and not options['allow_redirects']
    assert request.headers['Content-Encoding'] == 'aes128gcm'
    assert request.headers['Authorization'].startswith('vapid ')
    assert b'shared_private' not in request.body
    for endpoint in ['http://web.push.apple.com/path', 'https://web.push.apple.com@localhost/path',
                     'https://web.push.apple.com.evil.example/path', 'https://127.0.0.1/path']:
        web_push._send(tmp_path, device.model_copy(update={'endpoint': endpoint}), 'id', 'turn')
    assert len(calls) == 1


@pytest.mark.parametrize('outcome', ['success', 'error', 'exception', 'disabled'])
@pytest.mark.parametrize('side', [False, True])
def test_once_per_turn_without_browser_or_replay(tmp_path, device, monkeypatch, outcome, side):
    web._conversations().create(dict(id='shared_phone', title='private', created=1))
    target = web._conversations().derive('shared_phone', 5, revision=1) if side else web._conversations().get('shared_phone')
    monkeypatch.setattr(web, '_shared_backend', lambda *_: 'api')
    monkeypatch.setattr(web, '_harness_settings', lambda: {})
    monkeypatch.setattr(web, '_direct_chat_content', lambda req: (req.message, 'system'))
    pushes = []
    def send(root, sub, session, turn):
        pushes.append((sub, session, turn))
        raise OSError('offline')
    monkeypatch.setattr(web_push, '_send', send)
    async def run(req, sk, content, system, emit, *, run):
        assert req.pushSubscription is None
        if outcome == 'exception':
            raise RuntimeError('model stopped')
        emit('error' if outcome == 'error' else 'token', 'private result')
    monkeypatch.setattr(web, '_run_direct_chat', run)
    async def scenario():
        req = web.ChatRequest(message='private question', sessionId=target['agentSessionId'], conversationId=target['id'],
                              turnId='turn1', revision=1, pushSubscription=None if outcome == 'disabled' else device)
        assert 'pushSubscription' not in req.model_dump()
        await web.api_chat_stream(req)  # Disconnect without consuming the stream.
        results = await asyncio.gather(*list(web._BG_TASKS), return_exceptions=True)
        assert any(isinstance(r, RuntimeError) for r in results) == (outcome == 'exception')
        await asyncio.gather(*list(web._PUSH_TASKS))
        with pytest.raises(web.HTTPException) as exc:
            await web.api_chat_stream(req)
        assert exc.value.status_code == 409
    asyncio.run(scenario())
    assert pushes == ([] if outcome == 'disabled' else [(device, target['id'], 'turn1')])
    data = web._conversations().get(target['id'])
    assert len(data['messages']) == 2 and device.endpoint not in json.dumps(data)
