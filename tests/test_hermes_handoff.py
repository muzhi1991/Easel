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
    monkeypatch.setenv('EASEL_OPENCLAW_STATE_DIR', str(tmp_path / 'old'))
    sessions = tmp_path / 'outputs/_sessions'
    sessions.mkdir(parents=True)
    (tmp_path / 'profiles/painting').mkdir(parents=True)
    monkeypatch.setattr(web, 'OUTPUTS_DIR', sessions.parent)
    monkeypatch.setattr(web, 'SESSIONS_DIR', sessions)
    monkeypatch.setattr(web, '_harness_settings', lambda: dict(runtime='hermes', models={}, sandbox='workspace-write'))
    monkeypatch.setattr(web, 'profile_exists', lambda p: p == 'painting')
    monkeypatch.setattr(web, 'PROJECT_ROOT', tmp_path)
    db = Conversations(sessions / 'conversations.sqlite', profile_exists=web.profile_exists)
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


@pytest.mark.parametrize('runtime', ['openclaw', 'api', 'codex'])
def test_handoff_remains_hermes_owned(legacy, tmp_path, monkeypatch, runtime):
    prepare(tmp_path, apply=True, expected=prepare(tmp_path)['fingerprint'])
    monkeypatch.setattr(web, '_harness_settings', lambda: {'runtime': runtime})
    with pytest.raises(web.HTTPException, match='Hermes'):
        web._shared_backend('first', 'shared_first')


def test_legacy_cli_and_unused_chat(legacy, tmp_path):
    import uuid
    legacy.create(dict(id='shared_unused', title='t', created=1))
    (tmp_path / 'outputs/_sessions/first.transport').unlink()
    directory = tmp_path / 'old/agents/main/sessions'
    directory.mkdir(parents=True)
    (directory / f"{uuid.uuid5(uuid.NAMESPACE_DNS, 'web:first')}.jsonl").touch()
    result = prepare(tmp_path)
    assert result['empty'] == result['openclaw'] == 1
    key = 'x' * 120
    legacy.create(dict(id='shared_' + key, title='t', created=2))
    (tmp_path / 'outputs/_sessions' / (('web_' + key)[:120] + '.json')).write_text('{"status":"running"}')
    with pytest.raises(HarnessError):
        prepare(tmp_path)


def test_failed_before_prompt_rebinds_cleanly(legacy, tmp_path):
    prepare(tmp_path, apply=True, expected=prepare(tmp_path)['fingerprint'])
    msg = {'role': 'user', 'content': 'text'}
    legacy.begin('shared_first', 1, 'turn', msg, '', hermes=True)
    hermes_history.advance(legacy, 'shared_first', 'turn', 'abandoned')
    data = legacy.finish('shared_first', 'turn', {'role': 'assistant', 'content': 'error'},
                         context_complete=False)
    legacy.begin('shared_first', data['revision'], 'next', msg, '', hermes=True)
    native, context = hermes_history.context(legacy, 'shared_first', 'first', 'painting', 'next')
    assert not native and context.count('old request') == 1
    hermes_history.advance(legacy, 'shared_first', 'next', 'fresh')


@pytest.mark.parametrize('scope', ['', 'painting'])
def test_managed_account_cannot_redirect_cookie(legacy, tmp_path, monkeypatch, scope):
    monkeypatch.setattr(account_scope, 'PROJECT_ROOT', tmp_path)
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('HERMES_SESSION_ID', 'isolated')
    monkeypatch.delenv('EASEL_ACCOUNT_PERSONA', raising=False)
    account_scope.bind_hermes(tmp_path, 'isolated', scope)
    target = account_scope.cookie_path(tmp_path)
    assert target == account_scope.cookie_path(tmp_path, target)
    assert (target.parent == tmp_path) == (not scope)
    with pytest.raises(ValueError):
        account_scope.cookie_path(tmp_path, tmp_path / 'unrelated.json')


