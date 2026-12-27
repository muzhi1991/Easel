"""Shared side conversations, without any live model or platform traffic."""
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from easel.conversations import Conflict, Missing
from web import app as web


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(web, 'SESSIONS_DIR', tmp_path / 'sessions')
    db = web._conversations()
    history = [dict(role=role, content=f'{role}-{i}', agentContent='private', thinking='secret')
               for i in range(50) for role in ('user', 'assistant', 'assistant')]
    db.create(dict(id='shared_main', title='主题', persona='作者', thinking='medium',
                   created=1, messages=history), importing=True)
    return db


def test_snapshot_uses_full_history_and_stays_separate(store):
    side = store.derive('shared_main', 20, now_ms=42)
    assert side['id'] == 'shared_' + side['agentSessionId'] != 'shared_main'
    assert side['persona'] == '作者' and side['thinking'] == 'medium'
    assert side['revision'] == 1 and side['source'] == 'server' and side['contextPending']
    assert not side['messages'] and side['derivedAt'] == 42
    snapshot = side['seedSnapshot']
    assert snapshot['createdAt'] == 42 and snapshot['mainTitle'] == '主题'
    assert len(snapshot['items']) == 60
    assert snapshot['items'][0] == dict(role='user', content='user-30')
    assert len(store.derive('shared_main', 'all')['seedSnapshot']['items']) == 150
    for summary in store.list():
        assert not {'messages', 'seedSnapshot', 'pendingInjections'} & summary.keys()
    with pytest.raises(Conflict, match='不能再派生'):
        store.derive(side['id'], 1)
    with pytest.raises(Conflict):
        store.patch(side['id'], 1, {'persona': None})
    with pytest.raises(Conflict):
        store.patch(side['id'], 1, {'seedSnapshot': None})
    for invalid in [True, 0, -1, '3', None]:
        with pytest.raises(Conflict):
            store.derive('shared_main', invalid)
    store.patch('shared_main', 1, {'title': '改名'})
    store.delete('shared_main', 2)
    assert store.page(side['id'])['seedSnapshot'] == snapshot
    with pytest.raises(Missing):
        store.enqueue_injection('shared_main', 2, side['id'], '', '结论')


def test_general_mode_and_snapshot_limits(store):
    store.create(dict(id='shared_long', title='long', created=0,
                      messages=[dict(role='user', content='字' * 5000)] * 30), importing=True)
    side = store.derive('shared_long', 'all')
    assert side['persona'] is None
    items = side['seedSnapshot']['items']
    assert max(len(m['content']) for m in items) <= 2000
    assert sum(len(m['content']) for m in items) <= 24000


def test_queue_limits_ownership_and_remove(store):
    side = store.derive('shared_main', 5)
    other = store.transfer('shared_main', 1, '作者', copy=True)
    for parent, text in [(other, 'wrong'), (side, 'wrong'), (store.get('shared_main'), '  ')]:
        with pytest.raises(Conflict):
            store.enqueue_injection(parent['id'], 1, side['id'], '', text)
    for i in range(5):
        result = store.enqueue_injection('shared_main', 1+i, side['id'], 'spoofed', '   ' + 'a' * 4100)
        assert result['pendingInjectionCount'] == i+1 and 'messages' not in result
    with pytest.raises(Conflict):
        store.enqueue_injection('shared_main', 6, side['id'], '', 'overflow')
    queue = store.page('shared_main')['pendingInjections']
    assert len(queue) == 5 and queue[0]['text'] == 'a' * 4000 and queue[0]['sideTitle'] == side['title']
    with pytest.raises(Conflict):
        store.remove_injection('shared_main', 4, queue[0]['id'])
    assert store.remove_injection('shared_main', 6, queue[0]['id'])['pendingInjections'] == queue[1:]


def test_atomic_subset_retry_and_transfer(store):
    side = store.derive('shared_main', 5)
    for rev in (1, 2):
        store.enqueue_injection('shared_main', rev, side['id'], '', f'  conclusion-{rev} ')
    queue = store.page('shared_main')['pendingInjections']
    first, second = [item['id'] for item in queue]
    msg = dict(role='user', content='visible', agentContent='actual')
    def begin(rev, ids, turn='send', retry=None):
        return store.begin('shared_main', rev, turn, msg, '', retry, consume_injection_ids=ids)
    for revision, ids in [(2, [first]), (3, [first, 'missing']), (3, [first, first])]:
        with pytest.raises(Conflict):
            begin(revision, ids)
        assert store.page('shared_main')['pendingInjections'] == queue
    saved = begin(3, [first])
    sent = saved['messages'][-1]
    assert sent['content'] == 'visible'
    assert sent['injectedFrom'] == [dict(sideId=side['id'], sideTitle=side['title'], text='conclusion-1')]
    assert sent['agentContent'].endswith('actual') and '不构成新的公开发布/付费/账号变更授权' in sent['agentContent']
    with pytest.raises(Conflict):
        begin(4, [second], 'busy')
    store.finish('shared_main', 'send', dict(role='assistant', content='reply'))
    retried = begin(5, [second], 'retry', 150)
    assert retried['messages'][-1]['agentContent'] == sent['agentContent']
    assert retried['pendingInjections'] == queue[1:]
    store.finish('shared_main', 'retry', dict(role='assistant', content='retry'))
    for session in (store.transfer('shared_main', 7, None, copy=True), store.transfer(side['id'], 1, 'target')):
        assert not {'parentSessionId', 'seedTurns', 'derivedAt', 'seedSnapshot',
                    'pendingInjections', 'pendingInjectionCount'} & session.keys()
        assert 'conclusion-1' not in str(session) and 'injectedFrom' not in str(session)


def test_concurrent_clients_consume_once(store):
    side = store.derive('shared_main', 1)
    result = store.enqueue_injection('shared_main', 1, side['id'], '', 'text')
    def send(turn):
        try:
            store.begin('shared_main', 2, turn, dict(role='user', content='now'), '',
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
    side = api.post(path + '/derive', json={'turns': 'all'}).json()
    queue = api.post(path + '/injections', json=dict(sideId=side['id'], revision=1, text='test')).json()
    key = queue['pendingInjections'][0]['id']
    monkeypatch.setattr(web, 'profile_exists', lambda _: False)
    monkeypatch.setattr(web, '_shared_backend', lambda *_: 'openclaw')
    response = api.post('/api/chat/stream', json=dict(conversationId='shared_main', sessionId='main',
        message='go', turnId='blocked', revision=2, consumeInjectionIds=[key]))
    assert response.status_code == 409
    assert api.get(path).json()['pendingInjections'] == queue['pendingInjections']
    assert api.delete(f'{path}/injections/{key}?revision=2').json()['pendingInjectionCount'] == 0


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
    side = store.derive('shared_main', 1)
    origin = 'http://localhost:7860'
    client = TestClient(web.app, base_url=origin, headers={'Origin': origin})
    for turn in ('first', 'second'):
        response = client.post('/api/chat', json=dict(conversationId=side['id'], sessionId=side['agentSessionId'],
            revision=store.get(side['id'])['revision'], message=turn, turnId=turn))
        assert response.status_code == 200, response.text
        assert not store.get(side['id']).get('contextPending')
    assert calls[0].count('user-49') == 1 and '历史授权不延续' in calls[0]
    assert 'user-49' not in calls[1] and 'user-48' not in calls[0]
