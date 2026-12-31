"""Preserve locally learned skills when preparing a clean deployment bundle."""
from __future__ import annotations

from dataclasses import dataclass
import difflib
import os
from pathlib import Path
import shutil
import sys
import unicodedata


BASE = ".easel-baseline"
SKILLS = Path("skills")
IGNORED = {"__pycache__", "node_modules", ".pytest_cache", ".git", ".venv", ".DS_Store",
           ".remotion", "models", "cookies.json", "cookie.json", "wechat-publisher.yaml",
           "wechat-publisher.yml"}


def files(folder: Path) -> dict[Path, Path]:
    """Only include distributable files. Never follow links into instance data."""
    if folder.is_symlink() or not folder.is_dir():
        raise ValueError(f"无效技能目录 {folder}")
    result = {}
    for current, dirs, names in os.walk(folder, onerror=_raise_error):
        dirs[:] = sorted(set(dirs) - IGNORED)
        for name in dirs + names:
            file = Path(current) / name
            if file.is_symlink():
                raise ValueError(f"请先检查技能目录中的软链接 {file}")
        for name in sorted(names):
            if name in IGNORED or name.startswith(".env") or name.endswith((".pyc", ".pyo")):
                continue
            file = Path(current) / name
            if not file.is_file():
                raise ValueError(f"非常规文件 {file}")
            result[file.relative_to(folder)] = file
    return result


def _raise_error(error: OSError):
    raise error


def same_file_content(left: Path | None, right: Path | None) -> bool:
    return left == right if not (left and right) else left.read_bytes() == right.read_bytes()


@dataclass(frozen=True)
class Change:
    path: Path
    before: Path | None
    local: Path | None

    def patch(self):
        def lines(file):
            return file.read_bytes().splitlines(keepends=True) if file else []
        path = str(SKILLS / self.path).encode()
        old, new = lines(self.before), lines(self.local)
        if any(b"\0" in line for line in old + new):
            return [b"Binary file changed: " + path + b"\n"]
        return difflib.diff_bytes(difflib.unified_diff, old, new,
                                  b"a/" + path if self.before else b"/dev/null",
                                  b"b/" + path if self.local else b"/dev/null")


def changes(root: Path) -> list[Change]:
    before = files(root / BASE)
    local = files(root / SKILLS)
    return [Change(key, before.get(key), local.get(key)) for key in sorted(before.keys() | local.keys())
            if not same_file_content(before.get(key), local.get(key))]


def prepare(stage: Path, previous: Path | None) -> None:
    """Only mutate a fresh, inactive extracted bundle. Never write to the live installation."""
    if not (stage / "BUILD-INFO.json").is_file() or (stage / BASE).exists() or (stage / ".easel-workspace").is_symlink():
        raise ValueError("请在刚解压的部署包中运行")
    incoming = files(stage / SKILLS)
    edits = changes(previous) if previous else []
    pending_edits = []
    conflicts = []
    # Detect case/Unicode aliases on any host, including Linux builds for macOS.
    seen = {}
    for key in [*incoming, *(edit.path for edit in edits if edit.local)]:
        for prefix in (key, *key.parents):
            canonical = unicodedata.normalize("NFD", str(prefix)).casefold()
            if seen.setdefault(canonical, prefix) != prefix:
                conflicts.append(str(prefix))
    for edit in edits:
        new = incoming.get(edit.path)
        if same_file_content(new, edit.local):
            continue
        if not same_file_content(new, edit.before):
            conflicts.append(str(edit.path))
        else:
            pending_edits.append(edit)
    final = set(incoming)
    for edit in pending_edits:
        if edit.local:
            final.add(edit.path)
        else:
            final.discard(edit.path)
    for path in final:
        if any(parent in final for parent in path.parents):
            conflicts.append(str(path))
        if len(path.parts) >= 3 and path.parts[0] == "builtin":
            entry = Path(*path.parts[:2], "SKILL.md")
            if entry not in final:
                conflicts.append(str(entry))
    # Never silently remove an entry shipped by the incoming bundle.
    conflicts.extend(str(key) for key in incoming.keys() - final if key.match("builtin/*/SKILL.md"))
    if conflicts:
        raise ValueError("新版与本地技能冲突，未写入，请先合并：\n" + "\n".join(sorted(set(conflicts))))
    (stage / BASE).mkdir(mode=0o700)
    for rel, file in incoming.items():
        dest = stage / BASE / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(file, dest)
    for edit in pending_edits:
        dest = stage / SKILLS / edit.path
        if edit.local:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(edit.local, dest)
        else:
            dest.unlink()


def protected(root: Path):
    import yaml  # Bundle preparation runs before the runtime dependencies are installed.

    for entry in sorted((root / "skills/builtin").glob("*/SKILL.md")):
        folder = entry.parent
        try:
            _, header, _ = entry.read_text(encoding="utf-8").split("---", 2)
            metadata = yaml.safe_load(header)
            layer = metadata["layer"]
        except (ValueError, KeyError, TypeError, yaml.YAMLError) as exc:
            raise ValueError(f"无法核对技能保护范围 {entry}") from exc
        if (layer == "publish" or folder.name in {"skill-my-account", "skill-account-diagnosis"}
                or (folder / "scripts").is_dir() or (folder / "src").is_dir()):
            yield folder.name


def manage(root: Path, args) -> int:
    try:
        if args.action == "protected":
            print(*protected(root), sep="\n")
            return 0
        edits = changes(root)
        if args.action == "status":
            for edit in edits:
                kind = "A" if not edit.before else "D" if not edit.local else "M"
                print(kind, edit.path)
            print(f"共 {len(edits)} 个本地变动")
        else:
            for edit in edits:
                for line in edit.patch():
                    sys.stdout.buffer.write(line)
                    if not line.endswith(b"\n"):
                        sys.stdout.buffer.write(b"\n\\ No newline at end of file\n")
        return 0
    except (ValueError, OSError) as error:
        print(error, file=sys.stderr)
        return 1