def test_publish_requires_verified_identity_and_stable_scope(legacy, monkeypatch):
    monkeypatch.setattr(web, '_WHOAMI_CACHE', {})
    monkeypatch.setattr(web, '_WHOAMI_TASKS', {})
    monkeypatch.setattr(web, '_account_logged_in', lambda *args: True)
    platform = 'xiaohongshu'
    with pytest.raises(web.HTTPException, match='身份'):
        web._check_publish_target(platform, web._account_version(platform))

    async def change_during_check(platform, force):
        web._account_changed(platform)
        return dict(name='other', loggedIn=True)

    monkeypatch.setattr(web, '_check_account_whoami', change_during_check)
    with pytest.raises(web.HTTPException, match='核验期间'):
        asyncio.run(web.api_account_whoami(platform, force=True))


def test_hermes_inherited_permission_on_server_continuation(legacy, tmp_path, monkeypatch):
    """Exercise the Web .env, real adapter, session reuse and handoff together."""
    import sys
    from easel.harnesses.hermes import HermesAdapter
    from easel.harnesses.rpc import close_sessions

    prepare(tmp_path, apply=True, expected=prepare(tmp_path)['fingerprint'])
    policy = tmp_path / '.env'
    policy.write_text('EASEL_HERMES_AUTO_APPROVE=1\n')
    monkeypatch.delenv('EASEL_HERMES_AUTO_APPROVE', raising=False)
    monkeypatch.setattr(web, 'ENV_FILE', policy)
    fixture = Path(__file__).parent / 'fixtures' / 'harness_rpc.py'
    command = (sys.executable, str(fixture), 'hermes', '--fake-mode=hermes-tools')
    monkeypatch.setattr(HermesAdapter, 'launch_command', lambda self: command)
    asked = []

    async def choose(_key, questions, _emit):
        asked.append(questions[0]['header'])
        return {'permission': ['2. Deny']}

    async def chat(number):
        req = web.ChatRequest(message='hello', sessionId='first', turnId=f'test{number}',
                              conversationId='shared_first', revision=legacy.get('shared_first')['revision'])
        stream = await web.api_chat_stream(req)
        events = [event async for event in stream.body_iterator]
        assert not any(e['event'] == 'error' for e in events)
        assert ''.join(json.loads(e['data']) for e in events if e['event'] == 'token') == '你好'

    async def scenario():
        try:
            await chat(1)
            await chat(2)
            assert not asked
            policy.write_text('EASEL_HERMES_AUTO_APPROVE=0\n')
            await chat(3)
            assert asked == ['执行授权'] * 3
        finally:
            await close_sessions()

    monkeypatch.setattr(web, '_harness_ask', choose)
    asyncio.run(scenario())


@pytest.mark.parametrize('lose_done', [False, True])
def test_tool_only_end_turn_keeps_hermes_ready(legacy, tmp_path, monkeypatch, lose_done):
    import sys
    from easel.harnesses.hermes import HermesAdapter
    from easel.harnesses.rpc import close_sessions

    prepare(tmp_path, apply=True, expected=prepare(tmp_path)['fingerprint'])
    fixture = Path(__file__).parent / 'fixtures' / 'harness_rpc.py'
    command = (sys.executable, str(fixture), 'hermes', '--fake-mode=hermes-tool-only')
    monkeypatch.setattr(HermesAdapter, 'launch_command', lambda self: command)
    monkeypatch.setattr(web, 'ENV_FILE', tmp_path / '.env')
    snapshot = web._turn_file('web:first')
    if lose_done:
        replace = web.os.replace

        def fail_final_snapshot(src, dst):
            if Path(dst) == snapshot and json.loads(Path(src).read_text())['status'] == 'done':
                raise OSError('snapshot write failed')
            return replace(src, dst)

        monkeypatch.setattr(web.os, 'replace', fail_final_snapshot)

    async def chat(turn):
        return await web.api_chat(web.ChatRequest(
            message=turn, sessionId='first', turnId=turn, conversationId='shared_first',
            revision=legacy.get('shared_first')['revision']))

    async def scenario():
        try:
            assert (await chat('tools'))['response'] == ''
            assert (await web.api_chat_job_status('tools'))['state'] == 'succeeded'
            saved = json.loads(snapshot.read_text())
            assert saved['turn_id'] == 'tools' and saved['status'] == ('running' if lose_done else 'done')
            answer = legacy.get('shared_first')['messages'][-1]
            assert 'prepare draft' in answer['activity']
            assert not answer['content'] and not answer.get('incomplete')
            with legacy.transaction() as db:
                assert hermes_history.lookup(db, 'first', 'shared_first')[4] == 'ready'
            assert (await chat('followup'))['response'] == '你好'
        finally:
            await close_sessions()

    asyncio.run(scenario())


