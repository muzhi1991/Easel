import sys
from unittest.mock import Mock

import pytest

import config
import publish


@pytest.fixture
def brief(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "_config_path", lambda: tmp_path / "empty.yaml")
    monkeypatch.setattr(config, "_active_account", None)
    monkeypatch.setattr(publish, "get_access_token", Mock(side_effect=AssertionError("unexpected API")))
    folder = tmp_path / "丁香国风科普贴图"
    (folder / "images").mkdir(parents=True)
    for i in (2, 1):
        (folder / "images" / f"0{i}.png").write_bytes(b"fixture")
    path = folder / "brief.md"
    path.write_text("---\ntitle: 丁香\ncard_count: 2\n---\n# 短文本\n甲\n乙\n")
    return path


def cli(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["publish.py", *map(str, args)])
    return publish.main()


def test_previous_article_command_cannot_create_wrong_type(brief, monkeypatch):
    path = brief.with_name("article.md")
    path.write_text("# 丁香\n\n![卡片](images/01.png)")
    monkeypatch.setattr(publish, "publish_from_markdown", Mock(return_value={}))
    with pytest.raises(SystemExit, match="2"):
        cli(monkeypatch, "--input", path, "--exec")
    publish.publish_from_markdown.assert_not_called()
    cli(monkeypatch, "--input", path, "--type", "news", "--exec")
    publish.publish_from_markdown.assert_called_once()


def test_web_dry_run_and_execute_use_same_cards(brief, monkeypatch, capsys):
    import newspic_session
    send = Mock(return_value={"media_id": "101", "verified": True})
    monkeypatch.setattr(newspic_session, "save_draft", send)
    args = ["--account", "web", "--type", "newspic", "--brief", brief]
    cli(monkeypatch, *args)
    preview = capsys.readouterr().out
    assert "newspic" in preview and "01.png" in preview and "02.png" in preview
    send.assert_not_called()
    cli(monkeypatch, *args, "--exec")
    send.assert_called_once()
    title, description, images, _ = send.call_args.args
    assert title == "丁香" and description == "甲\n乙"
    assert [x.name for x in images] == ["01.png", "02.png"]
    assert '"type": "newspic"' in capsys.readouterr().out


def test_reject_partial_set_and_conflicting_options(brief, monkeypatch):
    (brief.parent / "images/01.png").unlink()
    with pytest.raises(SystemExit, match="张"):
        cli(monkeypatch, "--account", "web", "--brief", brief)
    for args in (["--type", "news", "--brief", brief], ["--type", "newspic", "--input", brief],
                 ["--brief", brief, "--html", brief]):
        with pytest.raises(SystemExit, match="2"):
            cli(monkeypatch, *args)


def test_explicit_api_route_is_preserved(brief, monkeypatch):
    monkeypatch.setattr(publish, "get_access_token", lambda: "fixture")
    send = Mock(return_value={"media_id": "123"})
    monkeypatch.setattr(publish, "publish_newspic", send)
    cli(monkeypatch, "--brief", brief, "--official-api", "--exec")
    send.assert_called_once()


def carousel(count, *, duplicate=False):
    # The separator is an empty styled element, not a slash in the DOM.
    cards = "".join(
        f'<div class="image-selector__bottom-list-item" '
        f'style="height:30px;background-image:url(/card-{0 if duplicate else i}.jpg)"></div>'
        for i in range(count)
    )
    return f"""<div class="image-selector__preview-center-tips-area__num">
        <span>1</span><span class="image-selector__separate"></span><span>{count}</span></div>
        <div class="image-selector__bottom-list">{cards}</div>"""


