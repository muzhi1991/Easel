"""OpenAI-compatible chat without an OpenClaw installation or Gateway."""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

from easel.chat_runs import valid_turn_id
from easel.instance import data_root
from urllib.parse import urlsplit

import httpx
from easel.conversation_naming import TOOL as NAMING_TOOL

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SYSTEM_PROMPT = (
    "你是 Easel 社媒内容助手，用用户的语言协助写作、策划和分析。"
    "当前是模型 API 直连模式，没有本机文件、命令、浏览器或技能执行工具。"
    "仅根据对话和提供的画像、附件内容回答；不能声称已读取其他文件、"
    "执行技能、生成本地文件或发布内容。需要用户补充的信息请用文字询问。"
)


class DirectAPIError(Exception):
    """Safe user-facing diagnostics; never include credentials or upstream bodies."""


def read_settings(env_file: Path | None = None) -> dict[str, str]:
    settings = {}
    path = env_file if env_file is not None else data_root(PROJECT_ROOT) / ".env"
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                settings[key.strip()] = value.strip().strip("\"'")
    settings.update(os.environ)
    return settings


def api_mode(settings: dict[str, str]) -> bool:
    return settings.get("EASEL_CHAT_TRANSPORT", "http").strip().lower() == "api"


def api_config(settings: dict[str, str], *, require_model: bool = True) -> tuple[str, str, str]:
    base = settings.get("EASEL_DIRECT_API_BASE_URL", "").strip().rstrip("/")
    model = settings.get("EASEL_DIRECT_API_MODEL", "").strip()
    key = settings.get("EASEL_DIRECT_API_KEY", "").strip()
    try:
        url = urlsplit(base)
        valid = (url.scheme in ("http", "https") and bool(url.hostname)
                 and url.port != 0 and not url.username and not url.password
                 and not url.query and not url.fragment
                 and not any(c.isspace() or ord(c) < 32 for c in base))
    except ValueError:
        valid = False
    if not valid:
        raise DirectAPIError("请填写有效的 EASEL_DIRECT_API_BASE_URL，例如 http://localhost:50288/v1")
    if (require_model and not model) or any(c in model for c in "\r\n"):
        raise DirectAPIError("请填写 EASEL_DIRECT_API_MODEL，例如 gpt-6.1-sol")
    if any(c.isspace() for c in key) or re.search(
            r"replace_me|your[-_]?api[-_]?key|^xxx$|^\.{3}$|^<.*>$", key, re.I):
        raise DirectAPIError("EASEL_DIRECT_API_KEY 无效，请填写网关的真实 Key；无需鉴权时可留空")
    return base, model, key


def history_path(directory: Path, session: str) -> Path:
    return directory / "api" / f"{hashlib.sha256(session.encode()).hexdigest()}.json"


async def _sse_payloads(response: httpx.Response):
    data_lines = []
    async for line in response.aiter_lines():
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip())
        if not line and data_lines:
            yield "\n".join(data_lines)
            data_lines = []
    if data_lines:
        yield "\n".join(data_lines)


def _save_history(path, history):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(history, ensure_ascii=False), encoding="utf-8")
    temporary.replace(path)


def _direct_prompt(row):
    text = (row.get('agentContent') or row['content']).strip()
    return '请分析这些附件' if not text and row.get('attachments') else text


_PROVENANCE = {'_sharedIndex', '_sharedTime', '_sharedTurn'}
_SHARED_FIELDS = _PROVENANCE | {'_sharedUnverified'}


def _tagged(user, answer):
    # A quarantine flag alone is not provenance. An old pair still needs
    # question, answer and byte verification before it can acquire an index.
    return not (_PROVENANCE.isdisjoint(user) and _SHARED_FIELDS.isdisjoint(answer))


def _valid_tags(user, answer):
    # Provenance belongs only on the user half. Older tagged exchanges have
    # no turn ID, but a supplied ID must obey the shared chat contract.
    turn = user.get('_sharedTurn')
    return (_SHARED_FIELDS.isdisjoint(answer) and type(user.get('_sharedIndex')) is int
            and user['_sharedIndex'] >= 0 and '_sharedTime' in user
            and ('_sharedTurn' not in user or valid_turn_id(turn)))


def _pair_positions(messages, excluded=()):
    positions = {}
    for i, row in enumerate(messages[:-1]):
        if i not in excluded and row['role'] == 'user' and messages[i + 1]['role'] == 'assistant':
            positions.setdefault((_direct_prompt(row), messages[i + 1]['content']), []).append(i)
    return positions


