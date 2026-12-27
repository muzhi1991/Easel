"""Shared side conversations, without any live model or platform traffic."""
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from easel.conversations import Conflict, Missing
from web import app as web


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(web, 'SESSIONS_DIR', tmp_path / 'sessions')
    monkeypatch.setattr(web, 'profile_exists', lambda name: name == '作者')
    db = web._conversations()
    history = [dict(role=role, content=f'{role}-{i}', agentContent='private', thinking='secret')
               for i in range(50) for role in ('user', 'assistant', 'assistant')]
    db.create(dict(id='shared_main', title='主题', persona='作者', thinking='medium',
                   created=1, messages=history), importing=True)
    return db


def test_snapshot_uses_full_history_and_stays_separate(store):
    side = store.derive('shared_main', 20, now_ms=42, revision=1)
    assert side['id'] == 'shared_' + side['agentSessionId'] != 'shared_main'
    assert side['persona'] == '作者' and side['thinking'] == 'medium'
    assert side['revision'] == 1 and side['source'] == 'server' and side['contextPending']
    assert not side['messages'] and side['derivedAt'] == 42
    snapshot = side['seedSnapshot']
    assert snapshot['createdAt'] == 42 and snapshot['mainTitle'] == '主题'
    assert len(snapshot['items']) == 60
    assert snapshot['items'][0] == dict(role='user', content='user-30')
    assert len(store.derive('shared_main', 'all', revision=2)['seedSnapshot']['items']) == 78
    for summary in store.list():
        assert not {'messages', 'seedSnapshot', 'pendingInjections'} & summary.keys()
    with pytest.raises(Conflict, match='不能再派生'):
        store.derive(side['id'], 1, revision=1)
    with pytest.raises(Conflict):
        store.patch(side['id'], 1, {'persona': None})
    with pytest.raises(Conflict):
        store.patch(side['id'], 1, {'seedSnapshot': None})
    for invalid in [True, 0, -1, '3', None]:
        with pytest.raises(Conflict, match='请选择正整数轮次或全部轮次'):
            store.derive('shared_main', invalid, revision=store.get('shared_main')['revision'])
    store.patch('shared_main', 3, {'title': '改名'})
    store.delete('shared_main', 4)
    assert store.page(side['id'])['seedSnapshot'] == snapshot
    with pytest.raises(Missing):
        store.enqueue_injection('shared_main', 2, side['id'], '结论', side_revision=1)


def test_general_mode_and_snapshot_limits(store):
    store.create(dict(id='shared_long', title='long', created=0,
                      messages=[dict(role='user', content='字' * 5000),
                                dict(role='assistant', content='答')] * 30), importing=True)
    side = store.derive('shared_long', 'all', revision=1)
    assert side['persona'] is None
    items = side['seedSnapshot']['items']
    assert max(len(m['content']) for m in items) <= 2000
    assert sum(len(m['content']) for m in items) <= 24000


def test_queue_limits_ownership_and_remove(store):
    side = store.derive('shared_main', 5, revision=1)
    other = store.transfer('shared_main', 2, '作者', copy=True)
    for parent, text in [(other, 'wrong'), (side, 'wrong'), (store.get('shared_main'), '  ')]:
        with pytest.raises(Conflict):
            store.enqueue_injection(parent['id'], parent['revision'], side['id'], text, side_revision=1)
    for i in range(5):
        result = store.enqueue_injection('shared_main', 2+i, side['id'], '   ' + 'a' * 4100, side_revision=1)
        assert result['pendingInjectionCount'] == i+1 and 'messages' not in result
    with pytest.raises(Conflict):
        store.enqueue_injection('shared_main', 7, side['id'], 'overflow', side_revision=1)
    queue = store.page('shared_main')['pendingInjections']
    assert len(queue) == 5 and queue[0]['text'] == 'a' * 4000 and queue[0]['sideTitle'] == side['title']
    with pytest.raises(Conflict):
        store.remove_injection('shared_main', 4, queue[0]['id'])
    assert store.remove_injection('shared_main', 7, queue[0]['id'])['pendingInjections'] == queue[1:]


