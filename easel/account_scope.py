"""One account namespace per persona; general mode retains all legacy paths.

HTTP requests use a ContextVar, child processes use an explicit environment value.
Neither changes the process-wide environment or the selected persona of another tab.
"""
from contextvars import ContextVar
import hashlib
import json
import os
import uuid
from pathlib import Path

from easel.instance import data_root
from easel.persona import valid_persona_name, PROJECT_ROOT
from easel.harnesses.store import write_json

current_persona: ContextVar[str | None] = ContextVar('account_persona', default=None)


def _hermes_file(root, native):
    digest = hashlib.sha256(native.encode()).hexdigest()
    return data_root(root) / 'outputs' / '_sessions' / 'account-scopes' / 'hermes' / (digest + '.json')


def _revision_file(root, selected):
    digest = hashlib.sha256(selected.encode()).hexdigest()
    return data_root(root) / 'outputs' / '_sessions' / 'account-scopes' / ('revision-' + digest + '.json')


def revision(root, selected):
    path = _revision_file(root, selected)
    return json.loads(path.read_text())['revision'] if path.is_file() else 'initial'


def invalidate(root, selected):
    write_json(_revision_file(root, selected), {'revision': uuid.uuid4().hex})


def bind_hermes(root, native, selected):
    """ACP is a viewer. The daemon supplies HERMES_SESSION_ID, not the viewer's env."""
    if not native or selected is None or (selected and not valid_persona_name(selected)):
        raise ValueError('Hermes 账号画像缺失或无效')
    path = _hermes_file(root, native)
    version = revision(root, selected)
    if path.exists():
        previous = json.loads(path.read_text())
        if previous.get('persona') != selected:
            raise ValueError('Hermes 账号画像与已保存的绑定不同')
    write_json(path, {'persona': selected, 'revision': version})
    return path


def managed():
    return ('HERMES_SESSION_ID' in os.environ or os.environ.get('EASEL_MANAGED_ACCOUNT') == '1'
            or os.environ.get('EASEL_AGENT_RUNTIME') == 'hermes'
            or Path(os.environ.get('HERMES_HOME', '')).parts[-2:] == ('profiles', 'easel'))


def _hermes_persona(native):
    try:
        scope = json.loads(_hermes_file(PROJECT_ROOT, native).read_text())
        selected = scope['persona']
        if (not native or not isinstance(selected, str)
                or scope['revision'] != revision(PROJECT_ROOT, selected)
                or os.environ.get('EASEL_ACCOUNT_PERSONA', selected) != selected):
            raise ValueError
        return selected
    except (KeyError, OSError, ValueError, TypeError) as exc:
        raise ValueError('Hermes 画像绑定缺失或账号已变化，已停止账号操作') from exc


def persona() -> str:
    value = current_persona.get()
    if 'HERMES_SESSION_ID' in os.environ:
        bound = _hermes_persona(os.environ['HERMES_SESSION_ID'])
        if value is not None and value != bound:
            raise ValueError('当前画像与 Hermes 绑定不一致')
        value = bound
    elif value is None:
        if managed() and 'EASEL_ACCOUNT_PERSONA' not in os.environ:
            raise ValueError('账号画像缺失')
        value = os.environ.get('EASEL_ACCOUNT_PERSONA', '')
    if value and not valid_persona_name(value):
        raise ValueError('无效的账号画像')
    return value


def key() -> str:
    value = persona()
    return hashlib.sha256(value.encode()).hexdigest()[:20] if value else ''


def directory(legacy: Path) -> Path:
    scope = key()
    return legacy / 'personas' / scope if scope else legacy


def browser_base(explicit=None) -> Path:
    # An active persona always wins over old commands containing --profile-base.
    if persona() or managed():
        return directory(Path.home() / '.easel-browser-profiles')
    return Path(explicit).expanduser() if explicit else Path.home() / '.easel-browser-profiles'


def environment(env: dict) -> dict:
    return {**env, 'EASEL_ACCOUNT_PERSONA': persona(), 'EASEL_MANAGED_ACCOUNT': '1'}


def cache_key(platform: str) -> str:
    return f'{key()}:{platform}' if key() else platform


def cookie_path(root: Path, explicit=None) -> Path:
    selected = persona()
    target = browser_base() / 'cookies.json' if selected else data_root(root) / 'cookies.json'
    if explicit:
        requested = Path(explicit).expanduser()
        if managed() and requested.resolve() != target.resolve():
            raise ValueError('账号路径与当前画像不一致，已停止操作')
        if not selected and not managed():
            return requested
    return target


def wechat_config(legacy: Path) -> Path:
    if key():
        return browser_base() / 'wechat-publisher.yaml'
    ws = data_root(PROJECT_ROOT)
    return ws / 'wechat-publisher.yaml' if ws != PROJECT_ROOT else legacy


def wechat_cache_dir(config: Path, scripts: Path) -> Path:
    return config.parent if key() or data_root(PROJECT_ROOT) != PROJECT_ROOT else scripts


def bind_session(sessions: Path, session_id: str, selected_persona: str) -> None:
    """Persist the authoritative namespace for a gateway session (no credentials)."""
    if selected_persona and not valid_persona_name(selected_persona):
        raise ValueError('无效的账号画像')
    directory = sessions / 'account-scopes'
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (hashlib.sha256(session_id.encode()).hexdigest() + '.json')
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps({'persona': selected_persona}, ensure_ascii=False), encoding='utf-8')
    os.replace(temporary, path)
