"""Independent covers, including the pre-upload check. No login, upload or live model."""
from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

from PIL import Image
import pytest

ROOT = Path(__file__).resolve().parents[1]
BUILTIN = ROOT / "skills/builtin"
SHARED = ROOT / "skills/shared/scripts"
PUBLISH = BUILTIN / "skill-wechat-publisher/scripts/publish.py"


def load(path, monkeypatch):
    with monkeypatch.context() as m:
        m.syspath_prepend(str(SHARED))
        spec = importlib.util.spec_from_file_location(path.stem, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module


@pytest.fixture
def article(tmp_path):
    Image.new("RGB", (900, 1200), "red").save(tmp_path / "body.jpg")
    md = tmp_path / "article.md"
    md.write_text("# 年货里的中国式难题\n\n![年货](body.jpg)", encoding="utf-8")
    return md


def test_default_is_separate_and_repeatable(article, monkeypatch):
    cover = load(SHARED / "wechat_cover.py", monkeypatch)
    args = (article, "年味越来越淡，当我们这代年轻人，开始去商超办年货", None, ["body.jpg"])
    path = Path(cover.prepare(*args))
    assert path.name.startswith("cover-") and path == Path(cover.prepare(*args))
    with Image.open(path) as im:
        assert im.size == (1200, 510)
    assert path != Path(cover.prepare(article, "新标题", None, []))


def test_copied_body_and_bad_aspect_rejected(article, monkeypatch):
    cover = load(SHARED / "wechat_cover.py", monkeypatch)
    body = article.parent / "body.jpg"
    duplicate = article.parent / "cover.jpg"
    duplicate.write_bytes(body.read_bytes())
    with pytest.raises(ValueError, match="重复"):
        cover.prepare(article, "标题", duplicate, ["body.jpg"])
    with pytest.raises(ValueError, match="尺寸"):
        cover.prepare(article, "标题", duplicate, [])
    assert cover.prepare(article, "标题", body, ["body.jpg"], allow_body=True) == str(body)
    with pytest.raises(ValueError, match="不存在"):
        cover.prepare(article, "标题", article.parent / "missing.jpg", [])


@pytest.mark.parametrize("html", [True, False])
def test_preview_detects_same_image_and_can_make_card(article, html):
    path = article
    if html:
        path = article.with_suffix(".html")
        path.write_text('<img src="body.jpg">', encoding="utf-8")
    cmd = [sys.executable, str(PUBLISH), "--html" if html else "--input", str(path), "--title", "年货"]
    result = subprocess.run(cmd + ["--cover", str(path.parent / "body.jpg")], capture_output=True, text=True)
    assert result.returncode and "重复" in result.stderr
    result = subprocess.run(cmd, check=True, capture_output=True, text=True)
    assert "独立标题卡" in result.stdout
    assert len(list(path.parent.glob("cover-*.jpg"))) == 1


def test_newspic_does_not_generate_article_cover(article):
    brief = article.with_name("brief.md")
    brief.write_text("---\ntitle: 年货\ncard_count: 2\n---\n# 短文本\n年货清单", encoding="utf-8")
    images = article.parent / "images"
    images.mkdir()
    for number in ("01", "02"):
        (images / f"{number}.jpg").write_bytes(article.with_name("body.jpg").read_bytes())
    result = subprocess.run([sys.executable, str(PUBLISH), "--account", "web", "--brief", str(brief)],
                            check=True, capture_output=True, text=True)
    assert "newspic" in result.stdout and not list(article.parent.glob("cover-*"))


@pytest.mark.parametrize("custom", [True, False])
def test_web_keeps_all_body_images(article, monkeypatch, custom):
    import web.app as web
    base = article.parent
    monkeypatch.setattr(web, "OUTPUTS_DIR", base)
    monkeypatch.setattr(web, "_account_publish_dir", lambda: base)
    monkeypatch.setattr(web, "_require_automated_publishing", lambda: None)
    monkeypatch.setattr(web, "_check_publish_target", lambda *a: None)
    monkeypatch.setattr(web, "_harness_settings", lambda: {})
    monkeypatch.setattr(web, "_mp_login_status", lambda: {"state": "success"})
    monkeypatch.setattr(web, "_record_successful_publish", lambda *a, **kw: None)
    monkeypatch.setattr(web, "_account_env", lambda: {})
    Image.new("RGB", (1200, 510), "green").save(base / "custom.jpg")
    calls = []

    def run(cmd, **kwargs):
        calls.append(cmd)
        if "-o" in cmd:
            md = Path(cmd[2]).read_text(encoding="utf-8")
            assert "body.jpg" in md and "custom.jpg" not in md
            Path(cmd[-1]).write_text("", encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(web.subprocess, "run", run)
    payload = web.PublishRequest(title="稿件", body="正文", media=["body.jpg"],
                                 wechatCover="custom.jpg" if custom else "")
    response = asyncio.run(web.api_publish("wechat-oa", payload))
    assert response["message"] == "已存草稿" and len(calls) == 2
    assert ("--cover" in calls[1]) is custom
    if custom:
        assert calls[1][calls[1].index("--cover") + 1] == str(base / "custom.jpg")


def test_only_the_configured_read_profile_is_used(tmp_path, monkeypatch):
    images = load(BUILTIN / "article-image-sourcing/scripts/opencli_images.py", monkeypatch)
    monkeypatch.setenv("HOME", str(tmp_path))
    path = tmp_path / ".config/easel/image-search-profile"
    path.parent.mkdir(parents=True)
    with pytest.raises(ValueError):
        images.command("weixin", "年货")
    for profile in ("one", "two"):
        path.write_text(profile + "\n")
        assert images.command("weixin", "年货")[:5] == ["opencli", "--profile", profile, "weixin", "search"]
    with pytest.raises(ValueError):
        images.command("download", "https://example.com/a", "outputs/年货")