def _legacy_history(history, load_shared_history, legacy_attachments=None):
    """Check inline attachments against SQLite even if the last shared write failed."""
    messages = None
    for user, answer in zip(history[::2], history[1::2]):
        tagged = _tagged(user, answer)
        if user.get('_sharedUnverified') or (tagged and not _valid_tags(user, answer)):
            continue
        payload = user['content']
        if isinstance(payload, list):
            if messages is None:
                messages, seed = load_shared_history() if load_shared_history else ([], '')
                positions = _pair_positions(messages)
            if tagged:
                index = user['_sharedIndex']
                if (index >= len(messages) or messages[index]['role'] != 'user'
                        or messages[index].get('timestamp') != user['_sharedTime']):
                    continue
                matches = [index]
            else:
                key = (_payload_text(payload).removeprefix(seed), answer['content'])
                matches = positions.get(key, ())
            rows = [messages[i] for i in matches if messages[i].get('attachments')]
            # A genuinely independent local exchange has no shared candidate.
            if (tagged or rows) and (not legacy_attachments or
                                     not any(legacy_attachments(row) == payload[1:] for row in rows)):
                continue
        yield user
        yield answer


def _payload_text(payload):
    return payload[0]['text'] if isinstance(payload, list) else payload


def _shared_history(history, messages, seed, legacy_attachments, retry_messages):
    """Reconcile the wire prefix and disk independently against committed turns.

    On retry we still have the SQLite transcript from before begin() truncated
    it. Only its verified suffix is replaced. Unrelated client exchanges stay
    on disk but never become part of a shared model request.
    """
    cutoff = len(messages) - 1
    previous = messages[:-1] if retry_messages is None else retry_messages
    candidates = {}
    if any(not _tagged(u, a) for u, a in zip(history[::2], history[1::2])):
        # An independent client may have repeated the exact same exchange.
        # Never let it claim a position already identified by a tagged pair.
        tagged_positions = {row['_sharedIndex'] for row in history[::2]
                            if type(row.get('_sharedIndex')) is int and '_sharedTime' in row}
        candidates = _pair_positions(previous, tagged_positions)

    selected, persisted = [], []
    cursor = len(previous)
    for pos in range(len(history) - 2, -1, -2):
        user, answer = history[pos:pos + 2]
        payload = user['content']
        text = _payload_text(payload)
        parts = payload[1:] if isinstance(payload, list) else []
        key = (text.removeprefix(seed), answer['content'])
        matches = candidates.get(key, ())
        tagged = _tagged(user, answer)
        if tagged:
            if not _valid_tags(user, answer):
                # Do not repair an incomplete tag from coincidentally matching text.
                persisted.extend((answer, user))
                continue
            index = user['_sharedIndex']
            if (index + 1 >= cursor
                    or previous[index]['role'] != 'user' or previous[index + 1]['role'] != 'assistant'
                    or user['_sharedTime'] != previous[index].get('timestamp')):
                continue
            # A crash between the API rename and SQLite finish may leave
            # only a partial answer. Require the exact recovered turn ID.
            reply = previous[index + 1]
            recovered = reply.get('recoveredTurnId')
            if key[0] != _direct_prompt(previous[index]) or (
                    key[1] != reply['content'] and not (recovered and recovered == user.get('_sharedTurn'))):
                continue
            # A verified retry suffix can be removed even when its file is offline.
            if index >= cutoff:
                cursor = index
                continue
            matches = (index,)
        unavailable = False
        for index in reversed(matches):
            if index + 1 >= cursor:
                continue
            row = previous[index]
            if not row.get('attachments') and not parts:
                break
            if parts and row.get('attachments'):
                actual = legacy_attachments(row) if legacy_attachments else None
                if actual is None:
                    unavailable = True
                if actual == parts:
                    break
        else:
            if unavailable:
                # Preserve the original bytes but never promote a text-only
                # match to verified provenance until the file is readable.
                persisted.extend((answer, {**user, '_sharedUnverified': True}))
                if tagged:
                    cursor = user['_sharedIndex']
            elif not tagged:
                persisted.extend((answer, user))
            continue
        cursor = index
        if index >= cutoff:
            continue
        user = {**user, '_sharedIndex': index, '_sharedTime': previous[index].get('timestamp')}
        user.pop('_sharedUnverified', None)
        selected.extend((answer, user))
        persisted.extend((answer, user))
    selected.reverse()
    persisted.reverse()
    return selected, persisted