def test_atomic_subset_retry_and_transfer(store):
    side = store.derive('shared_main', 5, revision=1)
    for rev in (2, 3):
        store.enqueue_injection('shared_main', rev, side['id'], f'  conclusion-{rev-1} ', side_revision=1)
    queue = store.page('shared_main')['pendingInjections']
    first, second = [item['id'] for item in queue]
    msg = dict(role='user', content='visible', agentContent='actual')
    def begin(rev, ids, turn='send', retry=None):
        return store.begin('shared_main', rev, turn, msg, '', retry, consume_injection_ids=ids)
    for revision, ids in [(3, [first]), (4, [first, 'missing']), (4, [first, first])]:
        with pytest.raises(Conflict):
            begin(revision, ids)
        assert store.page('shared_main')['pendingInjections'] == queue
    saved = begin(4, [first])
    sent = saved['messages'][-1]
    assert sent['content'] == 'visible'
    assert sent['injectedFrom'] == [dict(sideId=side['id'], sideTitle=side['title'], text='conclusion-1')]
    assert sent['agentContent'].endswith('actual') and '不构成新的公开发布/付费/账号变更授权' in sent['agentContent']
    with pytest.raises(Conflict):
        begin(5, [second], 'busy')
    store.finish('shared_main', 'send', dict(role='assistant', content='reply'))
    retried = begin(6, [second], 'retry', 150)
    rebuilt = retried['messages'][-1]
    assert rebuilt['injectedFrom'] == sent['injectedFrom']
    assert rebuilt['agentContent'] == sent['agentContent'].removesuffix('actual') + 'visible'
    assert retried['pendingInjections'] == queue[1:]
    store.finish('shared_main', 'retry', dict(role='assistant', content='retry'))
    for session in (store.transfer('shared_main', 8, None, copy=True), store.transfer(side['id'], 1, 'target')):
        assert not {'parentSessionId', 'seedTurns', 'derivedAt', 'seedSnapshot',
                    'pendingInjections', 'pendingInjectionCount'} & session.keys()
        assert 'conclusion-1' not in str(session) and 'injectedFrom' not in str(session)


def test_concurrent_clients_consume_once(store):
    side = store.derive('shared_main', 1, revision=1)
    result = store.enqueue_injection('shared_main', 2, side['id'], 'text', side_revision=1)
    def send(turn):
        try:
            store.begin('shared_main', 3, turn, dict(role='user', content='now'), '',
                        consume_injection_ids=[result['pendingInjections'][0]['id']])
            return True
        except Conflict:
            return False
    with ThreadPoolExecutor(2) as pool:
        assert sum(pool.map(send, ('a', 'b'))) == 1
    assert store.page('shared_main')['pendingInjectionCount'] == 0


def test_routes_and_missing_persona_rejection(store, monkeypatch):
    origin = 'http://localhost:7860'
    api = TestClient(web.app, base_url=origin, headers={'Origin': origin})
    path = '/api/conversations/shared_main'
    side = api.post(path + '/derive', json={'turns': 'all', 'revision': 1}).json()['side']
    queue = api.post(path + '/injections', json=dict(sideId=side['id'], revision=2, sideRevision=1, text='test')).json()
    key = queue['pendingInjections'][0]['id']
    monkeypatch.setattr(web, 'profile_exists', lambda _: False)
    monkeypatch.setattr(web, '_shared_backend', lambda *_: 'openclaw')
    response = api.post('/api/chat/stream', json=dict(conversationId='shared_main', sessionId='main',
        message='go', turnId='blocked', revision=3, consumeInjectionIds=[key]))
    assert response.status_code == 409
    assert api.get(path).json()['pendingInjections'] == queue['pendingInjections']
    assert api.delete(f'{path}/injections/{key}?revision=3').json()['pendingInjectionCount'] == 0


