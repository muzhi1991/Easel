"""Shared history is durable without a browser and does not overwrite stale clients."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys

import pytest
from fastapi.testclient import TestClient
from easel.conversations import Conversations, Conflict, Missing

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'web'))
import app as web


@pytest.fixture
def store(tmp_path):
    return Conversations(tmp_path / 'conversations.sqlite')


def conversation(identifier='shared_old', **extra):
    return {'id': identifier, 'title': '历史', 'created': 1, 'messages': [], **extra}


def test_import_is_idempotent_preserves_agent_identity_and_tombstone(store):
    data = conversation(messages=[{'role': 'user', 'content': 'hi'}, {'role': 'assistant', 'content': 'hello'}],
                        persona='画像', thinking='high', archived=True)
    first = store.create(data, importing=True)
    assert first['agentSessionId'] == 'old'
    assert first['messages'] == data['messages']
    edited = store.patch(first['id'], first['revision'], {'title': '新标题'})
    assert store.create(data, importing=True) == edited
    store.delete(edited['id'], edited['revision'])
    assert store.create(data, importing=True) is None
    assert store.list() == []
    with pytest.raises(Missing):
        store.get(first['id'])


def test_stale_metadata_and_concurrent_turns_never_replace_newer_history(store):
    first = store.create(conversation())
    def send(turn):
        try:
            return store.begin(first['id'], 1, turn, {'role': 'user', 'content': turn}, 'title')
        except Conflict:
            return None
    with ThreadPoolExecutor(2) as workers:
        results = list(workers.map(send, ['one', 'two']))
    assert sum(r is not None for r in results) == 1
    running = store.get(first['id'])
    with pytest.raises(Conflict):
        store.patch(first['id'], 1, {'title': 'stale'})
    with pytest.raises(Conflict):
        store.delete(first['id'], running['revision'])
    final = store.finish(first['id'], running['pendingTurnId'], {'role': 'assistant', 'content': 'answer'})
    assert len(final['messages']) == 2
    assert store.finish(first['id'], running['pendingTurnId'], {'role': 'assistant', 'content': 'duplicate'}) == final
    with pytest.raises(Conflict):
        store.begin(first['id'], final['revision'], running['pendingTurnId'], {'role': 'user', 'content': 'duplicate'}, '')


def test_edit_retry_truncates_only_at_matching_version_and_user_message(store):
    original = store.create(conversation(messages=[{'role': 'user', 'content': 'old'},
                                                 {'role': 'assistant', 'content': 'old reply'}]), importing=True)
    with pytest.raises(Conflict):
        store.begin(original['id'], 1, 'bad', {'role': 'user', 'content': 'new'}, '', 1)
    retried = store.begin(original['id'], 1, 'retry', {'role': 'user', 'content': 'new'}, '', 0)
    assert retried['messages'] == [{'role': 'user', 'content': 'new', 'timestamp': int(retried['turnStarted'] * 1000)}]
    with pytest.raises(Conflict):
        store.patch(original['id'], retried['revision'], {'persona': 'other'})


def test_restart_recovers_partial_output_once(store, tmp_path):
    store.create(conversation())
    store.begin('shared_old', 1, 'partial', {'role': 'user', 'content': 'question'}, '')
    jobs = tmp_path / 'jobs'
    jobs.mkdir()
    (jobs / 'partial.jsonl').write_text(json.dumps({'event': 'token', 'data': 'partial output'}) + '\n{broken')
    store.recover(jobs)
    store.recover(jobs)
    recovered = store.get('shared_old')
    assert 'pendingTurnId' not in recovered
    assert len(recovered['messages']) == 2
    assert recovered['messages'][-1]['content'].startswith('partial output')
    assert '服务重启' in recovered['messages'][-1]['content']


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(web, 'SESSIONS_DIR', tmp_path / 'sessions')
    return TestClient(web.app, base_url="http://localhost:7860", headers={"Origin": "http://localhost:7860"})


def test_separate_clients_share_create_metadata_import_and_delete(api):
    other = TestClient(web.app, base_url="http://localhost:7860", headers={"Origin": "http://localhost:7860"})
    first = api.post('/api/conversations', json=conversation()).json()
    assert other.get('/api/conversations').json() == [first]
    edited = other.patch('/api/conversations/shared_old', json={'revision': 1, 'thinking': 'medium'}).json()
    assert edited['thinking'] == 'medium'
    assert api.patch('/api/conversations/shared_old', json={'revision': 1, 'title': 'stale'}).status_code == 409
    assert api.delete('/api/conversations/shared_old?revision=2').status_code == 200
    assert other.post('/api/conversations/import', json=[conversation()]).json() == [None]
    assert other.get('/api/conversations').json() == []


def test_import_preserves_message_times_without_inventing_legacy_dates(api):
    messages = [{'role': 'user', 'content': 'old'}, {'role': 'assistant', 'content': 'reply', 'timestamp': 1761286330123}]
    assert api.post('/api/conversations/import', json=[conversation(messages=messages)]).status_code == 200
    assert api.get('/api/conversations/shared_old').json()['messages'] == messages


def test_supervisor_saves_without_consuming_browser_stream(api, monkeypatch):
    api.post('/api/conversations', json=conversation(persona='saved persona', thinking='medium'))
    monkeypatch.setattr(web, '_chat_backend', lambda _: 'api')
    monkeypatch.setattr(web, '_harness_settings', lambda: {})
    monkeypatch.setattr(web, '_direct_chat_content', lambda req: (req.message, 'system'))
    seen = []
    async def run(req, sk, content, system, emit, *, run):
        # The user's message must be committed before execution starts.
        saved = web._conversations().get('shared_old')
        seen.append((saved['messages'], req.persona, req.thinking, sk))
        await asyncio.sleep(.01)
        emit('thinking', 'analysis')
        emit('activity', 'working')
        emit('token', 'durable answer')
    monkeypatch.setattr(web, '_run_direct_chat', run)
    async def scenario():
        await web.api_chat_stream(web.ChatRequest(
            conversationId='shared_old', sessionId='old', revision=1, turnId='disconnected',
            message='agent text', displayMessage='visible text', persona='ignored', thinking='off'))
        # Deliberately never iterate the response: no browser is connected.
        await asyncio.gather(*list(web._BG_TASKS))
    asyncio.run(scenario())
    saved = api.get('/api/conversations/shared_old').json()
    sent, received = (msg['timestamp'] for msg in saved['messages'])
    assert 10**12 < sent <= received
    assert seen == [([{'role': 'user', 'content': 'visible text', 'agentContent': 'agent text', 'timestamp': sent}],
                     'saved persona', 'medium', 'old')]
    assert saved['messages'][-1] == {'role': 'assistant', 'content': 'durable answer', 'timestamp': received,
                                     'thinking': 'analysis', 'activity': '⏳ 已收到…\nworking'}
    assert 'pendingTurnId' not in saved
    assert saved['revision'] == 3


def test_legacy_stream_never_creates_shared_history(api, monkeypatch):
    monkeypatch.setattr(web, '_chat_backend', lambda _: 'api')
    monkeypatch.setattr(web, '_harness_settings', lambda: {})
    monkeypatch.setattr(web, '_direct_chat_content', lambda req: (req.message, 'system'))
    async def run(req, sk, content, system, emit, *, run):
        emit('token', 'legacy answer')
    monkeypatch.setattr(web, '_run_direct_chat', run)
    async def scenario():
        await web.api_chat_stream(web.ChatRequest(sessionId='local_old', message='old browser'))
        await asyncio.gather(*list(web._BG_TASKS))
    asyncio.run(scenario())
    assert api.get('/api/conversations').json() == []


def test_list_is_metadata_only_and_pages_cover_history_without_overlap(api):
    messages = [{'role': 'assistant', 'content': f'message-{i}'} for i in range(123)]
    api.post('/api/conversations/import', json=[conversation(messages=messages)])
    summary = api.get('/api/conversations').json()[0]
    assert 'messages' not in summary
    assert summary['messageCount'] == 123
    latest = api.get('/api/conversations/shared_old').json()
    assert latest['messageStart'] == 73
    assert latest['messages'] == messages[73:]
    older = api.get('/api/conversations/shared_old?before=73&limit=50&epoch=0').json()
    first = api.get('/api/conversations/shared_old?before=23&limit=50&epoch=0').json()
    assert first['messageStart'] == 0
    assert first['messages'] + older['messages'] + latest['messages'] == messages
    assert api.get('/api/conversations/shared_old?limit=101').status_code == 422
    assert api.get('/api/conversations/shared_old?before=-1').status_code == 422
    assert api.get('/api/conversations/shared_old?before=5&after=1').status_code == 422


def test_append_pages_and_retry_invalidate_old_cursor(store):
    first = store.create(conversation(messages=[{'role': 'assistant', 'content': str(i)} for i in range(70)]), importing=True)
    store.begin(first['id'], 1, 'next', {'role': 'user', 'content': 'new'}, '')
    store.finish(first['id'], 'next', {'role': 'assistant', 'content': 'reply'})
    page = store.page(first['id'], after=69, epoch=0)
    assert [m['content'] for m in page['messages']] == ['new', 'reply']
    assert page['messageStart'] == 70
    store.begin(first['id'], 3, 'retry', {'role': 'user', 'content': 'retry'}, '', 70)
    with pytest.raises(Conflict):
        store.page(first['id'], before=20, epoch=0)
    assert store.list()[0]['historyEpoch'] == 1


def test_old_database_migrates_summaries_without_losing_history(tmp_path):
    import sqlite3
    path = tmp_path / 'old.sqlite'
    original = conversation(source='server', revision=7, messages=[{'role': 'assistant', 'content': 'keep'}])
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE conversations (id TEXT PRIMARY KEY, data TEXT NOT NULL, deleted INTEGER NOT NULL DEFAULT 0)')
        db.execute('INSERT INTO conversations(id,data) VALUES (?,?)', (original['id'], json.dumps(original)))
    migrated = Conversations(path)
    assert migrated.list()[0]['messageCount'] == 1
    assert 'messages' not in migrated.list()[0]
    assert migrated.get(original['id']) == original
    edited = migrated.patch(original['id'], 7, {'title': 'renamed'})
    assert migrated.list()[0]['title'] == edited['title']
    assert migrated.page(original['id'])['messages'] == original['messages']

def test_duplicate_job_does_not_lock_an_unstarted_shared_conversation(api, monkeypatch):
    saved = api.post('/api/conversations', json=conversation()).json()
    before = api.get('/api/conversations/shared_old').json()
    monkeypatch.setattr(web, '_chat_backend', lambda _: 'api')
    monkeypatch.setattr(web, '_direct_chat_content', lambda req: (req.message, 'system'))
    run = web.DirectChatRun(web.SESSIONS_DIR / 'runs.sqlite3')
    asyncio.run(run.create('duplicate', 'another'))
    reply = api.post('/api/chat/stream', json={'conversationId': saved['id'], 'sessionId': 'old',
                     'revision': 1, 'turnId': 'duplicate', 'message': 'hello'})
    assert reply.status_code == 409
    assert api.get('/api/conversations/shared_old').json() == before


@pytest.mark.parametrize('copy', [True, False])
def test_truncated_attachments_are_private_deduplicated_and_bound_to_source(store, copy):
    def exchange(name):
        ref = dict(id=name, name=name, path=f'_inbox/{name}')
        return [dict(role='user', content='', attachments=[ref]), dict(role='assistant', content=name)]

    prefix, first, last = exchange('keep'), exchange('first'), exchange('last')
    first[0]['agentContent'] = 'actual prompt'
    sid = 'shared_old'
    store.create(conversation(messages=prefix + first + first + last), importing=True)
    replacement = dict(role='user', content='edited')
    with pytest.raises(Conflict):
        store.begin(sid, 0, 'stale', replacement, '', truncate_at=2)
    assert 'truncatedAttachments' not in store.get(sid)
    store.begin(sid, 1, 'retry', replacement, '', truncate_at=2)
    # Open a new connection before the model has produced any reply.
    data = Conversations(store.path).get(sid)
    assert data['truncatedAttachments'] == [
        dict(prompt='actual prompt', reply='first', attachments=first[0]['attachments']),
        dict(prompt='请分析这些附件', reply='last', attachments=last[0]['attachments'])]
    assert 'truncatedAttachments' not in store.list()[0]
    assert 'truncatedAttachments' not in store.page(sid)
    done = store.finish(sid, 'retry', dict(role='assistant', content='new answer'))
    target = store.transfer(sid, done['revision'], 'target', copy=copy)
    assert 'truncatedAttachments' not in store.get(target['id'])
    if copy:
        assert store.get(sid)['truncatedAttachments'] == data['truncatedAttachments']
        store.delete(sid, done['revision'])
    with store.transaction() as db:
        assert db.execute('SELECT data, summary FROM conversations WHERE id=? AND deleted=1',
                          (sid,)).fetchone() == ('{}', None)