async def stream_chat(settings: dict[str, str], content: str | list, *,
                      system: str = SYSTEM_PROMPT, history_file: Path | None = None,
                      timeout: float = 300, naming=None, thinking: str | None = None,
                      shared_messages=None, seed='', background='', legacy_attachments=None,
                      retry_messages=None, shared_turn=None, load_shared_history=None):
    """Yield (token/thinking/finish, text); persist only complete exchanges."""
    base, model, key = api_config(settings)
    history = []
    if history_file is not None and history_file.is_file():
        try:
            history = json.loads(history_file.read_text(encoding="utf-8"))
            if (not isinstance(history, list) or len(history) % 2 or
                    any(not isinstance(row, dict) or row.get('role') != ('user', 'assistant')[i % 2]
                        or 'content' not in row for i, row in enumerate(history))):
                raise ValueError
        except (OSError, ValueError):
            raise DirectAPIError("直连会话历史损坏，请新建会话") from None
    persisted = history
    if shared_messages is not None:
        history, persisted = _shared_history(history, shared_messages, seed, legacy_attachments, retry_messages)
        if seed and not persisted:
            if isinstance(content, list):
                content = [{**content[0], 'text': seed + content[0]['text']}, *content[1:]]
            else:
                content = seed + content
    else:
        history = list(_legacy_history(history, load_shared_history, legacy_attachments))
    user = {"role": "user", "content": content}
    wire_history = [{'role': m['role'], 'content': m['content']} for m in history]
    # A temporarily skipped attachment can be the only carrier of the seed.
    # Supply a wire-only fallback so recovery never replays a second stored copy.
    if seed and persisted and not any(_payload_text(m['content']).startswith(seed) for m in history[::2]):
        wire_history.insert(0, {'role': 'user', 'content': seed})
    if background:
        wire_history.insert(0, {'role': 'user', 'content': background})
    body = {"model": model, "stream": True,
            "messages": [{"role": "system", "content": system}, *wire_history, user]}
    if naming is not None:
        body['tools'] = [NAMING_TOOL]
    if thinking and any(tag in model.lower() for tag in ('gpt-5', 'gpt-6', 'o3', 'o4')):
        body['reasoning_effort'] = thinking
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    text = []
    finish_reason = None
    try:
        # Local/private gateways must bypass inherited system HTTP proxies.
        # Redirects must never forward the credential to a different destination.
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False,
                                     timeout=httpx.Timeout(timeout, connect=10)) as client:
            for attempt in range(4):
                calls = {}
                response_start = len(text)
                async with client.stream("POST", base + "/chat/completions",
                                         json=body, headers=headers) as response:
                    if response.status_code != 200:
                        raise DirectAPIError(f"API 返回 HTTP {response.status_code}，请检查地址、Key 和模型")
                    async for payload in _sse_payloads(response):
                        if payload == "[DONE]":
                            break
                        try:
                            event = json.loads(payload)
                            if not isinstance(event, dict) or event.get("error"):
                                raise ValueError
                            choices = event.get("choices") or []
                            if not choices:
                                continue  # usage-only event
                            choice = choices[0]
                            delta = choice.get("delta") or {}
                            if delta.get("tool_calls"):
                                if naming is None:
                                    raise DirectAPIError("网关要求执行工具，但 API 直连模式没有本机执行工具")
                                for fragment in delta['tool_calls']:
                                    call = calls.setdefault(fragment['index'], {'id': '', 'type': 'function',
                                        'function': {'name': '', 'arguments': ''}})
                                    call['id'] += fragment.get('id', '')
                                    for key in ('name', 'arguments'):
                                        call['function'][key] += fragment.get('function', {}).get(key, '')
                            reasoning = delta.get("reasoning_content") or delta.get("reasoning")
                            if isinstance(reasoning, str) and reasoning:
                                yield "thinking", reasoning
                            token = delta.get("content")
                            if isinstance(token, str) and token:
                                text.append(token)
                                yield "token", token
                            finish_reason = choice.get("finish_reason") or finish_reason
                        except (ValueError, TypeError, KeyError, AttributeError):
                            raise DirectAPIError("API 返回了错误或无法解析的流数据") from None
                if finish_reason != 'tool_calls' or not calls:
                    break
                if attempt == 3:
                    raise DirectAPIError('命名工具调用次数过多，请重试')
                body['messages'].append({'role': 'assistant', 'content': ''.join(text[response_start:]) or None,
                                         'tool_calls': list(calls.values())})
                for call in calls.values():
                    if call['function']['name'] != 'name_conversation':
                        raise DirectAPIError('API 请求了不支持的工具')
                    try:
                        result = naming(json.loads(call['function']['arguments']))
                    except (ValueError, TypeError) as error:
                        result = {'error': str(error)}
                    body['messages'].append({'role': 'tool', 'tool_call_id': call['id'],
                                             'content': json.dumps(result, ensure_ascii=False)})
                finish_reason = None
    except httpx.TimeoutException:
        raise DirectAPIError("API 请求超时，请检查网关或重试") from None
    except httpx.HTTPError:
        raise DirectAPIError("API 连接失败，请确认网关正在运行且地址可达") from None
    if finish_reason == "length":
        raise DirectAPIError("回复达到模型长度上限，已保留收到的内容，请重试或缩小请求")
    if finish_reason not in (None, "stop"):
        raise DirectAPIError("模型未正常完成回复，请检查网关的 finish_reason")
    if not text or finish_reason != "stop":
        raise DirectAPIError("API 流中断或返回空回复，请重试")
    if history_file is not None:
        if shared_messages is not None:
            user = {**user, '_sharedIndex': len(shared_messages) - 1,
                    '_sharedTime': shared_messages[-1]['timestamp']}
            if shared_turn:
                user['_sharedTurn'] = shared_turn
        _save_history(history_file, [*persisted, user, {"role": "assistant", "content": "".join(text)}])
    yield "finish", "stop"
