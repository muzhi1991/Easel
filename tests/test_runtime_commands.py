import os
from pathlib import Path
import subprocess
import sys
import uuid

import pytest

from easel.commands.hermes_skills import sync_skills
from easel.commands.runtime import script_path
from easel.commands.skill_updates import changes, prepare, protected
from scripts.validate_skill_commands import commands

ROOT = Path(__file__).resolve().parents[1]


def cli(cwd, *args, env=None, stdin=None):
    return subprocess.run([sys.executable, "-m", "easel", *args], cwd=cwd, input=stdin, text=True,
                          capture_output=True, env={**os.environ, "PYTHONPATH": str(ROOT), **(env or {})})


def test_short_commands_keep_workspace_interpreter_and_arguments(tmp_path):
    ws = tmp_path / "写作 工作区"
    ws.mkdir()
    result = cli(ws, "python", "-", "含 空格", "--help", env={"EASEL_ROOT": "wrong"},
                 stdin="import os,sys;print(os.getcwd(),sys.executable,os.environ['EASEL_ROOT'],*sys.argv[1:]);sys.exit(9)")
    assert result.returncode == 9
    assert result.stdout.strip() == f"{ws} {sys.executable} {ROOT} 含 空格 --help"
    assert cli(ws, "tool", "output_paths", "outputs/新 文章/稿.md").returncode == 0
    assert cli(ws, "tool", "output_paths", "outputs/../secret").returncode != 0
    assert cli(ws, "run", "article-image-sourcing", "opencli_images", "--help").returncode == 0


def test_account_refuses_unbound_session(tmp_path):
    result = cli(tmp_path, "run", "skill-wechat-publisher", "wechat_api", "list-accounts",
                 env={"HERMES_SESSION_ID": str(uuid.uuid4())})
    assert result.returncode != 0 and "画像绑定缺失" in result.stderr


@pytest.mark.parametrize("name", ["", ".", "..", "a/b", "/tmp/run", "foo.py", "-c", "x;foo", "a\\b"])
def test_reject_paths(tmp_path, name):
    with pytest.raises(ValueError):
        script_path(tmp_path, name)
    with pytest.raises(ValueError):
        script_path(tmp_path, "run", name)


def test_reject_linked_tool(tmp_path):
    tools = tmp_path / "skills/shared/scripts"
    tools.mkdir(parents=True)
    target = tmp_path / "extra.py"
    target.touch()
    (tools / "example.py").symlink_to(target)
    with pytest.raises(ValueError, match="链接"):
        script_path(tmp_path, "example")


def test_short_command_validation(tmp_path):
    doc = tmp_path / "SKILL.md"
    doc.write_text("```bash\neasel run abc render --option\neasel tool image check\n```")
    assert [args for _, args in commands(doc)] == [
        ["skills/builtin/abc/scripts/render.py", "--option"], ["skills/shared/scripts/image.py", "check"]]


def test_external_skills_never_shadowed_by_seeding(tmp_path):
    source = tmp_path / "技能 库"
    source.mkdir()
    home = tmp_path / "profiles/easel"
    home.mkdir(parents=True)
    (home / "config.yaml").write_text(f"skills:\n  external_dirs: ['{source}']\n")
    with pytest.raises(RuntimeError, match="同名副本"):
        sync_skills(source=source, root=tmp_path)
    assert not (home / "skills").exists()


def bundle(root, text):
    folder = root / "skills/builtin/design"
    folder.mkdir(parents=True)
    (root / "BUILD-INFO.json").write_text("{}")
    (folder / "SKILL.md").write_text(text)
    return folder


def test_upgrade_keeps_learning_and_conflict_does_not_write(tmp_path):
    old, new = tmp_path / "运行 目录", tmp_path / "新版本"
    live = bundle(old, "first")
    prepare(old, None)
    (live / "SKILL.md").write_text("learned")
    (live / "recipe.md").write_text("recipe")
    fresh = bundle(new, "release")
    with pytest.raises(ValueError, match="冲突"):
        prepare(new, old)
    assert (fresh / "SKILL.md").read_text() == "release"
    assert (live / "SKILL.md").read_text() == "learned"
    assert not (fresh / "recipe.md").exists()
    (fresh / "SKILL.md").write_text("first")
    (fresh / "additional.md").write_text("new")
    prepare(new, old)
    assert (fresh / "recipe.md").read_text() == "recipe"
    assert (fresh / "SKILL.md").read_text() == "learned"
    assert [v.path.name for v in changes(new)] == ["SKILL.md", "recipe.md"]
    assert b"+learned" in b"".join(changes(new)[0].patch())


def test_protected_skills():
    locked = set(protected(ROOT))
    assert {"skill-wechat-publisher", "skill-xhs-publisher", "skill-my-account", "gzh-design"} <= locked
    assert "copywriting" not in locked