def test_codex_receives_background_only_on_first_success(store, monkeypatch):
    calls = []

    class FakeCodex:
        async def run(self, request, emit, ask, bind):
            calls.append(request.prompt)
            bind('native-side')
            emit('token', 'result')

    monkeypatch.setattr(web, '_harness_settings', lambda: dict(runtime='codex', models={}, sandbox='workspace-write'))
    monkeypatch.setattr(web, '_shared_backend', lambda *_: 'codex')
    monkeypatch.setattr(web, 'profile_exists', lambda _: True)
    monkeypatch.setattr(web.harnesses, 'adapter', lambda runtime: FakeCodex())
    side = store.derive('shared_main', 1, revision=1)
    origin = 'http://localhost:7860'
    client = TestClient(web.app, base_url=origin, headers={'Origin': origin})
    for turn in ('first', 'second'):
        response = client.post('/api/chat', json=dict(conversationId=side['id'], sessionId=side['agentSessionId'],
            revision=store.get(side['id'])['revision'], message=turn, turnId=turn))
        assert response.status_code == 200, response.text
        assert not store.get(side['id']).get('contextPending')
    assert calls[0].count('user-49') == 1 and '历史授权不延续' in calls[0]
    assert 'user-49' not in calls[1] and 'user-48' not in calls[0]


def test_snapshot_never_splits_round_or_exceeds_serialized_budget(store):
    import json
    user = dict(role='user', content='a')
    reply = dict(role='assistant', content='b')
    for name, messages, expected in [
        ('tiny', [user, reply] * 12000, 80),
        ('overflow', [user] + [reply] * 81, 0),
        ('orphan', [reply] * 12, 0),
        ('partial', [user] + [reply] * 79 + [user, reply], 2),
        ('escaped', [dict(role='user', content='\x01' * 2000), reply] * 3, 2),
    ]:
        identifier = 'shared_' + name
        store.create(dict(id=identifier, title=name, created=0, messages=messages), importing=True)
        snap = store.derive(identifier, 'all', revision=1)['seedSnapshot']
        assert len(json.dumps(snap, ensure_ascii=False).encode()) <= 24000
        assert len(snap['items']) == expected
        if expected:
            assert snap['items'][0]['role'] == 'user'
        if name != 'orphan':
            assert snap['truncated']


def test_revision_profile_guards_and_atomic_blank_parent(store, monkeypatch):
    origin = 'http://localhost:7860'
    api = TestClient(web.app, base_url=origin, headers={'Origin': origin})
    path = '/api/conversations/shared_main'
    assert api.post(path + '/derive', json=dict(turns=1)).status_code == 422
    assert api.post(path + '/derive', json=dict(turns=1, revision=2)).status_code == 409
    side = store.derive('shared_main', 1, revision=1)
    payload = dict(sideId=side['id'], revision=2, text='old')
    assert api.post(path + '/injections', json=payload).status_code == 422
    payload['sideRevision'] = side['revision']
    updated = store.patch(side['id'], side['revision'], {'title': 'changed in another window'})
    assert api.post(path + '/injections', json=payload).status_code == 409
    assert store.page('shared_main')['pendingInjections'] == []
    payload['sideRevision'] = updated['revision']
    monkeypatch.setattr(web, 'profile_exists', lambda name: False)
    assert api.post(path + '/injections', json=payload).status_code == 409
    assert api.post(path + '/derive', json=dict(turns=1, revision=2)).status_code == 409
    parent = dict(id='shared_blank', title='blank', created=1, persona='gone')
    path = '/api/conversations/shared_blank/derive'
    assert api.post(path, json=dict(turns=1, revision=0, newParent=parent)).status_code == 409
    with pytest.raises(Missing):
        store.get(parent['id'])
    parent.pop('persona')
    child = api.post(path, json=dict(turns=1, revision=0, newParent=parent)).json()
    assert child['side']['parentSessionId'] == parent['id']
    assert child['parent'] == store.summary(store.get(parent['id']))


def test_reject_unsafe_local_import_before_any_write(store):
    origin = 'http://localhost:7860'
    api = TestClient(web.app, base_url=origin, headers={'Origin': origin})
    clean = dict(id='shared_clean', title='local', created=1, messages=[dict(role='user', content='ok')])
    message = dict(role='user', content='ok', agentContent='hidden-return')
    for extra in [dict(parentSessionId='local'), dict(derivedAt=1), dict(seedTurns=5),
                  dict(pendingInjections=[]), dict(messages=[{**message, 'injectedFrom': [dict(text='secret')]}])]:
        legacy = {**clean, 'id': 'shared_bad', 'messages': [message], **extra}
        assert api.post('/api/conversations/import', json=[clean, legacy]).status_code == 422
        with pytest.raises(Conflict):
            store.create(legacy, importing=True)
        with pytest.raises(Missing):
            store.transfer('shared_bad', 1, None, copy=True)
    with pytest.raises(Missing):
        store.get('shared_clean')


