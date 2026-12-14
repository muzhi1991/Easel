"""Register verified OpenClaw server conversations without editing a single message."""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import tempfile

from easel import hermes_history
from easel.conversations import Conversations
from easel.direct_api import history_path
from easel.harnesses import store
from easel.harnesses.base import HarnessError
from easel.persona import valid_persona_name


def prepare(root: Path, *, apply=False, expected=None):
    sessions = root / 'outputs' / '_sessions'
    source = sessions / 'conversations.sqlite'
    if not source.is_file():
        raise HarnessError('未找到服务端会话库')
    with tempfile.TemporaryDirectory() as tmp:
        path = source
        if not apply:
            path = Path(tmp) / 'check.sqlite'
            with sqlite3.connect(source.as_uri() + '?mode=ro', uri=True) as src, sqlite3.connect(path) as dst:
                src.backup(dst)
        with Conversations(path).transaction() as db:
            rows = db.execute('SELECT id,data FROM conversations WHERE deleted=0 ORDER BY id').fetchall()
            digest = hashlib.sha256()
            counts = Counter()
            for identifier, raw in rows:
                item = json.loads(raw)
                key = item['agentSessionId']
                persona = item.get('persona') or ''
                digest.update(raw.encode())
                if (not re.fullmatch('[A-Za-z0-9_-]{1,120}', key)
                        or identifier != item['id'] or identifier != 'shared_' + key
                        or item.get('source') != 'server' or item.get('pendingTurnId')
                        or (persona and (not valid_persona_name(persona)
                                         or not (root / 'profiles' / persona).is_dir()))):
                    raise HarnessError('对话归属不明、画像缺失或有未完成的轮次')
                existing = hermes_history.lookup(db, key, identifier)
                if existing:
                    hermes_history.check(existing, item)
                    counts['registered'] += 1
                    continue
                owner = store.binding(sessions, key).get('runtime')
                last = store.read_json(sessions / ('web_' + key + '.json'))
                pin = sessions / (key + '.transport')
                if (owner not in (None, 'openclaw') or history_path(sessions, key).exists()
                        or last.get('runtime') not in (None, 'openclaw')
                        or last.get('status') not in (None, 'done')):
                    raise HarnessError('会话属于其他引擎或执行未完成')
                regular = (item.get('sessionKey') == key and
                           (owner == 'openclaw' or (pin.is_file() and
                            pin.read_text().strip() in ('cli', 'http', 'gateway'))))
                if not regular and not (item.get('contextPending') and not item.get('sessionKey')
                                        and not owner and not pin.exists() and not last):
                    raise HarnessError('会话缺少可验证的原引擎归属，已取消整批接管')
                hermes_history.register(db, item, 'openclaw' if regular else 'transfer')
                counts['openclaw' if regular else 'transfer'] += 1
                counts['messages'] += len(item['messages'])
            stamp = digest.hexdigest()
            if apply and expected != stamp:
                raise HarnessError('会话已变化，请停写、核对快照后重新登记')
            return dict(counts, total=len(rows), fingerprint=stamp)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path.cwd())
    parser.add_argument('--apply', metavar='FINGERPRINT', help='停写备份后指定试算所得的指纹')
    args = parser.parse_args()
    print(json.dumps(prepare(args.root.resolve(), apply=args.apply is not None, expected=args.apply)))


if __name__ == '__main__':
    main()
