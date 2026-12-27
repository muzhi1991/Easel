"""Run after npm run build with .venv/bin/python tests/frontend/side_sessions_browser.py.

Use a disposable SQLite database and Chromium's IndexedDB. Intercept HTTP only
so the shell, cancellation, cache and replay run together with controlled races.
"""
import sys
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from easel.conversations import Conversations


def check(browser, url, db, width):
    touch = width < 1024
    context = browser.new_context(viewport=dict(width=width, height=844), has_touch=touch,
                                  is_mobile=touch, service_workers='block')
    context.add_init_script("localStorage.setItem('easel_onboarding_seen','1')")
    page = context.new_page()
    page.set_default_timeout(5000)
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))
    main = 'shared_topic'
    db.create(dict(id=main, title='Topic', created=1, messages=[
        dict(role='user', content='Question'), dict(role='assistant', content='Saved reply')]), importing=True)
    side = db.derive(main, 1, revision=1)['id']
    db.begin(side, 1, 'side', dict(role='user', content='Explore'), '')
    db.finish(side, 'side', dict(role='assistant', content='Side answer'))
    blank = 'shared_blank'
    db.create(dict(id=blank, title='Waiting', created=2))
    removed = db.derive(blank, 1, revision=1)['id']
    db.enqueue_injection(blank, 1, removed, 'retained')
    db.delete(removed, 1)
    details, held, posts, replays, slow = [], [], [], [], []
    fail = False

    def stream(route, text):
        route.fulfill(content_type='text/event-stream', body=(
            f'id: 1\nevent: token\ndata: "{text}"\n\nid: 2\nevent: done\ndata: {{}}\n\n'))

    def api(route):
        nonlocal fail
        request = route.request
        parsed = urlparse(request.url)
        path = parsed.path
        if path == '/api/conversations':
            route.fulfill(json=db.list())
        elif path.endswith('/derive'):
            held.append(route)
        elif path.startswith('/api/conversations/'):
            identifier = path.split('/')[-1]
            params = {k: int(v[0]) for k, v in parse_qs(parsed.query).items()}
            if identifier == main:
                details.append(params)
                if fail:
                    fail = False
                    route.fulfill(status=503, json=dict(detail='retry details'))
                    return
            route.fulfill(json=db.page(identifier, **params))
        elif path == '/api/chat/stop':
            route.fulfill(json=dict(stopped=False))
        elif path == '/api/chat/stream':
            body = request.post_data_json
            posts.append(body)
            if len(posts) == 1:
                slow.append(route)
                return  # Hold HTTP response headers until the browser aborts.
            turn = body['turnId']
            db.begin(main, body['revision'], turn, dict(role='user', content=body['message']), '',
                     consume_injection_ids=body['consumeInjectionIds'])
            done = db.finish(main, turn, dict(role='assistant', content='Result one'))
            db.begin(main, done['revision'], 'second', dict(role='user', content='Another window'), '')
            stream(route, 'Result one')
        elif path == '/api/chat/jobs/second/stream':
            replays.append(path)
            db.finish(main, 'second', dict(role='assistant', content='Result two'))
            stream(route, 'Result two')
        elif path == '/api/upload':
            route.fulfill(json=dict(ok=True, files=[dict(name='draft.txt', path='test/draft.txt', id='draft')]))
        elif path == '/api/status':
            route.fulfill(json=dict(gateway=True, transport='api', personas=[]))
        elif path == '/api/settings/bootstrap':
            route.fulfill(json=dict(modelConfigured=True))
        elif path == '/api/upload/limits':
            route.fulfill(json=dict(max_mb=50))
        else:
            route.fulfill(status=404, json={})

    page.route('https://**', lambda route: route.abort())
    page.route('**/static/easel-icon-transparent.png',
               lambda route: route.fulfill(path=ROOT / 'web/static/easel-icon-transparent.png'))
    page.route('**/api/**', api)

    def open_chat():
        if touch:
            page.get_by_role('button', name='打开导航').click()
        page.locator('.session-item-title', has_text='Waiting').wait_for()
        page.locator('.session-item-title', has_text='Topic').first.click()
        page.get_by_text('Saved reply', exact=True).first.wait_for()

    page.goto(url, wait_until='domcontentloaded')
    open_chat()
    if not touch:
        # Evict the body while React still has it. Another device updates only the queue.
        page.evaluate("""async id => new Promise((resolve, reject) => {
          const r = indexedDB.open('easel-history-v1:/');
          r.onsuccess = () => {
            const tx = r.result.transaction(['history','usage'], 'readwrite');
            const body = tx.objectStore('history').get(id);
            body.onsuccess = () => { if (body.result?.messages.length !== 2) reject('body missing'); };
            for(const key of ['history','usage']) tx.objectStore(key).delete(id);
            tx.oncomplete = () => { r.result.close(); resolve(); };
          };
        })""", main)
        db.enqueue_injection(main, 1, side, 'Other device')
        fail = True
        page.evaluate("window.dispatchEvent(new Event('focus'))")
        page.get_by_text('重试加载消息', exact=True).click()
        page.locator('.chat-injection-chip').wait_for()
        assert len(details) == 3 and all('after' not in q and 'before' not in q for q in details)
        page.reload(wait_until='domcontentloaded')
        open_chat()
        page.locator('.chat-injection-chip').wait_for()
        assert len(details) == 3
        composer = page.locator('.chat-input')
        composer.fill('Try again')
        with page.expect_request('**/api/chat/stream'):
            page.get_by_title('发送', exact=True).click()
        page.get_by_title('停止生成', exact=True).click()
        expect(page.get_by_title('发送', exact=True)).to_be_enabled()
        slow.pop().abort()
        expect(composer).to_have_value('Try again')
        page.get_by_title('发送', exact=True).click()
        page.get_by_text('Result two', exact=True).wait_for()
        expect(page.get_by_title('停止生成', exact=True)).to_have_count(0)
        assert len(replays) == 1 and len(posts) == 2
        assert posts[0]['consumeInjectionIds'] == posts[1]['consumeInjectionIds']
        assert not db.page(main)['pendingInjections']

    opener = page.locator('.chat-side-icon')
    opener.click()
    if touch:
        expect(page.locator('.page-host > .chat-page')).to_have_attribute('inert', '')
        expect(page.locator('.ssp-x')).to_be_focused()
        box = page.locator('.ssp').bounding_box()
        assert box['width'] == width and box['height'] == 844, box
    else:
        context.set_offline(True)
        expect(page.locator('.ssp-new')).to_be_disabled()
        context.set_offline(False)
        with page.expect_request('**/derive'):
            page.locator('.ssp-new').click()
            page.get_by_text('5 轮', exact=True).click()
    page.locator('.ssp-item-main').first.click()
    page.locator('.ssp .chat-input').fill('keep my draft')
    page.locator('.ssp input[type=file]').set_input_files(dict(name='draft.txt', mimeType='text/plain', buffer=b'file'))
    page.locator('.ssp .attach-chip').wait_for()
    page.locator('.ssp-bring-btn').click()
    expect(page.locator('.ssp-bring-text')).to_have_value('Side answer')
    page.locator('.ssp-bring-text').fill('edited summary')
    if not touch:
        route, = held
        data = route.request.post_data_json
        late = db.derive(main, data['turns'], revision=data['revision'])
        route.fulfill(json=db.page(late['id']))
        expect(opener).to_contain_text('2')
        expect(page.locator('.ssp-bring-text')).to_have_value('edited summary')
    page.locator('.ssp-back').click()
    page.locator('.ssp-item-main', has_text='2 条消息').click()
    expect(page.locator('.ssp-bring-text')).to_have_value('edited summary')
    page.keyboard.press('Escape')
    expect(page.locator('.ssp')).to_have_count(0)
    if touch:
        expect(opener).to_be_focused()
    opener.click()
    page.locator('.ssp-item-main', has_text='2 条消息').click()
    expect(page.locator('.ssp .chat-input')).to_have_value('keep my draft')
    expect(page.locator('.ssp .attach-chip')).to_contain_text('draft.txt')
    expect(page.locator('.ssp-bring-text')).to_have_value('edited summary')
    context.set_offline(True)
    expect(page.locator('.ssp-bring-ok')).to_be_disabled()
    context.set_offline(False)
    expect(page.locator('.ssp-bring-ok')).to_be_enabled()
    if not touch:
        page.locator('.settings-gear').click()
        expect(page.locator('.settings-overlay')).to_be_visible()
        expect(page.locator('.ssp')).to_have_count(0)
    assert not errors, errors
    context.close()
    print(f'Chromium side sessions {width}px PASS')


if __name__ == '__main__':
    handler = partial(SimpleHTTPRequestHandler, directory=str(ROOT / 'web/frontend/dist'))
    with ThreadingHTTPServer(('127.0.0.1', 0), handler) as server, sync_playwright() as pw:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        browser = pw.chromium.launch()
        for width in (1440, 850, 390):
            with TemporaryDirectory() as directory:
                check(browser, f'http://127.0.0.1:{server.server_port}/',
                      Conversations(Path(directory) / 'history.sqlite'), width)
        browser.close()
        server.shutdown()
