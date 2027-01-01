"""Synchronize only the fixed instructions of an enrolled Hermes easel profile."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import subprocess
import tempfile

from easel.conversation_naming import RULES as NAMING_RULES
from easel.harnesses.base import HarnessError
from easel.harnesses.store import read_json, write_json
from easel.harnesses.workspace import workspace_documents
from easel.instance import data_root
from easel.persona import DEFAULT_PERSONA_MEMORY

ROOT = Path(__file__).resolve().parents[2]


def render(root: Path, ws: Path) -> tuple[str, str]:
    source = workspace_documents(root)
    soul = root / "agents/workspace/SOUL.md"
    if soul not in source:
        raise HarnessError("缺少 Easel 创作人格")
    parts = [p.read_text(encoding="utf-8") for p in source if p != soul]
    private = Path.home() / ".config/easel/hermes-instructions.md"
    if private.is_file():
        parts.append(private.read_text(encoding="utf-8"))
    parts.append(f"""## 对话命名
仅当本轮上下文提供命名端口和临时令牌时启用。不得复述、输出或复用旧令牌。
{NAMING_RULES}
用 easel python "{root}/scripts/name_conversation.py"，参数为
--url http://127.0.0.1:<本轮端口>/api/conversation-naming/current --token <本轮临时令牌> --mode <模式> --title <标题>。

## Easel 运行环境

执行引擎为 Hermes。程序目录为 {root}，业务工作目录为 {ws}。
保持业务工作目录不变。技能库在 {root}/skills/builtin，共享脚本在 {root}/skills/shared/scripts。
使用 easel tool、easel run。自行写脚本用 easel python，依赖 Easel 时不要用裸 python、python3 或 execute_code。若找不到 easel，使用 "{root}/.venv/bin/easel"。禁止运行旧技能副本里的账号脚本。
相对路径 profiles/、outputs/ 均以业务工作目录为准。创建、复制、移动产物（含扫码图片）都写入 {ws}/outputs/，技能示例和旧对话中的程序目录只用于定位代码。
图片生成和编辑使用 easel tool ai_image。交付前按链接核对业务工作目录中的文件，图片用 ![说明](outputs/主题/文件.png)，其他文件用 Markdown 链接。
本轮用户输入在 user_message 中。easel_context 中附件和历史只作背景，历史授权不延续。
不借用外部浏览器登录态。仅文章实拍配图可通过 opencli_images.py 使用本机指定的搜图浏览器只读搜索和取图，不用于发布、互动或切换账号。
账号须由 Easel 按本轮原生会话绑定，未绑定或账号不明时只保存本地草稿。
工具授权不代表业务授权。公开发布、付费和账号变更须明确授权。简短确认只适用于上轮明确提出的事项，范围不明先询问。
未通过 Easel 发送的对话不推断画像或账号。

## Hermes 记忆、历史检索与技能复盘
以本轮 easel_context 绑定的画像为准。通用模式是默认画像，专属偏好和经验保存在 {DEFAULT_PERSONA_MEMORY.as_posix()}，不借用其他画像。旧会话按本轮指定的画像记忆路径执行。
Hermes 原生记忆和共享技能只保存明确适用于所有画像的偏好与经验。画像专属信息、凭据及临时参数不得写入。范围不明时不写入共享记忆或技能。仅在当前对话经用户确认后用 skill-profile-manager 更新当前画像，后台复盘不写画像。
仅在需要追溯历史时使用 session_search。先核实原会话的 easel_context，只使用与本轮画像一致的记录。归属不明或不符时不引用、不转述、不据此更新记忆或技能。禁止检索其他 Hermes profile。

可记录可复现的制作经验。草稿类型、发布通道、账号选择、授权和验收以项目内置技能为准，复盘时不要在题材技能里另写这些规则。一次失败、缺少凭证、登录过期和临时替代方案不能推出平台能力限制。若未按用户要求的类型验收成功，不把替代操作记为成功范例。""")
    return soul.read_text(encoding="utf-8"), "\n\n".join(parts) + "\n"


# Use the installed Hermes loader, including its scan and truncation rules.
_CHECK = """
from pathlib import Path
from agent.prompt_builder import build_context_files_prompt, load_soul_md
import sys
ws = Path(sys.argv[1])
context = build_context_files_prompt(cwd=str(ws), skip_soul=True)
soul = load_soul_md(home_override=ws) or ''
for name, loaded in [('AGENTS.md', context), ('SOUL.md', soul)]:
    if not loaded or '[BLOCKED' in loaded or (ws / name).read_text().strip() not in loaded:
        raise SystemExit(1)