@pytest.mark.parametrize("case", [
    "ok", "partial", "wrong_count", "wrong_title", "wrong_account", "unknown",
    "autosave", "autosave_unknown", "autosave_bad_strip", "duplicate", "wrong_text",
    "missing_card", "rejected", "invalid_response", "lost_response",
])
def test_editor_offline(case, brief, monkeypatch):
    """All navigation, uploads and save responses are intercepted before leaving Chromium."""
    playwright = pytest.importorskip("playwright.sync_api")
    import newspic_session as web

    requests = []
    monkeypatch.setattr(web, "TIMEOUT_WECHAT_CARD_UPLOAD", 1)

    def route(r):
        url = r.request.url
        if "/card-" in url:
            return r.fulfill(content_type="image/jpeg", body=b"fixture")
        if "filetransfer" in url:
            return r.fulfill(json={"base_resp": {"ret": 0}})
        if "operate_appmsg" in url:
            requests.append(url)
            if case == "lost_response":
                return r.abort()
            if case == "invalid_response":
                return r.fulfill(body="token=never-log")
            if case == "rejected":
                return r.fulfill(json={"base_resp": {"ret": 42}, "appMsgId": "123"})
            return r.fulfill(json={"ret": 0, "appMsgId": "" if case.endswith("unknown") else "123"})
        if "action=edit" in url:
            assert "appmsgid=123" in url
            count = 1 if case == "wrong_count" else 2
            title = "旧稿" if case == "wrong_title" else "丁香"
            text = "甲" if case == "wrong_text" else "甲乙"
            html = f"""<div class="title-editor__input"><div class="ProseMirror">{title}</div></div>
                <div class="share-text__input"><div class="ProseMirror">{text}</div></div>
                <span hidden>1/2</span>{carousel(count, duplicate=case == "duplicate")}"""
            if case in ("wrong_count", "duplicate"):
                html += "<span>1/2</span>"  # unrelated counter must not mask a bad carousel
        elif "createType=8" in url:
            html = """<button>选择或拖拽图片</button>
                <div class="pop-opr__item"><input type=file multiple></div>
                <div class="title-editor__input"><div class="ProseMirror" contenteditable></div></div>
                <div class="share-text__input"><div class="ProseMirror" contenteditable></div></div>
                CARDS
                <button onclick="fetch('/cgi-bin/operate_appmsg?sub=create',{method:'POST'})">保存为草稿</button>
                <script>document.querySelector('input').onchange = e => {
                  for (const f of e.target.files) {
                    fetch('/cgi-bin/filetransfer?action=upload_material',{method:'POST', body:f});
                    PARTIAL
                  }
                }</script>""".replace("PARTIAL", "break;" if case == "partial" else "")
            html = html.replace("CARDS", carousel(1 if case in ("missing_card", "autosave_bad_strip") else 2))
            if case.startswith("autosave"):
                html += """<script>
                    document.querySelector('.share-text__input').addEventListener('input', () =>
                        fetch('/cgi-bin/operate_appmsg?sub=create',{method:'POST'}), {once:true});
                </script>"""
        elif "token=1" in url:
            html = """<script>window.wx={commonData:{data:{nick_name:'测试号'}}}</script>
                <a class="new-creation__menu-item" target="_blank" href="/cgi-bin/appmsg?createType=8">贴图</a>"""
        else:
            html = "<script>location.replace('/cgi-bin/home?token=1')</script>"
        r.fulfill(content_type="text/html; charset=utf-8", body=html)

    with playwright.sync_playwright() as p:
        from pathlib import Path
        if not Path(p.chromium.executable_path).exists():
            pytest.skip("Chromium not installed")
        browser = p.chromium.launch()
        try:
            ctx = browser.new_context(service_workers="block")
            ctx.set_default_timeout(2000)
            ctx.route("**/*", route)
            args = (ctx, "丁香", "甲\n乙", sorted((brief.parent / "images").glob("*.png")),
                    "其他号" if case == "wrong_account" else "测试号")
            before_save = case in ("partial", "wrong_account", "missing_card")
            if case in ("ok", "autosave"):
                result = web._create(*args)
                assert result["verified"] and result["media_id"] == "123"
            elif before_save:
                with pytest.raises(ValueError):
                    web._create(*args)
            else:
                with pytest.raises(SystemExit, match="勿重发") as error:
                    web._create(*args)
                message = str(error.value)
                assert "token=" not in message
                if case in ("wrong_count", "wrong_title", "duplicate", "wrong_text", "autosave_bad_strip"):
                    assert "已建稿" in message and "123" in message
                elif case == "rejected":
                    assert "拒绝" in message and "42" in message
                else:
                    assert "未知" in message
            assert len(requests) == (0 if before_save else 1)
        finally:
            browser.close()


def test_managed_session_does_not_require_api_or_accept_other_account(brief, monkeypatch):
    from easel import account_scope
    import newspic_session
    monkeypatch.setattr(account_scope, "managed", lambda: True)
    monkeypatch.setattr(account_scope, "persona", lambda: "测试")
    send = Mock(return_value={"media_id": "101", "verified": True})
    monkeypatch.setattr(newspic_session, "save_draft", send)
    cli(monkeypatch, "--brief", brief, "--exec")
    send.assert_called_once()
    brief.write_text(brief.read_text().replace("title:", "account: other\ntitle:"))
    with pytest.raises(config.ConfigError):
        cli(monkeypatch, "--brief", brief, "--exec")
    send.assert_called_once()