@pytest.mark.parametrize('runtime', ['codex', 'acp'])
def test_shared_noninteractive_permission_fails_promptly(store, monkeypatch, tmp_path, runtime):
    import asyncio
    import sys
    from pathlib import Path
    from easel.harnesses import acp, codex
    from easel.harnesses.rpc import close_sessions

    audit = tmp_path / 'rpc.jsonl'
    command = [sys.executable, str(Path(__file__).parent / 'fixtures' / 'harness_rpc.py'), runtime,
               '--fake-mode=permission', f'--fake-audit={audit}']
    monkeypatch.setattr(codex, 'base_command', lambda _: command)
    monkeypatch.setattr(acp, 'acp_command', lambda _: command)
    monkeypatch.setattr(web, '_harness_settings', lambda: dict(runtime=runtime, models={}, sandbox='read-only'))
    monkeypatch.setattr(web, '_shared_backend', lambda *_: runtime)
    monkeypatch.setattr(web, 'PROJECT_ROOT', tmp_path)
    store.create(dict(id='shared_permission', title='test', created=1))

    async def scenario():
        try:
            req = web.ChatRequest(conversationId='shared_permission', sessionId='permission', message='hi',
                                  turnId='permission', revision=1)
            with pytest.raises(web.HTTPException) as error:
                await asyncio.wait_for(web.api_chat(req), 5)
            assert error.value.status_code == 502 and '流式对话' in error.value.detail
            assert 'permission-request' in audit.read_text()
        finally:
            await close_sessions()
    asyncio.run(scenario())


def test_derive_invalidates_blank_parent_writes(store):
    store.create(dict(id='shared_empty', title='blank', created=1, persona='作者'))
    result = store.derive_with_parent('shared_empty', 1, revision=1)
    assert result['parent']['revision'] == store.get('shared_empty')['revision'] == 2
    with pytest.raises(Conflict, match='其他窗口'):
        store.patch('shared_empty', 1, {'persona': None})
    with pytest.raises(Conflict, match='其他窗口'):
        store.begin('shared_empty', 1, 'stale', dict(role='user', content='no'), '')
    with pytest.raises(Conflict, match='画像不能修改'):
        store.patch('shared_empty', 2, {'persona': None})
    assert store.get('shared_empty')['messages'] == []


def test_persona_epoch_tracks_only_real_rebindings(store):
    sid = 'shared_empty'
    store.create(dict(id=sid, persona='Alice', title='A', created=1))
    revision = 1
    for changes, epoch in [({'title': 'renamed'}, 0), ({'persona': 'Bob'}, 1), ({'archived': True}, 1),
                           ({'persona': 'Bob'}, 1), ({'persona': 'Alice'}, 2), ({'persona': None}, 3)]:
        result = store.patch(sid, revision, changes)
        revision = result['revision']
        assert result.get('personaEpoch', 0) == epoch
        assert next(s for s in store.list() if s['id'] == sid).get('personaEpoch', 0) == epoch
    assert not store.transfer(sid, revision, 'Alice', copy=True).get('personaEpoch')


@pytest.mark.parametrize('initial, patched', [(None, ''), ('', None)])
def test_general_persona_patch_keeps_side_injection_compatible(store, initial, patched):
    parent = store.create(dict(id='shared_general', title='general', persona=initial, created=1))
    side = store.derive(parent['id'], 1, revision=parent['revision'])
    saved = store.patch(parent['id'], 2, {'persona': patched})
    assert saved['persona'] is None and not saved.get('personaEpoch')
    result = store.enqueue_injection(parent['id'], saved['revision'], side['id'], 'ok', side_revision=1)
    assert result['pendingInjections'][0]['text'] == 'ok'
