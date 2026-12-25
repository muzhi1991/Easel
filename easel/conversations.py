"""Easel's shared UI history. Agent history remains owned by the selected runtime.

Each transaction changes one conversation; revision checks reject stale browsers.
Deleted IDs remain tombstones so importing an old browser backup cannot revive them.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
import time
import uuid

from . import hermes_history


class Conflict(Exception):
    pass


class Missing(Exception):
    pass


class Conversations:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def transaction(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=15)
        try:
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('CREATE TABLE IF NOT EXISTS conversations '
                       '(id TEXT PRIMARY KEY, data TEXT NOT NULL, deleted INTEGER NOT NULL DEFAULT 0)')
            db.execute('CREATE TABLE IF NOT EXISTS turns (id TEXT PRIMARY KEY, conversation TEXT NOT NULL)')
            db.execute('BEGIN IMMEDIATE')
            hermes_history.schema(db)
            if 'summary' not in {row[1] for row in db.execute('PRAGMA table_info(conversations)')}:
                # One transactional migration; subsequent list reads never load
                # message blobs. All writes keep the summary in the same commit.
                db.execute('ALTER TABLE conversations ADD COLUMN summary TEXT')
                db.execute("UPDATE conversations SET summary = json_set(json_remove(data, '$.messages'), "
                           "'$.messageCount', json_array_length(data, '$.messages'), "
                           "'$.historyEpoch', coalesce(json_extract(data, '$.historyEpoch'), 0)) WHERE deleted=0")
            yield db
            db.commit()
        finally:
            db.close()

    @staticmethod
    def _get(db, identifier):
        row = db.execute('SELECT data FROM conversations WHERE id=? AND deleted=0', (identifier,)).fetchone()
        if row is None:
            raise Missing('会话已删除或不存在')
        return json.loads(row[0])

    @staticmethod
    def summary(data):
        return {**{key: value for key, value in data.items() if key != 'messages'},
                'messageCount': len(data.get('messages', [])), 'historyEpoch': data.get('historyEpoch', 0)}

    @staticmethod
    def _put(db, data):
        data['revision'] += 1
        db.execute('UPDATE conversations SET data=?, summary=? WHERE id=?',
                   (json.dumps(data, ensure_ascii=False), json.dumps(Conversations.summary(data), ensure_ascii=False), data['id']))
        return data

    def list(self):
        with self.transaction() as db:
            rows = [json.loads(row[0]) for row in db.execute('SELECT summary FROM conversations WHERE deleted=0')]
        return sorted(rows, key=lambda s: s['created'], reverse=True)

    def get(self, identifier):
        with self.transaction() as db:
            return self._get(db, identifier)

    def page(self, identifier, limit=50, before=None, after=None, epoch=None):
        data = self.get(identifier)
        if epoch is not None and epoch != data.get('historyEpoch', 0):
            raise Conflict('历史消息已被重试替换，请重新加载会话')
        total = len(data['messages'])
        if after is not None:
            start = min(after + 1, total)
            end = min(start + limit, total)
        else:
            end = total if before is None else min(before, total)
            start = max(0, end - limit)
        return {**self.summary(data), 'messageStart': start, 'messages': data['messages'][start:end]}

    def create(self, data, *, importing=False):
        data = dict(data)
        identifier = data['id']
        with self.transaction() as db:
            row = db.execute('SELECT data, deleted FROM conversations WHERE id=?', (identifier,)).fetchone()
            if row:
                if not importing:
                    raise Conflict('会话标识已存在，请刷新后重试')
                # Retry of the same import is safe, but never overwrites newer data.
                return None if row[1] else json.loads(row[0])
            data.update(source='server', revision=1)
            data.setdefault('titleLocked', importing)
            data.pop('pendingTurnId', None)
            data['agentSessionId'] = identifier.removeprefix('shared_')
            if not importing:
                data['messages'] = []
            elif data['messages'] and data['messages'][-1]['role'] == 'user':
                data['messages'].append({'role': 'assistant', 'content': '（旧会话的上一轮未完成，请重试。）'})
            db.execute('INSERT INTO conversations(id, data, summary) VALUES (?, ?, ?)',
                       (identifier, json.dumps(data, ensure_ascii=False), json.dumps(self.summary(data), ensure_ascii=False)))
            return data

    def patch(self, identifier, revision, changes):
        with self.transaction() as db:
            data = self._get(db, identifier)
            self._check(data, revision)
            if 'persona' in changes and changes['persona'] != data.get('persona') and data['messages']:
                raise Conflict('已有对话的画像不能修改，请新建对话')
            if 'persona' in changes:
                db.execute('UPDATE hermes_sessions SET persona=? WHERE conversation=?',
                           (changes['persona'] or '', identifier))
            data.update(changes)
            if 'title' in changes:
                data['titleLocked'] = True
            return self._put(db, data)

    def transfer(self, identifier, revision, persona, *, copy=False):
        """Fork visible history into a fresh runtime; move additionally tombstones the source."""
        with self.transaction() as db:
            source = self._get(db, identifier)
            self._check(source, revision)
            if source.get('pendingTurnId'):
                raise Conflict('请先停止正在运行的对话')
            data = {**source, 'id': 'shared_' + uuid.uuid4().hex,
                    'persona': persona or None, 'revision': 1, 'created': int(time.time() * 1000),
                    'archived': False, 'contextPending': True}
            data['agentSessionId'] = data['id'].removeprefix('shared_')
            for field in ('sessionKey', 'pendingTurnId', 'turnStarted'):
                data.pop(field, None)
            db.execute('INSERT INTO conversations(id, data, summary) VALUES (?, ?, ?)',
                       (data['id'], json.dumps(data, ensure_ascii=False),
                        json.dumps(self.summary(data), ensure_ascii=False)))
            if not copy:
                db.execute('UPDATE conversations SET deleted=1, data=?, summary=NULL WHERE id=?', ('{}', identifier))
            return data

    @staticmethod
    def _check(data, revision):
        if data['revision'] != revision:
            raise Conflict('会话已在其他窗口更新，请刷新后重试')

    def delete(self, identifier, revision):
        with self.transaction() as db:
            data = self._get(db, identifier)
            self._check(data, revision)
            if data.get('pendingTurnId'):
                raise Conflict('请先停止正在运行的对话')
            # Keep only the tombstone, not the deleted transcript.
            db.execute('UPDATE conversations SET deleted=1, data=?, summary=NULL WHERE id=?', ('{}', identifier))

    def begin(self, identifier, revision, turn_id, message, title, truncate_at=None, *, hermes=False):
        with self.transaction() as db:
            data = self._get(db, identifier)
            self._check(data, revision)
            if data.get('pendingTurnId'):
                raise Conflict('此会话正在回复中，请等待完成或先停止')
            if db.execute('SELECT 1 FROM turns WHERE id=?', (turn_id,)).fetchone():
                raise Conflict('此轮消息已提交，请刷新接回结果')
            if hermes:
                hermes_history.begin(db, data, turn_id, truncate_at is not None)
            if truncate_at is not None:
                if not 0 <= truncate_at < len(data['messages']) or data['messages'][truncate_at]['role'] != 'user':
                    raise Conflict('重试的消息已变化，请刷新后重试')
                data['messages'] = data['messages'][:truncate_at]
                data['historyEpoch'] = data.get('historyEpoch', 0) + 1
            if not data['messages'] and not data.get('titleLocked', True):
                data['title'] = title or data['title']
            data['turnStarted'] = time.time()
            data['messages'].append({**message, 'timestamp': int(data['turnStarted'] * 1000)})
            data['pendingTurnId'] = turn_id
            db.execute('INSERT INTO turns VALUES (?, ?)', (turn_id, identifier))
            return self._put(db, data)

    def finish(self, identifier, turn_id, message, session_key=None, artifact_title=None, context_complete=True):
        with self.transaction() as db:
            data = self._get(db, identifier)
            if data.get('pendingTurnId') != turn_id:
                return data  # done + cleanup, or a replay: never append twice
            if artifact_title:
                message = {**message, 'artifactTitle': artifact_title}
                if not data.get('titleLocked', True):
                    data['title'] = artifact_title
            data['messages'].append({**message, 'timestamp': int(time.time() * 1000)})
            hermes_history.finish(db, identifier, turn_id, context_complete)
            if context_complete:
                data.pop('contextPending', None)
            data.pop('pendingTurnId', None)
            data.pop('turnStarted', None)
            if session_key:
                data['sessionKey'] = session_key
            return self._put(db, data)

    def rename_turn(self, identifier, turn_id, title, expected_title=None):
        with self.transaction() as db:
            data = self._get(db, identifier)
            if data.get('pendingTurnId') != turn_id:
                raise Conflict('命名请求已过期，请在当前对话重试')
            if expected_title is not None and data.get('titleLocked', True) and data['title'] != expected_title:
                raise Conflict('你已主动修改名称，本轮较早的命名请求不会覆盖它')
            data.update(title=title, titleLocked=True)
            return self._put(db, data)

    def recover(self, jobs_dir):
        """Single Web-process startup: keep partial output after an interrupted run."""
        for data in self.list():
            turn = data.get('pendingTurnId')
            if not turn:
                continue
            text, thinking, activity = '', '', []
            finished = False
            path = jobs_dir / f'{turn}.jsonl'
            if path.is_file():
                for line in path.read_text(encoding='utf-8').splitlines():
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    value = event.get('data')
                    if event['event'] == 'token' and isinstance(value, str):
                        text += value
                    elif event['event'] == 'thinking' and isinstance(value, str):
                        thinking = (thinking + value)[-4000:]
                    elif event['event'] == 'activity' and isinstance(value, str):
                        activity.append(value)
                    elif event['event'] == 'error':
                        text += f'\n\nError: {value}'
                        finished = True
                    elif event['event'] == 'done':
                        finished = True
            if not finished:
                text += '\n\n（服务重启，本轮已中断。可以重试上一条消息。）'
            self.finish(data['id'], turn, {'role': 'assistant', 'content': text or '（无输出）',
                                         'thinking': thinking, 'activity': '\n'.join(activity)}, context_complete=False)
