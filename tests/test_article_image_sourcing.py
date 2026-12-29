"""Offline checks for the image-sourcing Skill. Never hit a live site or account."""
import importlib.util
import io
import json
from pathlib import Path

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills/builtin/article-image-sourcing"
SCRIPT = SKILL / "scripts/baidu_images.py"


@pytest.fixture
def images(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("baidu_images", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    # Keep the shared output validator, redirect just its roots.
    with monkeypatch.context() as m:
        m.syspath_prepend(str(SCRIPT.parent))
        spec.loader.exec_module(module)
    for fn in (module.validate_project_dir, module.validate_output_path):
        monkeypatch.setitem(fn.__globals__, "PROJECT_ROOT", tmp_path)
        monkeypatch.setitem(fn.__globals__, "OUTPUTS_DIR", tmp_path / "outputs")
    return module


def picture(size=(1000, 500)):
    raw = io.BytesIO()
    Image.new("RGB", size, "red").save(raw, "PNG")
    return raw.getvalue()


def test_search_keeps_provenance_and_deduplicates(images, tmp_path, monkeypatch):
    original = "https://q0.itc.cn/photo.jpg"
    source = "https://news.sohu.com/a/123"
    row = dict(fromPageTitleEnc="市民选购年货", bdImgnewsDate="2026-02-01",
               replaceUrl=[dict(FromURL=source, ObjURL=original)])
    other = dict(row, replaceUrl=[dict(FromURL=source, ObjURL="https://q1.itc.cn/other")])

    def fetch(url, **kwargs):
        if url == images.SEARCH:
            assert kwargs["params"]["word"] == "超市 年货"
            return json.dumps(dict(data=[{}, row, row, other, None]))
        return picture()

    monkeypatch.setattr(images, "fetch", fetch)
    result, = images.collect("超市 年货", "outputs/新春", 3)
    path = Path(result["file"])
    assert path.parent == tmp_path / "outputs/新春/assets/candidates"
    assert result["source"] == source and result["kind"] == "image"
    assert result["date_hint"] == "2026-02-01"
    with Image.open(path) as image:
        assert image.format == "JPEG" and image.size == (1000, 500)


@pytest.mark.parametrize("bad", ["http://127.0.0.1/a", "https://img1.baidu.com.evil.org/b",
                                 "https://q0.itc.cn@localhost/c", "file:///private/x"])
def test_untrusted_url_falls_back_to_marked_preview(images, monkeypatch, bad):
    calls = []
    monkeypatch.setattr(images, "fetch", lambda url: calls.append(url) or picture())
    _, kind = images.photo(dict(image=bad, preview="http://img1.baidu.com/it/u=1"))
    assert calls == ["https://img1.baidu.com/it/u=1"] and kind == "preview"


def test_rejects_error_page_and_icons(images, monkeypatch):
    data = iter([b"<html>verify</html>", picture((60, 60))])
    monkeypatch.setattr(images, "fetch", lambda url: next(data))
    assert images.photo(dict(image="https://q0.itc.cn/a", preview="https://img0.baidu.com/b")) is None


def test_rejects_out_of_scope_before_request(images, monkeypatch):
    monkeypatch.setattr(images, "fetch", lambda *a, **kw: pytest.fail("unexpected HTTP"))
    with pytest.raises(ValueError):
        images.collect("年货", "outputs/_sessions", 1)


def test_publisher_routes_real_photos():
    publisher = (SKILL.parent / "skill-wechat-publisher/SKILL.md").read_text(encoding="utf-8")
    assert SKILL.name in publisher and (SKILL / "SKILL.md").is_file()


def test_recent_is_opt_in_and_empty_search_explains_failure(images, monkeypatch, capsys):
    rows = [dict(date_hint=stamp, source="https://news.example/a") for stamp in ("1982-01-01", None, "2026-01-01")]
    rows.append(dict(date_hint="2026-02-01", source="https://item.taobao.com/b"))
    monkeypatch.setattr(images, "search", lambda query: rows)
    visited = []
    monkeypatch.setattr(images, "photo", lambda row: visited.append(row["date_hint"]))
    assert images.collect("现代", "outputs/新春", 1, recent=True) == []
    assert visited == ["2026-01-01", "1982-01-01", None, "2026-02-01"]
    assert "4 条" in capsys.readouterr().err
    visited.clear()
    images.collect("老集市", "outputs/新春", 1)
    assert visited[0] == "1982-01-01"


def test_project_error_is_not_search_failure(images, monkeypatch, capsys):
    import sys
    monkeypatch.setattr(sys, "argv", ["baidu_images.py", "年货", "--project", "outputs/test"])
    with pytest.raises(SystemExit) as failure:
        images.main()
    assert failure.value.code == 2
    assert "过于泛化" in capsys.readouterr().err


def test_headers_and_redirects(images, monkeypatch):
    calls = []

    def request(url, **kwargs):
        calls.append(kwargs)
        raise images.requests.ConnectionError()

    monkeypatch.setattr(images.requests, "get", request)
    for url in ("https://mmbiz.qpic.cn/img", images.SEARCH):
        with pytest.raises(images.requests.ConnectionError):
            images.fetch(url)
    assert all(not call["allow_redirects"] for call in calls)
    assert "Referer" not in calls[0]["headers"] and "Referer" in calls[1]["headers"]
