"""Send a content-free completion notice to the device that submitted a turn."""
import asyncio
import base64
import json
import logging
import os
from pathlib import Path
import re
import tempfile
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from pydantic import BaseModel, Field
import requests

from easel.direct_api import read_settings
from easel.timeouts import TIMEOUT_WEB_PUSH

logger = logging.getLogger(__name__)
# The endpoint is supplied by the client. Never let it choose an arbitrary host.
ENDPOINT = re.compile(
    r'https://(?:web\.push\.apple\.com|fcm\.googleapis\.com|updates\.push\.services\.mozilla\.com)'
    r'/[A-Za-z0-9_./:=-]+'
)


class PushKeys(BaseModel):
    p256dh: str = Field(max_length=128)
    auth: str = Field(max_length=64)


class Subscription(BaseModel):
    endpoint: str = Field(max_length=2048)
    keys: PushKeys


def _key_path(root: Path) -> Path:
    return root / '.web-push' / 'vapid.pem'


def public_key(root: Path) -> str:
    """Publish one private key atomically, even on concurrent first visits."""
    path = _key_path(root)
    if not path.exists():
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        key = ec.generate_private_key(ec.SECP256R1())
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
            tmp.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                        serialization.NoEncryption()))
        try:
            os.link(tmp.name, path)
        except FileExistsError:
            pass
        finally:
            os.unlink(tmp.name)
    key = serialization.load_pem_private_key(path.read_bytes(), password=None)
    raw = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return base64.urlsafe_b64encode(raw).rstrip(b'=').decode('ascii')


class _PushSession(requests.Session):
    def post(self, url, **kwargs):
        return super().post(url, allow_redirects=False, **kwargs)


def _send(root: Path, subscription: Subscription, session_id: str, turn_id: str):
    from pywebpush import webpush

    if not ENDPOINT.fullmatch(subscription.endpoint) or not _key_path(root).is_file():
        return
    with _PushSession() as client:
        client.trust_env = False
        webpush(
            subscription_info=subscription.model_dump(),
            data=json.dumps({'type': 'chat-complete', 'session': session_id, 'turn': turn_id}),
            vapid_private_key=str(_key_path(root)), vapid_claims={'sub': subject(root)},
            timeout=TIMEOUT_WEB_PUSH, ttl=3600, requests_session=client,
        )


def subject(root: Path) -> str:
    url = urlsplit(read_settings(root / '.env').get('EASEL_PUBLIC_URL', ''))
    if url.scheme != 'https' or not url.hostname or '.' not in url.hostname:
        raise ValueError('Web Push requires EASEL_PUBLIC_URL')
    return 'https://' + url.hostname


async def notify(root: Path, subscription: Subscription, session_id: str, turn_id: str):
    try:
        await asyncio.to_thread(_send, root, subscription, session_id, turn_id)
    except Exception as exc:
        # Exceptions from HTTP clients may contain the secret push endpoint.
        status = getattr(getattr(exc, 'response', None), 'status_code', None)
        logger.warning('Chat completion push failed (%s, status=%s)', type(exc).__name__, status)