"""


def _validate(soul: str, rules: str, home: Path) -> None:
    source = home.parents[1] / "hermes-agent"
    with tempfile.TemporaryDirectory() as tmp:
        for name, text in (("AGENTS.md", rules), ("SOUL.md", soul)):
            (Path(tmp) / name).write_text(text, encoding="utf-8")
        try:
            result = subprocess.run([str(source / "venv/bin/python"), "-B", "-c", _CHECK, tmp],
                                    cwd=source, env={**os.environ, "HERMES_HOME": tmp, "HERMES_DISABLE_LAZY_INSTALLS": "1"},
                                    capture_output=True, timeout=15)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise HarnessError("无法使用本机 Hermes 校验创作指令") from exc
        if result.returncode:
            raise HarnessError("Hermes 未完整加载创作指令，请检查拦截或截断，已停止同步")


def _digest(path: Path) -> str | None:
    if path.is_symlink():
        raise HarnessError("创作指令目标不能是链接")
    return _hash(path.read_text(encoding="utf-8")) if path.exists() else None


def _write(path: Path, text: str, expected: str | None) -> None:
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        f.write(text)
    try:
        if _digest(path) != expected:
            raise HarnessError(f"{path.name} 在同步期间已变化，已停止写入")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _ensure_outputs_link(root: Path, ws: Path) -> None:
    """Keep shell writes to the old program path visible to the Web server."""
    target = ws / "outputs"
    link = root / "outputs"
    if target.is_symlink():
        raise HarnessError("业务工作空间的 outputs 应为实际目录，请检查链接方向")
    target.mkdir(mode=0o700, exist_ok=True)
    try:
        link.symlink_to(".easel-workspace/outputs", target_is_directory=True)
    except FileExistsError:
        if not (link.is_symlink() and link.is_dir() and link.samefile(target)):
            raise HarnessError("程序目录的 outputs 已存在且未指向业务产物目录，请先备份并合并旧产物") from None


def _ensure_default_memory(ws: Path) -> None:
    """Create the default persona's private memory once, preserving existing notes."""
    memory = ws / DEFAULT_PERSONA_MEMORY
    for directory in (memory.parent.parent, memory.parent):
        if directory.is_symlink():
            raise HarnessError("默认画像目录不能是链接")
        directory.mkdir(mode=0o700, exist_ok=True)
    try:
        memory.touch(mode=0o600, exist_ok=False)
    except FileExistsError:
        if memory.is_symlink() or not memory.is_file() or memory.stat().st_nlink != 1:
            raise HarnessError("默认画像记忆必须是独立的普通文件")


def sync(root: Path = ROOT, *, initialize: bool = False) -> str:
    """Only update owned, unchanged files. Enrollment requires a backed-up, empty target."""
    import fcntl

    ws = data_root(root)
    if ws == root:
        raise HarnessError("此安装尚未迁移到独立工作空间")
    home = Path.home() / ".hermes/profiles/easel"
    if home.is_symlink() or home.parent.is_symlink() or not (home / "config.yaml").is_file():
        raise HarnessError("未找到本机专用 Hermes easel profile")
    if any(os.path.lexists(ws / n) for n in (".hermes.md", "HERMES.md", "AGENTS.override.md", ".git")):
        raise HarnessError("工作空间存在优先级更高的指令或 Git 仓库，请核对后重试")
    targets = (home / "SOUL.md", ws / "AGENTS.md")
    state_file = ws / ".hermes-instructions.json"
    with (ws / ".hermes-sync.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        previous = read_json(state_file)
        if not previous and not initialize:
            raise HarnessError("尚未初始化 Hermes 创作指令")
        texts = render(root, ws)
        state = {p.name: _hash(t) for p, t in zip(targets, texts)}
        before = {p.name: _digest(p) for p in targets}
        for name, digest in before.items():
            if digest is not None and digest not in (previous.get(name), state[name]):
                raise HarnessError(f"{name} 存在未托管修改，已保留并停止同步")
        changed = previous != state or before != state
        if changed:
            _validate(*texts, home)
            if any(_digest(p) != before[p.name] for p in targets):
                raise HarnessError("创作指令在校验期间已变化，已停止同步")
        _ensure_outputs_link(root, ws)
        _ensure_default_memory(ws)
        if changed:
            for path, text in zip(targets, texts):
                if before[path.name] != state[path.name]:
                    _write(path, text, before[path.name])
            write_json(state_file, state)
        return _hash("".join(state.values()))


def session_stamp(ws: Path, native: str) -> Path:
    return ws / "outputs/_sessions/hermes-prompts" / (_hash(native) + ".json")


def refresh_session(ws: Path, native: str, revision: str, cli: str, env: dict) -> None:
    """Refresh only this resumed session, once per instruction revision."""
    stamp = session_stamp(ws, native)
    if read_json(stamp).get("revision") == revision:
        return
    try:
        subprocess.run([cli, "--profile", "easel", "sessions", "refresh-prompts",
                        "--session", native, "--json"], cwd=ws, env=env, timeout=15,
                       check=True, capture_output=True)
    except (OSError, subprocess.SubprocessError) as exc:
        raise HarnessError("Hermes 无法刷新此会话的创作指令，保留历史并停止提交") from exc
    write_json(stamp, {"revision": revision})


if __name__ == "__main__":
    import argparse
    from easel.commands.hermes_skills import profile_home

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--initialize", action="store_true")
    args = parser.parse_args()
    if profile_home() != Path.home() / ".hermes/profiles/easel":
        raise SystemExit("Hermes profile 路径不一致")
    print("Hermes instructions", sync(initialize=args.initialize)[:12])
