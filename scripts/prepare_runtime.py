"""Prepare a freshly extracted deployment bundle, without touching the running service."""
import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from easel.commands.skill_updates import prepare


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", required=True, type=Path)
    parser.add_argument("--previous", type=Path, help="previous installation for local skill changes")
    args = parser.parse_args()
    ws = args.workspace.resolve(strict=True)
    if not (ws / ".easel-instance").is_file() or not (ws / "outputs").is_dir() or not (ws / ".env").is_file():
        parser.error("业务工作空间未就绪")
    if any((ROOT / item).exists() or (ROOT / item).is_symlink()
           for item in (".env", ".easel-workspace", "outputs", "bin")):
        parser.error("部署包已有实例文件，请使用干净的部署包")
    try:
        prepare(ROOT, args.previous)
    except ValueError as error:
        parser.error(str(error))
    (ROOT / ".easel-workspace").symlink_to(ws, target_is_directory=True)
    (ROOT / ".env").symlink_to(".easel-workspace/.env")
    (ROOT / "outputs").symlink_to(".easel-workspace/outputs", target_is_directory=True)
    (ROOT / "bin").mkdir()
    launcher = ROOT / "bin/easel"
    launcher.write_text("""#!/bin/sh
set -eu
self=$0
if [ -L "$self" ]; then
    self=$(readlink "$self")
    case "$self" in /*) ;; *) echo "easel requires an absolute symlink" >&2; exit 1;; esac
fi
root=$(CDPATH= cd -P "$(dirname "$self")/.." && pwd)
exec "$root/.venv/bin/python" -I -m easel "$@"
""")
    launcher.chmod(0o755)


if __name__ == "__main__":
    main()
