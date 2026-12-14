"""No models, credentials or platform requests. Exercise the actual server path."""
import asyncio
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path

import pytest

from easel import account_scope, hermes_history
from easel.commands.hermes_handoff import prepare
from easel.conversations import Conversations, Conflict
from easel.harnesses.base import HarnessError
from easel.harnesses.store import bind
from web import app as web


@pytest.fixture
def legacy(tmp_path, monkeypatch):
    sessions = tmp_path / 'outputs/_sessions'
    sessions.mkdir(parents=True)
    (tmp_path / 'profiles/painting').mkdir(parents=True)
    monkeypatch.setattr(web, 'OUTPUTS_DIR', sessions.parent)
    monkeypatch.setattr(web, 'SESSIONS_DIR', sessions)
    monkeypatch.setattr(web, '_harness_settings', lambda: dict(runtime='hermes', models={}, sandbox='workspace-write'))
    monkeypatch.setattr(web, 'profile_exists', lambda p: p == 'painting')
    monkeypatch.setattr(web, 'PROJECT_ROOT', tmp_path)
    db = Conversations(sessions / 'conversations.sqlite')
    data = dict(id='shared_first', title='t', created=1, persona='painting', sessionKey='first',
                messages=[dict(role='user', content='old request', agentContent='NEVER REPLAY'),
                          dict(role='assistant', content='old answer', thinking='HIDDEN',
                               attachments=[{'path': 'project/plot.png', 'name': 'plot'}])])
    db.create(data, importing=True)
    db.create({**data, 'id': 'shared_deleted'})
    db.delete('shared_deleted', 1)
    (sessions / 'first.transport').write_text('http')
    return db


def test_registration_is_atomic_fingerprinted_and_idempotent(legacy, tmp_path):
    before = legacy.get('shared_first')
    trial = prepare(tmp_path)
    assert trial['total'] == 1
    with pytest.raises(HarnessError):
        prepare(tmp_path, apply=True, expected='stale')
    with pytest.raises(web.HTTPException):
        web._shared_backend('first', 'shared_first')
    prepare(tmp_path, apply=True, expected=trial['fingerprint'])
    assert prepare(tmp_path)['registered'] == 1
    assert legacy.get('shared_first') == before
    assert web._shared_backend('first', 'shared_first') == 'hermes'
    for wrong in ('shared_deleted', None):
        with pytest.raises(web.HTTPException):
            web._shared_backend('first', wrong)
    with pytest.raises(HarnessError):
        bind_conflict(tmp_path)


def bind_conflict(root):
    bind(root / 'outputs/_sessions', 'first', 'openclaw', 'legacy')
    bind(root / 'outputs/_sessions', 'first', 'hermes', 'new')


def test_unverified_owners_and_unfinished_are_rejected(legacy, tmp_path):
    bind(tmp_path / 'outputs/_sessions', 'first', 'codex', 'other')
    with pytest.raises(HarnessError):
        prepare(tmp_path)


def test_resume_retry_and_restart_on_real_server_path(legacy, tmp_path, monkeypatch):
    prepare(tmp_path, apply=True, expected=prepare(tmp_path)['fingerprint'])
    seen = []

    class Fake:
        async def run(self, request, emit, ask, bind):
            seen.append(request)
            native = request.native_id or f'native-{len(seen)}'
            bind(native)
            request.before_prompt(native)
            emit('token', 'result-' + str(len(seen)))

    monkeypatch.setattr(web.harnesses, 'adapter', lambda runtime: Fake())
    async def chat(turn, text, truncate=None):
        req = web.ChatRequest(message=text, turnId=turn, sessionId='first',
                              conversationId='shared_first', persona='wrong',
                              revision=legacy.get('shared_first')['revision'], truncateAt=truncate)
        result = await web.api_chat(req)
        assert result['response'] == 'result-' + str(len(seen))

    asyncio.run(chat('t1', 'current text'))
    assert seen[0].env['EASEL_ACCOUNT_PERSONA'] == 'painting'
    assert seen[0].prompt.count('old request') == seen[0].prompt.count('current text') == 1
    assert 'project/plot.png' in seen[0].prompt
    assert 'HIDDEN' not in seen[0].prompt and 'NEVER REPLAY' not in seen[0].prompt
    asyncio.run(chat('t2', 'continue'))
    assert seen[1].native_id == 'native-1'
    assert 'old request' not in seen[1].prompt
    asyncio.run(chat('t3', 'replacement', 2))
    assert not seen[2].native_id
    assert 'old request' in seen[2].prompt and 'current text' not in seen[2].prompt
    assert 'result-2' not in seen[2].prompt
    assert legacy.get('shared_first')['historyEpoch'] == 1
    with pytest.raises(web.HTTPException):
        asyncio.run(chat('t3', 'duplicate'))
    assert len(seen) == 3
    assert (tmp_path / 'outputs/_sessions/first.transport').read_text() == 'http'


