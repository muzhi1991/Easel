"""Create one WeChat picture draft through the persona's web editor. Never retry a save."""
import re
import time
from urllib.parse import parse_qs, urlparse

from easel.timeouts import TIMEOUT_WECHAT_CARD_UPLOAD, TIMEOUT_WECHAT_DRAFT

TITLE = ".title-editor__input .ProseMirror"
DESCRIPTION = ".share-text__input .ProseMirror"


def _matches(url, path, **params):
    parsed = urlparse(url)
    query = parse_qs(parsed.query)
    return (parsed.scheme == "https" and parsed.hostname == "mp.weixin.qq.com"
            and parsed.path == path and all(query.get(k) == [v] for k, v in params.items()))


def _editor_link(url, **params):
    return any(_matches(url, path, **params)
               for path in ("/cgi-bin/appmsg", "/cgi-bin/appmsg_edit_v2"))


def _successful(body):
    code = body.get("base_resp", {}).get("ret", body.get("ret"))
    return str(code) == "0"


def _upload(editor, images):
    uploaded = set()

    def track(response):
        if response.request.method != "POST" or not _matches(
                response.url, "/cgi-bin/filetransfer", action="upload_material"):
            return
        try:
            body = response.json()
            if response.ok and _successful(body):
                uploaded.add(response.request)
        except Exception:
            # A non-JSON or incomplete response cannot confirm an upload.
            return

    editor.get_by_text("选择或拖拽图片").first.click()
    editor.on("response", track)
    try:
        editor.locator(".pop-opr__item input[type=file]").first.set_input_files(images)
        deadline = time.monotonic() + TIMEOUT_WECHAT_CARD_UPLOAD
        while len(uploaded) < len(images) and time.monotonic() < deadline:
            editor.wait_for_timeout(250)
        if len(uploaded) != len(images):
            raise ValueError(f"微信确认上传 {len(uploaded)}/{len(images)} 张，未提交草稿")
    finally:
        editor.remove_listener("response", track)


def _dismiss_tutorial(page):
    buttons = page.locator('[class*="education"] button:visible')
    if buttons.count():
        buttons.first.click()


def _verify(page, title, description, count, *, reopened=False):
    # Exclude title/description character counters and hidden tutorial controls.
    current = "1" if reopened else "|".join(map(str, range(1, count + 1)))
    indicator = page.get_by_text(re.compile(rf"^(?:{current})\s*/\s*{count}$"))
    indicator.and_(page.locator(":visible:not(.title-editor__input *, .share-text__input *)")).first.wait_for()
    if page.locator(TITLE).inner_text().strip() != title:
        raise ValueError("标题读回不一致")
    actual = page.locator(DESCRIPTION).inner_text()
    if re.sub(r"\s+", "", actual) != re.sub(r"\s+", "", description):
        raise ValueError("描述读回不一致")


def _create(ctx, title, description, images, expected_nickname):
    import weixin_mp_stats as mp

    home = ctx.new_page()
    home.goto(mp.MP_HOME, wait_until="domcontentloaded")
    home.wait_for_url(lambda url: bool(mp._extract_token(url)))
    token = mp._extract_token(home.url)
    menu = home.locator(".new-creation__menu-item", has_text="贴图").first
    menu.wait_for()
    nickname = home.evaluate("""() => {
        const account = window.wx?.commonData;
        return account?.data?.nick_name || account?.nick_name || account?.nick || '';
    }""")
    nickname = nickname or mp._account_identity(home)["name"]
    if not nickname or (expected_nickname and nickname != expected_nickname):
        raise ValueError("无法确认公众号或昵称不符，请核对当前画像登录的公众号")
    with ctx.expect_page() as opened:
        menu.click()
    editor = opened.value
    editor.wait_for_url(lambda url: _editor_link(url, createType="8"))
    editor.get_by_text("选择或拖拽图片").first.wait_for()
    _dismiss_tutorial(editor)
    _upload(editor, images)
    for selector, value in ((TITLE, title), (DESCRIPTION, description)):
        editor.locator(selector).click()
        editor.keyboard.press("ControlOrMeta+A")
        editor.keyboard.press("Backspace")
        if value:
            editor.keyboard.insert_text(value)
    _verify(editor, title, description, len(images))

    draft_id = ""
    try:
        with editor.expect_response(lambda r: r.request.method == "POST" and
                                    _matches(r.url, "/cgi-bin/operate_appmsg", sub="create")) as saved:
            editor.get_by_text("保存为草稿", exact=True).first.click()
        response = saved.value
        data = response.json()
        if not response.ok or not _successful(data):
            raise ValueError("保存失败")
        receipt = str(data.get("appMsgId") or data.get("appmsgid") or data.get("app_id") or "")
        if not re.fullmatch("[1-9][0-9]{0,19}", receipt):
            raise ValueError("缺少有效回执")
        draft_id = receipt
        check = ctx.new_page()
        check.goto("https://mp.weixin.qq.com/cgi-bin/appmsg?action=edit&type=77&isMul=1&isNew=1"
                   f"&share=1&appmsgid={draft_id}&token={token}&lang=zh_CN", wait_until="domcontentloaded")
        if not _editor_link(check.url, appmsgid=draft_id, action="edit"):
            raise ValueError("重开草稿失败")
        check.locator(TITLE).wait_for()
        _dismiss_tutorial(check)
        _verify(check, title, description, len(images), reopened=True)
    except Exception:
        raise SystemExit(f"贴图保存结果未核实（草稿 ID {draft_id or '未知'}），请先核对后台，勿重发") from None
    return {"status": "success", "verified": True, "media_id": draft_id, "nickname": nickname}


def save_draft(title, description, images, expected_nickname=None):
    from playwright.sync_api import sync_playwright
    import weixin_mp_stats as mp

    try:
        with sync_playwright() as p:
            ctx = mp._launch(p, headed=False, base=None, proxy=None)
            try:
                ctx.set_default_timeout(TIMEOUT_WECHAT_DRAFT * 1000)
                return _create(ctx, title, description, images, expected_nickname)
            finally:
                ctx.close()
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    except Exception:
        # Browser exceptions can contain authenticated URLs.
        raise SystemExit("微信贴图流程中止，请核对登录、编辑器和草稿箱，勿自动重试") from None
