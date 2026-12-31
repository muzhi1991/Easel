"""Create one WeChat picture draft through the persona's web editor. Never retry a save."""
import re
import time
from urllib.parse import parse_qs, urlparse

from easel.timeouts import TIMEOUT_WECHAT_CARD_UPLOAD, TIMEOUT_WECHAT_DRAFT

TITLE = ".title-editor__input .ProseMirror"
DESCRIPTION = ".share-text__input .ProseMirror"
UNKNOWN = "微信贴图建稿结果未知，请先核对后台，勿重发"


def _matches(url, path, **params):
    parsed = urlparse(url)
    query = parse_qs(parsed.query)
    return (parsed.scheme == "https" and parsed.hostname == "mp.weixin.qq.com"
            and parsed.path == path and all(query.get(k) == [v] for k, v in params.items()))


def _editor_link(url, **params):
    return any(_matches(url, path, **params)
               for path in ("/cgi-bin/appmsg", "/cgi-bin/appmsg_edit_v2"))


def _return_code(body):
    return str(body.get("base_resp", {}).get("ret", body.get("ret")))


def _upload(editor, images):
    uploaded = set()

    def track(response):
        if response.request.method != "POST" or not _matches(
                response.url, "/cgi-bin/filetransfer", action="upload_material"):
            return
        try:
            body = response.json()
            if response.ok and _return_code(body) == "0":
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
    from playwright.sync_api import TimeoutError as BrowserTimeout

    # The separator between the two numbers is drawn with CSS. Only the active
    # thumbnail strip provides one source per card; the preview renders one img.
    try:
        page.wait_for_function("""expected => {
            const visible = el => el.getClientRects().length && getComputedStyle(el).visibility === 'visible';
            const lists = [...document.querySelectorAll('.image-selector__bottom-list')].filter(visible);
            if (lists.length !== 1) return false;
            const cards = [...lists[0].querySelectorAll('.image-selector__bottom-list-item')].filter(visible);
            if (cards.length !== expected) return false;
            const sources = cards.map(el => getComputedStyle(el).backgroundImage);
            return sources.every(src => src.startsWith('url(')) && new Set(sources).size === expected;
        }""", arg=count)
    except BrowserTimeout:
        stage = "重开草稿" if reopened else "编辑器"
        raise ValueError(f"{stage}未确认 {count} 张不同的轮播缩略图，请核对后台，勿重发") from None
    if page.locator(TITLE).inner_text().strip() != title:
        raise ValueError("标题读回不一致")
    actual = page.locator(DESCRIPTION).inner_text()
    if re.sub(r"\s+", "", actual) != re.sub(r"\s+", "", description):
        raise ValueError("描述读回不一致")


def _creates_draft(request):
    return request.method == "POST" and _matches(
        request.url, "/cgi-bin/operate_appmsg", sub="create")


def _draft_id(response):
    """Like the API publisher, require a single successful, unambiguous receipt."""
    try:
        if not response.ok:
            raise SystemExit(UNKNOWN)
        data = response.json()
        code = _return_code(data)
        if code != "0":
            if re.fullmatch(r"-?[1-9][0-9]{0,9}", code):
                raise SystemExit(f"微信拒绝建稿（返回码 {code}），请核对原因，勿重发")
            raise SystemExit(UNKNOWN)
        receipt = str(data.get("appMsgId") or data.get("appmsgid") or data.get("app_id") or "").strip()
        if re.fullmatch("[1-9][0-9]{0,19}", receipt):
            return receipt
    except Exception:
        # Do not leak authenticated URLs, response bodies or browser errors.
        raise SystemExit(UNKNOWN) from None
    raise SystemExit(UNKNOWN)


def _fill_and_save(editor, title, description, images):
    # WeChat can create a draft as soon as images/text change. Observe before
    # uploading, including requests whose responses are still outstanding.
    started = []
    responses = []

    def track(request):
        if _creates_draft(request):
            started.append(request)

    def capture(response):
        if response.request in started:
            responses.append(response)

    editor.on("request", track)
    editor.on("response", capture)
    try:
        _upload(editor, images)
        for selector, value in ((TITLE, title), (DESCRIPTION, description)):
            editor.locator(selector).click()
            editor.keyboard.press("ControlOrMeta+A")
            editor.keyboard.press("Backspace")
            if value:
                editor.keyboard.insert_text(value)
        _verify(editor, title, description, len(images))
        if not responses:
            with editor.expect_response(lambda r: r.request in started):
                if not started:
                    editor.get_by_text("保存为草稿", exact=True).first.click()
    except Exception:
        if len(started) == len(responses) == 1:
            draft_id = _draft_id(responses[0])
            raise SystemExit(f"微信已建稿（草稿 ID {draft_id}），编辑器核对未完成，请检查内容，勿重发") from None
        if started:
            raise SystemExit(UNKNOWN) from None
        raise
    finally:
        editor.remove_listener("request", track)
        editor.remove_listener("response", capture)
    if len(started) != 1 or len(responses) != 1:
        raise SystemExit(UNKNOWN)
    return _draft_id(responses[0])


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
    draft_id = _fill_and_save(editor, title, description, images)
    try:
        check = ctx.new_page()
        check.goto("https://mp.weixin.qq.com/cgi-bin/appmsg?action=edit&type=77&isMul=1&isNew=1"
                   f"&share=1&appmsgid={draft_id}&token={token}&lang=zh_CN", wait_until="domcontentloaded")
        if not _editor_link(check.url, appmsgid=draft_id, action="edit"):
            raise ValueError("重开草稿失败")
        check.locator(TITLE).wait_for()
        _dismiss_tutorial(check)
        _verify(check, title, description, len(images), reopened=True)
    except Exception:
        raise SystemExit(f"微信已建稿（草稿 ID {draft_id}），重开后内容未核实，请检查后台，勿重发") from None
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