def test_unknown_submission_cannot_replay(legacy, tmp_path):
    prepare(tmp_path, apply=True, expected=prepare(tmp_path)['fingerprint'])
    msg = {'role': 'user', 'content': 'text'}
    legacy.begin('shared_first', 1, 'turn', msg, '', hermes=True)
    hermes_history.advance(legacy, 'shared_first', 'turn', 'n')
    with pytest.raises(HarnessError):
        hermes_history.advance(legacy, 'shared_first', 'turn', 'different', submit=True)
    hermes_history.advance(legacy, 'shared_first', 'turn', 'n', submit=True)
    legacy.recover(tmp_path / 'no-jobs')
    with pytest.raises(HarnessError):
        legacy.begin('shared_first', 3, 'next', msg, '', hermes=True)
    legacy.begin('shared_first', 3, 'retry', msg, '', 2, hermes=True)
    assert hermes_history.context(legacy, 'shared_first', 'first', 'painting', 'retry')[0] == ''
    with pytest.raises(Conflict):
        legacy.begin('shared_first', 3, 'race', msg, '', hermes=True)


def test_daemon_tool_uses_bound_session_not_another_tabs_env(tmp_path, monkeypatch):
    monkeypatch.setattr(account_scope, 'PROJECT_ROOT', tmp_path)
    monkeypatch.delenv('EASEL_ACCOUNT_PERSONA', raising=False)
    monkeypatch.setattr(account_scope, 'current_persona', __import__('contextvars').ContextVar('persona', default=None))
    for key, name in [('one', 'A'), ('two', 'B'), ('general', '')]:
        account_scope.bind_hermes(tmp_path, key, name)
    for key, name in [('one', 'A'), ('two', 'B'), ('general', ''), ('one', 'A')]:
        monkeypatch.setenv('HERMES_SESSION_ID', key)
        assert account_scope.persona() == name
        assert account_scope.browser_base('/wrong') != Path('/wrong')
    monkeypatch.setenv('EASEL_ACCOUNT_PERSONA', 'B')
    with pytest.raises(ValueError):
        account_scope.persona()
    monkeypatch.delenv('EASEL_ACCOUNT_PERSONA')
    account_scope.invalidate(tmp_path, 'A')
    with pytest.raises(ValueError):
        account_scope.persona()
    monkeypatch.setenv('HERMES_SESSION_ID', 'unbound')
    with pytest.raises(ValueError):
        account_scope.persona()
    with pytest.raises(ValueError):
        account_scope.bind_hermes(tmp_path, 'one', 'B')


def test_publisher_rejects_another_account_and_stale_preview(legacy, tmp_path, monkeypatch):
    script = Path(__file__).resolve().parents[1] / 'skills/builtin/skill-wechat-publisher/scripts/config.py'
    spec = spec_from_file_location('test_wechat_config', script)
    cfg = module_from_spec(spec)
    spec.loader.exec_module(cfg)
    monkeypatch.setenv('EASEL_MANAGED_ACCOUNT', '1')
    monkeypatch.setenv('EASEL_ACCOUNT_PERSONA', '')
    monkeypatch.setattr(cfg, '_load_config_yaml', lambda: {'default': 'other', 'accounts': {
        'web': {'app_id': 'synthetic', 'app_secret': 'synthetic'}, 'other': {}}})
    assert cfg.get_config()['account_key'] == 'web'
    with pytest.raises(cfg.ConfigError):
        cfg.set_account('other')
    version = web._account_version('wechat-oa')
    web._account_changed('wechat-oa')
    with pytest.raises(web.HTTPException, match='变化'):
        web._check_publish_target('wechat-oa', version)
