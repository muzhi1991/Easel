"""Resolve Easel tools without changing the caller's working directory."""
from __future__ import annotations

import os
from pathlib import Path
import re
import sys

from easel.instance import data_root


ARG_COUNTS = {"python": 0, "tool": 1, "run": 2}


def relative_script(name: str, skill: str | None = None) -> Path:
    """Only top-level Python scripts in the selected installation are commands."""
    parts = ["shared"] if skill is None else ["builtin", skill]
    if not all(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", token) for token in [*parts, name]):
        raise ValueError("请使用技能目录名和脚本名，不含路径或 .py 后缀")
    return Path("skills", *parts, "scripts", name + ".py")


def script_path(root: Path, name: str, skill: str | None = None) -> Path:
    path = root.resolve()
    for part in relative_script(name, skill).parts:
        path /= part
        if path.is_symlink():
            raise ValueError("工具路径不能经过软链接")
    entry = path.parents[1] / "SKILL.md"
    if path.resolve() != path or not path.is_file() or (skill and (entry.is_symlink() or not entry.is_file())):
        raise ValueError(f"找不到 Easel 工具 {name}")
    return path


def check_interpreter(root: Path) -> None:
    if (root / "BUILD-INFO.json").is_file() and Path(sys.prefix).resolve() != (root / ".venv").resolve():
        raise ValueError("解释器与安装目录不匹配，请使用安装目录的 bin/easel")


def execute(root: Path, command: str, args: list[str]) -> int:
    """Pass through Python flags, script arguments, stdio, signals and exit status."""
    try:
        check_interpreter(root)
        if command == "tool":
            args = [str(script_path(root, args[0])), *args[1:]]
        elif command == "run":
            args = [str(script_path(root, args[1], args[0])), *args[2:]]
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2
    python = Path(sys.executable)
    env = dict(os.environ, EASEL_ROOT=str(root))
    env["PATH"] = os.pathsep.join([str(python.parent), env.get("PATH") or os.defpath])
    if sys.prefix != sys.base_prefix:
        env["VIRTUAL_ENV"] = sys.prefix
    env.pop("PYTHONHOME", None)
    env.pop("PYTHONPATH", None)
    os.execve(python, [str(python), *args], env)


def check_runtime(root: Path) -> int:
    from importlib.util import find_spec
    try:
        check_interpreter(root)
        tool = script_path(root, "output_paths")
    except ValueError as error:
        print(error, file=sys.stderr)
        return 1
    print("程序目录", root)
    print("业务目录", data_root(root))
    print("Python", sys.executable, sys.version.split()[0])
    print("内置技能", len(list((root / "skills/builtin").glob("*/SKILL.md"))))
    missing = [name for name in ("easel_media_adapters", "PIL", "fastapi") if not find_spec(name)]
    if missing:
        print("缺少依赖", ", ".join(missing), file=sys.stderr)
        return 1
    print("共享工具", tool)
    return 0
