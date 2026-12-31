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


def test_skills_root_link_and_foreign_python(tmp_path):
    from easel.commands.runtime import check_interpreter
    app = tmp_path / "app"
    app.mkdir()
    (app / "skills").symlink_to(ROOT / "skills")
    with pytest.raises(ValueError, match="链接"):
        script_path(app, "output_paths")
    (app / "BUILD-INFO.json").touch()
    with pytest.raises(ValueError, match="解释器"):
        check_interpreter(app)


@pytest.mark.parametrize("case", ["missing", "case", "unicode"])
def test_upgrade_rejects_invalid_merged_tree(tmp_path, case):
    old, new = tmp_path / "live", tmp_path / "new"
    live = bundle(old, "first")
    prepare(old, None)
    fresh = bundle(new, "first")
    if case == "missing":
        (live / "SKILL.md").unlink()
    else:
        a, b = ("Tips.md", "tips.md") if case == "case" else ("Café.md", "Cafe\u0301.md")
        (live / a).write_text("local")
        (fresh / b).write_text("remote")
    with pytest.raises(ValueError, match="冲突"):
        prepare(new, old)
    assert not (new / ".easel-baseline").exists()
    assert (fresh / "SKILL.md").read_text() == "first"


def test_lock_requires_verified_profile_state(tmp_path, monkeypatch):
    from easel.commands.hermes_skills import lock_external
    app = tmp_path / "app"
    folder = bundle(app, '---\nname: design\nlayer: "publish" # protected\n---\n')
    home = tmp_path / "profile"
    (home / "skills").mkdir(parents=True)
    (home / "config.yaml").write_text(f"skills:\n  external_dirs: ['{folder.parent}']\n")
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kwargs: calls.append(cmd))
    with pytest.raises(RuntimeError, match="未全部生效"):
        lock_external(home, folder.parent, "hermes")
    assert calls == [["hermes", "--profile", "easel", "curator", "lock", "design"]]
    (home / "skills/.usage.json").write_text('{"design":{"locked":true}}')
    lock_external(home, folder.parent, "hermes")
    assert len(calls) == 1


@pytest.mark.skipif(os.name == "nt", reason="POSIX user launcher")
def test_prepared_bundle_writes_and_serves_from_business_cwd(tmp_path):
    import asyncio
    import shutil
    import site
    import venv

    import httpx
    from web import app as web

    app, ws = tmp_path / "程序 安装", tmp_path / "业务 空间"
    bundle(app, "example")
    for filename in (".easel-instance", ".env"):
        ws.mkdir(exist_ok=True)
        (ws / filename).touch()
    (ws / "outputs").mkdir()
    shutil.copytree(ROOT / "easel", app / "easel", ignore=shutil.ignore_patterns("__pycache__"))
    tools = app / "skills/shared/scripts"
    tools.mkdir(parents=True)
    shutil.copy2(ROOT / "skills/shared/scripts/output_paths.py", tools)
    (app / "scripts").mkdir()
    installer = app / "scripts/prepare_runtime.py"
    shutil.copy2(ROOT / "scripts/prepare_runtime.py", installer)
    subprocess.run([sys.executable, "-I", "-S", str(installer), "--workspace", str(ws)], check=True)
    # Isolated prefix, no pip or network. Share only installed dependencies.
    env = app / ".venv"
    venv.create(env, with_pip=False)
    packages = next(env.glob("lib/python*/site-packages"))
    (packages / "fixture.pth").write_text("\n".join([str(app), str(ROOT / "integrations/media-adapters/src"), *site.getsitepackages()]) + "\n")
    entry = tmp_path / "easel"
    entry.symlink_to(app / "bin/easel")
    output = "outputs/新 作品/正文.md"
    run = lambda *args: subprocess.check_output([str(entry), *args], text=True, cwd=ws)
    assert str(app) in run("doctor", "--runtime")
    assert Path(run("tool", "output_paths", output).strip()) == ws / output
    run("python", "-c", "import sys,easel;from pathlib import Path;"
        "p=Path(sys.argv[1]);p.parent.mkdir();p.write_text('正文')", output)

    async def preview():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app),
                                     base_url="http://localhost") as client:
            response = await client.get("/api/media/新 作品/正文.md")
            assert response.status_code == 200 and response.content == "正文".encode()

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(web, "OUTPUTS_DIR", ws / "outputs")
        asyncio.run(preview())
