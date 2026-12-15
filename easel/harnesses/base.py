"""Internal contract for agent harness integrations."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable, Protocol


class HarnessError(Exception):
    pass


Emit = Callable[[str, str], None]
Ask = Callable[[list[dict]], Awaitable[dict[str, list[str]]]]
Bind = Callable[[str], None]


@dataclass(frozen=True)
class Descriptor:
    id: str
    label: str
    protocol: str
    install_hint: str


@dataclass(frozen=True)
class RunRequest:
    prompt: str
    cwd: Path
    env: dict[str, str]
    native_id: str = ""
    model: str = ""
    sandbox: str = "workspace-write"
    timeout: int = 1800
    command: tuple[str, ...] = ()
    session_key: str = ""
    codex_auto_approve: bool = False
    codex_effort: str = ""
    images: tuple[str, ...] = ()
    before_prompt: Callable[[str], None] | None = None
    hermes_auto_approve: bool = False
    turn_context: str = ""
    agent_workspace: Path | None = None
    instruction_revision: str = ""

    @property
    def session_cwd(self) -> Path:
        return self.agent_workspace or self.cwd


class Adapter(Protocol):
    descriptor: Descriptor

    async def run(self, request: RunRequest, emit: Emit, ask: Ask, bind: Bind) -> None: ...
