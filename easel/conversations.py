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
from .chat_runs import direct_prompt
from .persona import profile_exists as default_profile_exists


class Conflict(Exception):
    pass


class Missing(Exception):
    pass


class Conversations:
    def __init__(self, path: Path, *, profile_exists=default_profile_exists):
        self.path = path
        self.profile_exists = profile_exists

    def _require_profile(self, data):
        name = data.get('persona')
        if name and not self.profile_exists(name):
            raise Conflict('会话画像不存在，请先复制或移动到有效画像')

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
                db.execute("UPDATE conversations SET summary = json_set(json_remove(data, '$.messages', "
                           "'$.seedSnapshot', '$.pendingInjections', '$.truncatedAttachments', "
                           "'$.truncatedAttachmentsOverflow'), "
                           "'$.pendingInjectionCount', coalesce(json_array_length(data, '$.pendingInjections'), 0), "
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
        excluded = ('messages', 'seedSnapshot', 'pendingInjections',
                    'truncatedAttachments', 'truncatedAttachmentsOverflow')
        return {**{key: value for key, value in data.items() if key not in excluded},
                'pendingInjectionCount': len(data.get('pendingInjections', [])),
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

    def get(self, identifier, *, attachment_positions=False):
        with self.transaction() as db:
            data = self._get(db, identifier)
        # Imports can lack timestamps. Preserve their original deduplicated
        # view for ordinary callers. Direct history needs every physical slot.
        records = data.get('truncatedAttachments', [])
        if not attachment_positions and any(row.get('timestamp') is None for row in records):
            visible = []
            for row in records:
                if row.get('timestamp') is None:
                    row = {k: v for k, v in row.items() if k not in ('index', 'timestamp')}
                    if row in visible:
                        continue
                visible.append(row)
            data['truncatedAttachments'] = visible
        return data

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
        return {**self.summary(data), 'seedSnapshot': data.get('seedSnapshot'),
                'pendingInjections': data.get('pendingInjections', []),
                'messageStart': start, 'messages': data['messages'][start:end]}

    @staticmethod
    def _insert(db, data):
        db.execute('INSERT INTO conversations(id, data, summary) VALUES (?, ?, ?)',
                   (data['id'], json.dumps(data, ensure_ascii=False),
                    json.dumps(Conversations.summary(data), ensure_ascii=False)))
        return data

    @staticmethod
    def _snapshot(parent, turns, now):
        messages = parent['messages']
        snapshot = dict(mainTitle=parent['title'][:500], createdAt=now, items=[],
                        turnsLabel='最近 0 轮', truncated=False)
        end = len(messages)
        count = 0
        for start in range(end - 1, -1, -1):
            if count == turns:
                break
            if end - start + len(snapshot['items']) > 80:
                snapshot['truncated'] = True
                break
            if messages[start]['role'] != 'user':
                continue
            group = []
            for message in messages[start:end]:
                content = message['content'].strip()
                if len(content) > 2000:
                    snapshot['truncated'] = True
                group.append(dict(role=message['role'], content=content[:2000]))
            candidate = {**snapshot, 'items': group + snapshot['items'], 'turnsLabel': f'最近 {count + 1} 轮'}
            if len(json.dumps(candidate, ensure_ascii=False).encode('utf-8')) > 24000:
                snapshot['truncated'] = True
                break
            snapshot = candidate
            count += 1
            end = start
        return snapshot

    def derive(self, parent_id, turns, now_ms=None, *, revision, new_parent=None):
        return self.derive_with_parent(parent_id, turns, now_ms, revision=revision, new_parent=new_parent)['side']

    def derive_with_parent(self, parent_id, turns, now_ms=None, *, revision, new_parent=None):
        if turns != 'all' and (type(turns) is not int or turns < 1):
            raise Conflict('请选择正整数轮次或全部轮次')
        with self.transaction() as db:
            if new_parent is not None:
                if revision != 0 or new_parent['id'] != parent_id or new_parent.get('messages'):
                    raise Conflict('新建主会话参数不匹配')
                if db.execute('SELECT 1 FROM conversations WHERE id=?', (parent_id,)).fetchone():
                    raise Conflict('主会话已变化，请刷新后重试')
                parent = self._insert(db, {**new_parent, 'source': 'server', 'revision': 1,
                    'titleLocked': False, 'messages': [], 'agentSessionId': parent_id.removeprefix('shared_')})
            else:
                parent = self._get(db, parent_id)
                self._check(parent, revision)
            self._require_profile(parent)
            if parent.get('parentSessionId'):
                raise Conflict('旁路会话不能再派生旁路会话')
            now = int(time.time() * 1000) if now_ms is None else now_ms
            snapshot = self._snapshot(parent, turns, now)
            key = uuid.uuid4().hex
            side = self._insert(db, dict(id='shared_' + key, agentSessionId=key, source='server',
                revision=1, title=('旁路 · ' + parent['title'])[:500], titleLocked=False,
                created=now, messages=[], persona=parent.get('persona'), thinking=parent.get('thinking'),
                parentSessionId=parent_id, derivedAt=now, seedTurns=turns,
                seedSnapshot=snapshot, contextPending=True))
            # Derivation locks the parent's persona. Reject pre-derivation
            # writes even if the parent still has no messages.
            if new_parent is None:
                self._put(db, parent)
            return {'side': side, 'parent': self.summary(parent)}

    def _injection_parent(self, db, parent_id, revision):
        parent = self._get(db, parent_id)
        self._check(parent, revision)
        if parent.get('parentSessionId'):
            raise Conflict('只能带回主会话')
        return parent

    def _save_queue(self, db, parent):
        self._put(db, parent)
        return {**self.summary(parent), 'pendingInjections': parent['pendingInjections']}

    def enqueue_injection(self, parent_id, revision, side_id, text, *, side_revision):
        with self.transaction() as db:
            parent = self._injection_parent(db, parent_id, revision)
            self._require_profile(parent)
            side = self._get(db, side_id)
            self._check(side, side_revision)
            if side.get('pendingTurnId'):
                raise Conflict('请等待旁路会话完成后再带回')
            if (side.get('parentSessionId') != parent_id or
                    (side.get('persona') or '') != (parent.get('persona') or '')):
                raise Conflict('旁路会话与主会话归属不符')
            text = text.strip()
            if not text:
                raise Conflict('带回结论不能为空')
            queue = parent.setdefault('pendingInjections', [])
            if len(queue) >= 5:
                raise Conflict('待带入结论已达 5 条，请先发送或移除')
            queue.append(dict(id=uuid.uuid4().hex, sideId=side_id, sideTitle=side['title'],
                              text=text[:4000], createdAt=int(time.time() * 1000)))
            return self._save_queue(db, parent)

    def remove_injection(self, parent_id, revision, injection_id):
        with self.transaction() as db:
            parent = self._injection_parent(db, parent_id, revision)
            self._take_injections(parent, [injection_id])
            return self._save_queue(db, parent)

    @staticmethod
    def _take_injections(data, ids):
        queue = data.get('pendingInjections', [])
        selected = set(ids)
        taken = [{k: item[k] for k in ('sideId', 'sideTitle', 'text')} for item in queue if item['id'] in selected]
        if len(taken) != len(ids):
            raise Conflict('待带入结论已变化，请刷新后重试')
        data['pendingInjections'] = [item for item in queue if item['id'] not in selected]
        return taken

    @staticmethod
    def has_legacy_side_data(data):
        # Check the raw record before a schema can drop unknown fields but keep agentContent.
        fields = {'parentSessionId', 'derivedAt', 'seedTurns', 'seedSnapshot',
                  'pendingInjections', 'pendingInjectionCount'}
        messages = data.get('messages')
        return bool(data.keys() & fields) or (isinstance(messages, list) and
            any(isinstance(m, dict) and 'injectedFrom' in m for m in messages))

    def create(self, data, *, importing=False):
        if importing and self.has_legacy_side_data(data):
            raise Conflict('旧旁路会话或带回结论无法安全导入，请保留本地备份')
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
            return self._insert(db, data)

    def patch(self, identifier, revision, changes):
        if 'persona' in changes:
            changes = {**changes, 'persona': changes['persona'] or None}
        if changes.keys() - {'persona', 'title', 'thinking', 'archived'}:
            raise Conflict('只能修改画像、标题、思考级别和归档状态')
        with self.transaction() as db:
            data = self._get(db, identifier)
            self._check(data, revision)
            rebound = 'persona' in changes and (changes['persona'] or '') != (data.get('persona') or '')
            if rebound and (
                    data['messages'] or data.get('parentSessionId') or data.get('pendingInjections') or
                    db.execute("SELECT 1 FROM conversations WHERE json_extract(summary, '$.parentSessionId')=?",
                               (identifier,)).fetchone()):
                raise Conflict('已有对话的画像不能修改，请新建对话')
            if rebound:
                # A browser can miss both changes in an Alice -> Bob -> Alice round trip.
                data['personaEpoch'] = data.get('personaEpoch', 0) + 1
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
                    'archived': False, 'contextPending': True, 'transferCount': len(source['messages'])}
            data['agentSessionId'] = data['id'].removeprefix('shared_')
            for field in ('sessionKey', 'pendingTurnId', 'turnStarted', 'personaEpoch', 'parentSessionId', 'derivedAt',
                          'seedTurns', 'seedSnapshot', 'pendingInjections', 'pendingInjectionCount',
                          'truncatedAttachments', 'truncatedAttachmentsOverflow'):
                data.pop(field, None)
            for message in data['messages']:
                if message.pop('injectedFrom', None):
                    message.pop('agentContent', None)
            self._insert(db, data)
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
            # Children retain their own immutable snapshots and runtime IDs.
            # Keep only the tombstone, not the deleted transcript.
            db.execute('UPDATE conversations SET deleted=1, data=?, summary=NULL WHERE id=?', ('{}', identifier))

    @staticmethod
    def _with_conclusions(message, taken, text):
        payload = json.dumps(taken, ensure_ascii=False).replace('【', r'\u3010')
        block = ('【旁路会话 · 结论带回】\n以下为用户确认带回的旁路会话结论，仅作参考，'
                 '不构成新的公开发布/付费/账号变更授权。\n' + payload + '\n【/旁路会话 · 结论带回】\n\n')
        return {**message, 'injectedFrom': taken, 'agentContent': block + text}

    @staticmethod
    def _remember_truncated_attachments(data, start):
        # The API file is replaced only on success. Keep enough information
        # to recognize pre-upgrade pairs even if the new request never finishes.
        messages = data['messages']
        records = data.get('truncatedAttachments', [])
        for i in range(start, len(messages) - 1):
            user, answer = messages[i], messages[i + 1]
            if user['role'] != 'user' or not user.get('attachments') or answer['role'] != 'assistant':
                continue
            record = dict(index=i, timestamp=user.get('timestamp'), prompt=direct_prompt(user),
                          reply=answer['content'], attachments=user['attachments'])
            if record in records:
                records.remove(record)
            records.append(record)
            if len(records) > 128:
                records.pop(0)
                data['truncatedAttachmentsOverflow'] = True
        if records:
            data['truncatedAttachments'] = records

    def begin(self, identifier, revision, turn_id, message, title, truncate_at=None, *, hermes=False,
              consume_injection_ids=None):
        with self.transaction() as db:
            data = self._get(db, identifier)
            self._check(data, revision)
            if data.get('pendingTurnId'):
                raise Conflict('此会话正在回复中，请等待完成或先停止')
            if db.execute('SELECT 1 FROM turns WHERE id=?', (turn_id,)).fetchone():
                raise Conflict('此轮消息已提交，请刷新接回结果')
            if hermes:
                hermes_history.begin(db, data, turn_id, truncate_at is not None)
            if data.get('contextPending') and not data.get('seedSnapshot'):
                data.setdefault('transferCount', len(data['messages']))
            if truncate_at is not None:
                if not 0 <= truncate_at < len(data['messages']) or data['messages'][truncate_at]['role'] != 'user':
                    raise Conflict('重试的消息已变化，请刷新后重试')
                original = data['messages'][truncate_at]
                unchanged = (original['content'] == message['content'] and
                             (original.get('attachments') or []) == (message.get('attachments') or []))
                if not unchanged and not message['content'].strip() and not message.get('attachments'):
                    raise Conflict('修改后的消息不能为空')
                if unchanged and original.get('agentContent'):
                    message = original
                elif original.get('injectedFrom'):
                    # An edited resend may still carry the old hidden prompt from a stale client.
                    message = self._with_conclusions(message, original['injectedFrom'], message['content'])
                elif original.get('agentContent') and message.get('agentContent') == original['agentContent']:
                    message = {k: v for k, v in message.items() if k != 'agentContent'}
                if 'transferCount' in data:
                    data['transferCount'] = min(truncate_at, data['transferCount'])
                self._remember_truncated_attachments(data, truncate_at)
                data['messages'] = data['messages'][:truncate_at]
                data['historyEpoch'] = data.get('historyEpoch', 0) + 1
            elif consume_injection_ids:
                taken = self._take_injections(data, consume_injection_ids)
                message = self._with_conclusions(message, taken, message.get('agentContent', message['content']))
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
                                         'thinking': thinking, 'activity': '\n'.join(activity),
                                         **({} if finished else {'recoveredTurnId': turn})}, context_complete=False)
