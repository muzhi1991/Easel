"""Hermes Agent integration through its ACP v1 stdio server."""
from __future__ import annotations

import asyncio
import os
import subprocess
from pathlib import Path
from collections.abc import Mapping
from dataclasses import replace
from urllib.parse import urlsplit

from easel.instance import data_root
from easel.manual_publish import publishing_mode
from easel.persona import hermes_turn
from .acp import ACPAdapter
from .base import Descriptor, HarnessError, RunRequest
from .commands import hermes_command


class HermesAdapter(ACPAdapter):
    descriptor = Descriptor(
        "hermes", "Hermes Agent", "ACP v1",
        "安装 Hermes Agent，并运行 `hermes pm install --extra acp`；创建并配置独立的 easel profile，详见 docs/agent-harnesses.md",
    )

    def launch_command(self) -> tuple[str, ...]:
        return hermes_command(profile="easel")

    @staticmethod
    def _profile_env(env: Mapping[str, str]) -> dict[str, str]:
        """Pass only runtime necessities; provider secrets remain in Hermes's profile."""
        allowed = {
            "PATH", "HOME", "USER", "LOGNAME", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
            "TEMP", "TMP", "TMPDIR", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT",
            "LANG", "LC_ALL", "LC_CTYPE", "TERM", "COLORTERM", "PWD",
            "HERMES_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_RUNTIME_DIR",
            "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
            # The daemon can outlive this ACP viewer. Resolve the persona from the native ID.
            "EASEL_ROOT", "EASEL_AGENT_RUNTIME", "REMOTION_PROJECT",
            "EASEL_PUBLISH_MODE", "EASEL_CALENDAR_AUTORECORD",
            "EASEL_MAX_SKILLS_IN_PROMPT", "EASEL_MAX_SKILLS_PROMPT_CHARS",
        }
        proxy_names = {"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"}
        safe = {}
        for key, value in env.items():
            normalized = key.upper()
            if normalized not in allowed:
                continue
            if normalized in proxy_names:
                try:
                    parsed = urlsplit(value)
                    if parsed.username is not None or parsed.password is not None:
                        continue
                except ValueError:
                    continue
            safe[key] = value
        return safe

    def auto_permission(self, request: RunRequest, params: dict) -> str | None:
        # Hermes also sends clarify and model-change cards via request_permission.
        # Only its command and edit cards represent tool execution.
        if not request.hermes_auto_approve:
            return None
        tool = params.get("toolCall") or {}
        if tool.get("kind") not in ("execute", "edit"):
            return None
        options = params.get("options") or []
        grants = [item.get("optionId") for item in options if item.get("kind") == "allow_once"]
        # Never persist an allowlist in the shared profile or choose a user answer.
        if grants != ["allow_once"]:
            return None
        if any(item.get("optionId") == "allow_once" and item.get("kind") != "allow_once" for item in options):
            return None
        return "allow_once"

    async def run(self, request, emit, ask, bind):
        # request.command is retained as a fake-process injection point for tests.
        command = request.command or self.launch_command()

        def prepare(native):
            from easel.account_scope import bind_hermes
            if "EASEL_ACCOUNT_PERSONA" in request.env:
                try:
                    bind_hermes(request.cwd, native, request.env["EASEL_ACCOUNT_PERSONA"])
                except (OSError, ValueError) as exc:
                    raise HarnessError("无法确认 Hermes 账号画像，已停止提交") from exc
            if request.instruction_revision and not request.native_id:
                from easel.commands.hermes_workspace import session_stamp
                from .store import write_json
                write_json(session_stamp(request.session_cwd, native),
                           {"revision": request.instruction_revision})
            if request.before_prompt:
                request.before_prompt(native)

        # Read the host's preference before stripping the environment for ACP.
        auto = request.env.get("EASEL_HERMES_AUTO_APPROVE") == "1" and request.sandbox == "workspace-write"
        workspace = data_root(request.cwd)
        if workspace != request.cwd:
            from easel.commands.hermes_workspace import refresh_session, sync

            home = request.env.get("HERMES_HOME")
            if home and Path(home).expanduser().resolve() not in (
                    Path.home() / ".hermes", Path.home() / ".hermes/profiles/easel"):
                raise HarnessError("Hermes profile 与工作空间不匹配")
            revision = await asyncio.to_thread(sync, request.cwd)
            if request.native_id:
                await asyncio.to_thread(refresh_session, workspace, request.native_id,
                                        revision, command[0], self._profile_env(request.env))
            prompt = hermes_turn(
                request.prompt, request.env.get("EASEL_ACCOUNT_PERSONA"), context=request.turn_context,
                manual=publishing_mode(request.env) == "manual", sandbox=request.sandbox,
                auto=auto, video=request.env.get("REMOTION_PROJECT", ""), project_root=request.cwd)
            request = replace(request, prompt=prompt, agent_workspace=workspace, instruction_revision=revision)

        await super().run(replace(request, command=command, env=self._profile_env(request.env),
                                  before_prompt=prepare, hermes_auto_approve=auto), emit, ask, bind)

    async def set_model(self, rpc, result, session_id: str, model: str) -> None:
        await rpc.call("session/set_model", {"sessionId": session_id, "modelId": model})


def available() -> bool:
    """Return whether ACP is installed without exposing CLI output or credentials."""
    command = list(hermes_command(profile="easel")) + ["--check"]
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=10,
            env=HermesAdapter._profile_env(os.environ),
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0