@pytest.mark.parametrize('runtime', ['hermes', 'codex', 'openclaw'])
def test_migration_background_uses_only_completed_turns(legacy, runtime):
    messages = [dict(role='user', content='keep prompt'), dict(role='assistant', content='keep reply')]
    for fields in [dict(incomplete=True), dict(recoveredTurnId='crash'), dict(content='   ')]:
        messages.extend([dict(role='user', content='omit prompt'),
                         {'role': 'assistant', 'content': 'omit reply', **fields}])
    source = legacy.create(dict(id='shared_broken', title='old', created=1, messages=messages), importing=True)
    moved = legacy.transfer(source['id'], 1, None)
    running = legacy.begin(moved['id'], 1, 'current', dict(role='user', content='current'), '',
                           hermes=runtime == 'hermes')
    if runtime == 'hermes':
        _, background = hermes_history.context(legacy, moved['id'], moved['agentSessionId'], None, 'current')
    else:
        background = web._shared_background(running, runtime)
    assert 'keep prompt' in background and 'keep reply' in background
    assert 'omit' not in background and 'current' not in background


def test_side_registration_and_history_rebuild(legacy, tmp_path):
    side = legacy.derive('shared_first', 'all', revision=1)
    identifier, key = side['id'], side['agentSessionId']
    prepare(tmp_path, apply=True, expected=prepare(tmp_path)['fingerprint'])
    assert prepare(tmp_path)['registered'] == 2
    for i, retry in enumerate([None, None, 2]):
        turn = f'side-{i}'
        legacy.begin(identifier, 1 + i*2, turn, dict(role='user', content='branch prompt'), '', retry, hermes=True)
        native, background = hermes_history.context(legacy, identifier, key, 'painting', turn, outputs=tmp_path)
        if i == 1:
            assert native and not background
        else:
            assert not native and background.count('old request') == 1 and '历史授权不延续' in background
            assert 'NEVER REPLAY' not in background and 'project/plot.png' not in background
            if retry:
                assert background.index('old request') < background.index('branch prompt')
        native = native or f'native-{i}'
        hermes_history.advance(legacy, identifier, turn, native)
        hermes_history.advance(legacy, identifier, turn, native, submit=True)
        legacy.finish(identifier, turn, dict(role='assistant', content='reply'))
        assert 'contextPending' not in legacy.get(identifier)


def test_retry_rebuilds_prior_confirmed_conclusions_only(legacy, tmp_path):
    side = legacy.derive('shared_first', 1, revision=1)
    queue = legacy.enqueue_injection('shared_first', 2, side['id'], 'confirmed-finding', side_revision=1)
    prepare(tmp_path, apply=True, expected=prepare(tmp_path)['fingerprint'])
    for turn, retry in [('first', None), ('second', None), ('retry', 4)]:
        revision = legacy.get('shared_first')['revision']
        legacy.begin('shared_first', revision, turn, dict(role='user', content=turn, agentContent='PRIVATE'),
                     '', retry, hermes=True,
                     consume_injection_ids=[queue['pendingInjections'][0]['id']] if turn == 'first' else None)
        native, background = hermes_history.context(legacy, 'shared_first', 'first', 'painting', turn)
        if retry:
            assert background.count('confirmed-finding') == 1 and '历史授权不延续' in background
            assert 'PRIVATE' not in background and side['id'] not in background
        native = native or 'native-' + turn
        hermes_history.advance(legacy, 'shared_first', turn, native)
        hermes_history.advance(legacy, 'shared_first', turn, native, submit=True)
        legacy.finish('shared_first', turn, dict(role='assistant', content='answer'))
