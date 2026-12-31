"""One workspace identity shared by all native harness adapters."""
from __future__ import annotations

import os
from pathlib import Path

from easel.instance import data_root
from .base import HarnessError, RunRequest


def workspace_documents(root: Path) -> list[Path]:
    source = root / "agents" / "workspace"
    if not source.is_dir():
        source = Path(__file__).resolve().parents[2] / "agents" / "workspace"
    documents = sorted(source.glob("*.md"),
                       key=lambda document: (document.name != "SOUL.md",
                                             document.name != "AGENTS.md", document.name))
    if not documents or not (source / "AGENTS.md").is_file():
        raise HarnessError("缺少 agents/workspace/AGENTS.md，请检查 Easel 安装")
    return documents


def harness_instructions(request: RunRequest) -> str:
    project = request.env.get("REMOTION_PROJECT")
    video = f"视频渲染优先使用已选本机 Remotion 工程 {project}。" if project else ""
    root = request.cwd.resolve()
    data = data_root(root)
    python = root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    runtime = request.env.get("EASEL_AGENT_RUNTIME", "当前所选引擎")
    documents = "\n\n".join(
        f"## 共享工作区：{document.name}\n\n{document.read_text(encoding='utf-8')}"
        for document in workspace_documents(root))
    permission = "额外工具权限必须由用户确认，不得绕过权限限制。"
    if runtime == "hermes":
        if request.hermes_auto_approve:
            permission = "命令执行和文件编辑已由本机用户授权，无需重复询问工具权限。任务范围和业务确认要求仍然有效。"
        # Private, cross-persona instructions only. Never glob USER/MEMORY or another profile.
        rules = Path.home() / ".config" / "easel" / "hermes-instructions.md"
        if rules.is_file():
            documents += "\n\n" + rules.read_text(encoding="utf-8")
        documents += (
            "\n当前运行在 Easel 创作会话。仓库根的开发约定只适用于修改源代码。"
            "使用项目技能时必须运行项目根下的脚本，禁止执行 Hermes skills 副本中的账号脚本。"
            "通过本轮已绑定的账号操作，不自行选择账号，不修改账号环境。"
            "账号归属或登录无法确定时只保存本地草稿。"
            "仅按当前画像读写对应的 memory.md，通用模式不读取任何画像记忆。"
            "生图和编辑都通过项目 skills/shared/scripts/ai_image.py，使用设置页选定的实例。"
        )
    return (
        documents + "\n\n## 运行时项目根与执行引擎\n\n"
        f"当前执行引擎：{runtime}；权限范围：{request.sandbox}。"
        "引擎与模型供应商分开选择；只使用当前引擎真实提供的工具，不冒充其它引擎。"
        f"项目根绝对路径：{root}；从业务目录 {data} 执行 easel 命令。"
        f"技能库：{root / 'skills' / 'builtin'}；共享脚本：{root / 'skills' / 'shared' / 'scripts'}。"
        "每个 SKILL.md 是流程规范，不要求使用原生 /skill 命令；先读取对应技能再执行。"
        f"命令不可用时用 '{python}' -m easel；产物保存到 {data / 'outputs'}。"
        f"{video}"
        f"账号画像位于 {data / 'profiles'}；直接使用该实际路径，"
        "easel-profiles/ 仅在另有工作区链接时可用，不是项目根中的必需目录。"
        "遵循用户选择的画像和每轮技能提醒。配置检查只使用项目 .env 的脱敏结果，不回显凭证。"
        "公开发布、修改账号状态和其它不可逆操作必须先取得明确同意。"
        f"不要泄露凭证、私有配置或内部地址。{permission}"
    )
