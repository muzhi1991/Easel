"""Run after npm run build with .venv/bin/python tests/frontend/side_sessions_browser.py.

Use a disposable SQLite database and Chromium's IndexedDB. Intercept HTTP only
so the shell, cancellation, cache and replay run together with controlled races.
"""
import json
import os
import sys
from unittest.mock import patch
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
    db.enqueue_injection(blank, 2, removed, 'retained', side_revision=1)
    db.delete(removed, 1)
    details, held, posts, replays, slow = [], [], [], [], []
    fail = False
    injections = []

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
        elif path.endswith('/injections'):
            body = request.post_data_json
            saved = db.enqueue_injection(main, body['revision'], body['sideId'], body['text'],
                                         side_revision=body['sideRevision'])
            injections.append((route, saved))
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
            assert request.post_data_json['turnId'] == posts[-1]['turnId']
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
        db.enqueue_injection(main, 2, side, 'Other device', side_revision=3)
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
        route.fulfill(json=dict(side=db.page(late['id']), parent=db.summary(db.get(main))))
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
    if touch:
        expect(page.locator('[inert] .history-notice')).to_contain_text('当前离线')
    context.set_offline(False)
    expect(page.locator('.ssp-bring-ok')).to_be_enabled()
    if not touch:
        # The clicked version is bound to the draft, including across a remount.
        with page.expect_request('**/injections'):
            page.locator('.ssp-bring-ok').click()
        page.locator('.ssp-back').click()
        page.locator('.ssp-item-main', has_text='2 条消息').click()
        expect(page.locator('.ssp-bring-ok')).to_be_disabled()
        page.locator('.ssp-bring-text').fill('new V2 draft')
        pending, saved = injections.pop()
        assert saved['pendingInjections'][0]['text'] == 'edited summary'
        pending.fulfill(json=saved)
        expect(page.locator('.ssp-bring-ok')).to_be_enabled()
        expect(page.locator('.ssp-bring-text')).to_have_value('new V2 draft')
        db.begin(side, 3, 'updated', dict(role='user', content='next question'), '')
        db.finish(side, 'updated', dict(role='assistant', content='newest answer'))
        page.evaluate("window.dispatchEvent(new Event('focus'))")
        page.get_by_text('用最新回复替换草稿').wait_for()
        expect(page.locator('.ssp-bring-ok')).to_be_disabled()
        page.get_by_text('用最新回复替换草稿').click()
        expect(page.locator('.ssp-bring-text')).to_have_value('newest answer')
        page.locator('.settings-gear').click()
        expect(page.locator('.settings-overlay')).to_be_visible()
        expect(page.locator('.ssp')).to_have_count(0)
    assert not errors, errors
    context.close()
    print(f'Chromium side sessions {width}px PASS')


def check_account_and_history(browser, url, root):
    """Run the built client against real FastAPI routes and observe the model HTTP boundary."""
    import httpx
    from fastapi.testclient import TestClient
    from easel import account_scope, persona
    from web import app as web

    profiles = root / 'profiles'
    for name in ('Alice', 'Bob'):
        (profiles / name).mkdir(parents=True)
    env = dict(EASEL_AGENT_RUNTIME='api', EASEL_CHAT_TRANSPORT='api',
               EASEL_DIRECT_API_BASE_URL='http://localhost:50288/v1',
               EASEL_DIRECT_API_MODEL='example', EASEL_DIRECT_API_KEY='example')
    calls, delayed, requests = [], [], []
    held_lists, held_uploads, held_patches, uploads, model_inputs = [], [], [], [], []
    delay_lists = delay_uploads = delay_patch = False
    real_client = httpx.AsyncClient

    def model(request):
        calls.append(account_scope.persona())
        model_inputs.append(json.loads(request.content)["messages"])
        reply = dict(choices=[dict(delta=dict(content='model result'), finish_reason='stop')])
        return httpx.Response(200, text='data: ' + json.dumps(reply) + '\n\ndata: [DONE]\n\n')

    def http_client(**kwargs):
        return real_client(transport=httpx.MockTransport(model), **kwargs)

    context = browser.new_context(viewport=dict(width=1440, height=900), service_workers='block')
    context.add_init_script("""localStorage.setItem('easel_onboarding_seen','1');
      localStorage.setItem('easel_sessions', JSON.stringify([{id:'old', title:'Old side', created:1,
        parentSessionId:'local', pendingTurnId:'abandoned-job', pendingInjections:[{text:'pending'}],
        messages:[{role:'user', content:'view only', agentContent:'hidden'}]}]))""")
    page = context.new_page()
    page.set_default_timeout(6000)
    origin = 'http://127.0.0.1:7860'
    client = TestClient(web.app, base_url=origin, headers={'Origin': origin})

    def api(route):
        request = route.request
        parsed = urlparse(request.url)
        path = parsed.path
        if path == '/api/status':
            route.fulfill(json=dict(gateway=True, transport='api', personas=[]))
        elif path == '/api/settings/bootstrap':
            route.fulfill(json=dict(modelConfigured=True))
        elif path == '/api/upload/limits':
            route.fulfill(json=dict(max_mb=50))
        elif path == '/api/upload':
            uploads.append(request.url)
            uploaded = client.post(path, content=request.post_data_buffer,
                                   headers={'Content-Type': request.headers['content-type']})
            assert uploaded.status_code == 200, uploaded.text
            if delay_uploads:
                held_uploads.append((route, uploaded.json()))
            else:
                route.fulfill(json=uploaded.json())
        elif path.startswith('/api/conversations') or path in ('/api/chat/stream', '/api/personas'):
            requests.append(request.url)
            r = client.request(request.method, path + '?' + parsed.query, content=request.post_data,
                               headers={'Content-Type': 'application/json'})
            if request.method == 'PATCH' and r.status_code == 409:
                route.fulfill(status=409, json=r.json())
                return
            assert r.status_code == 200, r.text
            if path == '/api/conversations' and request.method == 'GET' and delay_lists:
                held_lists.append((route, r.json()))
            elif delay_patch and request.method == 'PATCH' and request.frame.page == page:
                held_patches.append((route, r.json()))
            elif path.endswith('/derive') and request.frame.page == page:
                delayed.append((route, r.json()))
            else:
                route.fulfill(content_type=r.headers['content-type'], body=r.content)
        else:
            route.fulfill(status=404, json={})

    def choose(name):
        page.locator('.persona-control button').click()
        page.get_by_role('option', name=name, exact=True).click()
        expect(page.locator('.persona-control .proto-label')).to_have_text(name)

    with patch.dict(os.environ, env), patch.object(persona, 'PROFILES_DIR', profiles), \
            patch.multiple(web, SESSIONS_DIR=root / 'sessions', OUTPUTS_DIR=root / 'outputs',
                           ENV_FILE=root / '.env', PROFILES_DIR=profiles), patch.object(httpx, 'AsyncClient', http_client):
        db = web._conversations()
        long = 'shared_long'
        db.create(dict(id=long, title='Paged', created=2, messages=[
            dict(role=role, content=f'message {i}') for i, role in enumerate(['user', 'assistant'] * 50)]),
            importing=True)
        child = db.derive(long, 1, revision=1)
        page.route('https://**', lambda route: route.abort())
        page.route('**/static/easel-icon-transparent.png',
                   lambda route: route.fulfill(path=ROOT / 'web/static/easel-icon-transparent.png'))
        page.route('**/api/**', api)
        page.goto(url, wait_until='domcontentloaded')
        page.locator('.session-item-title', has_text='Old side').click()
        page.get_by_text('view only', exact=True).wait_for()
        page.get_by_text('旧版本地旁路记录', exact=False).wait_for()
        expect(page.locator('.chat-input,.chat-injection-send,.chat-injection-x')).to_have_count(0)
        expect(page.locator('.session-item.active .session-act')).to_have_count(0)
        assert not calls
        page.locator('.session-item-title', has_text='Paged').click()
        page.get_by_role('button', name='加载更早消息').click()
        page.get_by_text('message 0', exact=True).wait_for()
        db.begin(long, 2, 'extra', dict(role='user', content='additional question'), '')
        db.finish(long, 'extra', dict(role='assistant', content='additional answer'))
        db.enqueue_injection(long, 4, child['id'], 'new conclusion', side_revision=1)
        page.evaluate("window.dispatchEvent(new Event('focus'))")
        page.get_by_text('additional answer', exact=True).wait_for()
        expect(page.locator('[data-message-index]')).to_have_count(102)
        expect(page.locator('.chat-injection-chip')).to_have_count(1)
        assert any('after=99' in q and 'epoch=0' in q for q in requests)
        page.locator('.new-chat-btn').click()
        page.locator('.chat-input').fill('unsent text')
        page.locator('.new-chat-btn').click()
        expect(page.locator('.session-item-title', has_text='New Chat')).to_have_count(2)
        page.locator('.session-item:not(.active) .session-item-title', has_text='New Chat').click()
        expect(page.locator('.chat-input')).to_have_value('unsent text')
        page.locator('.chat-input').fill('')
        page.locator('input[type=file]').set_input_files(dict(name='note.txt', mimeType='text/plain', buffer=b'file'))
        page.locator('.attach-chip').wait_for()
        page.locator('.new-chat-btn').click()
        inactive = page.locator('.session-item:not(.active)', has_text='New Chat')
        expect(inactive).to_have_count(1)
        probe = '''() => new Promise(resolve => {
          const ports = new MessageChannel();
          ports.port1.onmessage = e => resolve(e.data.safe);
          navigator.serviceWorker.dispatchEvent(new MessageEvent('message', {
            data:{type:'CAN_UPDATE'}, ports:[ports.port2]}));
          setTimeout(() => resolve('no response'), 1500);
        })'''
        assert page.evaluate(probe) is False
        page.once('dialog', lambda dialog: dialog.accept())
        inactive.hover()
        inactive.get_by_title('删除', exact=True).click()
        expect(inactive).to_have_count(0)
        assert page.evaluate(probe) is True
        choose('Alice')
        page.locator('.chat-side-icon').click()
        with page.expect_request('**/derive'):
            page.locator('.ssp-new').click()
            page.get_by_text('5 轮', exact=True).click()
        route, result = delayed.pop()
        assert result['parent']['persona'] == result['side']['persona'] == 'Alice'
        choose('Bob')
        with page.expect_response('**/derive'):
            route.fulfill(json=result)
        page.evaluate("window.dispatchEvent(new Event('focus'))")
        page.locator('.chat-input').fill('check account')
        page.get_by_title('发送', exact=True).click()
        page.get_by_text('model result', exact=True).wait_for()
        selected = page.locator('.persona-control .proto-label').inner_text()
        assert calls == [selected] == ['Bob']
        parent = db.get(result['parent']['id'])
        assert parent['persona'] == 'Alice' and not parent['messages']
        assert any(s.get('persona') == 'Bob' and s['messageCount'] == 2 for s in db.list())
        page.locator('.chat-input').fill('private unsent Bob draft')
        active = page.locator('.session-item.active')
        active.hover()
        active.get_by_title('复制或移动到画像').click()
        page.get_by_label('目标画像').select_option('Alice')
        page.get_by_role('button', name='移动', exact=True).click()
        expect(page.locator('.persona-control .proto-label')).to_have_text('Alice')
        expect(page.locator('.chat-input')).to_have_value('')
        assert page.evaluate(probe) is True

        # A second window commits a derivation while A still sees a mutable blank.
        blank = 'shared_stale'
        db.create(dict(id=blank, title='Stale Alice', created=3, persona='Alice'))
        db.create(dict(id='shared_rebind', title='Rebind Alice', created=3, persona='Alice'))
        db.create(dict(id='shared_aba', title='ABA Alice', created=3, persona='Alice'))
        db.create(dict(id='shared_patching', title='Patching Alice', created=3, persona='Alice'))
        db.create(dict(id='shared_ready', title='List ready', created=4, persona='Alice',
                       messages=[dict(role='assistant', content='loaded')]), importing=True)
        page.evaluate("window.dispatchEvent(new Event('focus'))")
        page.locator('.session-item-title', has_text='List ready').wait_for()
        page.evaluate("location.hash = '#/chat/shared_stale'")
        expect(active).to_contain_text('Stale Alice')
        other = context.new_page()
        other.route('**/other', lambda route: route.fulfill(content_type='text/html', body='other window'))
        other.route('**/api/**', api)
        other.goto(url + 'other')
        delay_lists = True
        change = other.evaluate("""async () => (await fetch('/api/conversations/shared_stale/derive',
            {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({revision:1,turns:5})})).json()""")
        assert change['parent']['revision'] == 2
        page.locator('.persona-control button').click()
        with page.expect_response('**/api/conversations/shared_stale') as conflict:
            page.get_by_role('option', name='Bob', exact=True).click()
        assert conflict.value.status == 409
        expect(page.locator('.persona-control .proto-label')).to_have_text('Alice')
        delay_lists = False
        for pending, rows in held_lists:
            pending.fulfill(json=rows)
        held_lists.clear()
        with page.expect_response('**/api/conversations'):
            page.evaluate("window.dispatchEvent(new Event('focus'))")
        expect(active.locator('.session-side-count')).to_have_text('1')
        page.get_by_text('画像切换失败', exact=False).wait_for()
        selected = page.locator('.persona-control .proto-label').inner_text()
        page.locator('.chat-input').fill('check account after conflict')
        page.get_by_title('发送', exact=True).click()
        page.get_by_text('model result', exact=True).wait_for()
        assert calls[-1] == selected == db.get(blank)['persona'] == 'Alice'
        assert len(calls) == 2 and len(db.get(blank)['messages']) == 2
        page.get_by_label('关闭画像提示').click()
        # The same ID changes owner while an Alice attachment is in transit.
        page.evaluate("location.hash = '#/chat/shared_rebind'")
        expect(active).to_contain_text('Rebind Alice')
        composer = page.locator('.chat-input')
        picker = page.locator('input[type=file]')
        composer.fill('Alice private unsent')
        picker.set_input_files(dict(name='early.txt', mimeType='text/plain', buffer=b'early'))
        expect(page.locator('.attach-chip')).to_contain_text('early.txt')
        delay_uploads = True
        with page.expect_request('**/api/upload'):
            picker.set_input_files(dict(name='Alice.txt', mimeType='text/plain', buffer=b'private'))
        page.get_by_text('上传中…', exact=True).wait_for()
        changed = other.evaluate("""async () => (await fetch('/api/conversations/shared_rebind',
            {method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify({revision:1,persona:'Bob'})})).json()""")
        assert changed['persona'] == 'Bob' and changed['revision'] == 2
        page.evaluate("window.dispatchEvent(new Event('focus'))")
        expect(page.locator('.persona-control .proto-label')).to_have_text('Bob')
        expect(composer).to_have_value('')
        expect(page.locator('.attach-chip')).to_have_count(0)
        page.get_by_text('已清除原画像', exact=False).wait_for()
        # Bob must be free to send even before Alice's upload returns.
        expect(page.locator('.composer-attach-btn')).to_be_enabled()
        composer.fill('Bob only')
        expect(page.get_by_title('发送', exact=True)).to_be_enabled()
        page.get_by_title('发送', exact=True).click()
        page.get_by_text('model result', exact=True).wait_for()
        assert calls[-1] == 'Bob' and model_inputs[-1][-1]['content'] == 'Bob only'
        saved = db.get('shared_rebind')['messages'][0]
        assert saved['content'] == 'Bob only' and not saved.get('attachments')
        pending, data = held_uploads.pop()
        pending.fulfill(json=data)
        page.get_by_text('未加入当前草稿', exact=False).wait_for()
        expect(page.locator('.attach-chip')).to_have_count(0)
        expect(composer).to_have_value('')
        page.get_by_label('关闭画像提示').click()

        # Same ID and name after two real rebindings, but a different draft owner.
        page.evaluate("location.hash = '#/chat/shared_aba'")
        expect(active).to_contain_text('ABA Alice')
        with page.expect_request('**/api/upload'):
            picker.set_input_files(dict(name='first.txt', mimeType='text/plain', buffer=b'first'))
        for epoch, persona in enumerate(('Bob', 'Alice'), 1):
            changed = other.evaluate("""async body => (await fetch('/api/conversations/shared_aba',
                {method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})).json()""",
                                     dict(revision=epoch, persona=persona))
            assert changed['personaEpoch'] == epoch
            page.evaluate("window.dispatchEvent(new Event('focus'))")
            expect(page.locator('.persona-control .proto-label')).to_have_text(persona)
            expect(page.locator('.composer-attach-btn')).to_be_enabled()
        composer.fill('new Alice')
        with page.expect_request('**/api/upload'):
            picker.set_input_files(dict(name='second.txt', mimeType='text/plain', buffer=b'second'))
        assert len(held_uploads) == 2
        # An unrelated metadata revision must preserve Alice's new draft and upload.
        db.patch('shared_aba', 3, {'title': 'Renamed Alice'})
        page.evaluate("window.dispatchEvent(new Event('focus'))")
        expect(active).to_contain_text('Renamed Alice')
        pending, data = held_uploads.pop(0)
        pending.fulfill(json=data)
        page.get_by_text('未加入当前草稿', exact=False).wait_for()
        expect(page.locator('.attach-chip')).to_have_count(0)
        expect(page.get_by_title('发送', exact=True)).to_be_disabled()
        expect(composer).to_have_value('new Alice')
        pending, data = held_uploads.pop()
        pending.fulfill(json=data)
        delay_uploads = False
        expect(page.locator('.attach-chip')).to_have_count(1)
        expect(page.locator('.attach-chip')).to_contain_text('second.txt')
        expect(page.get_by_title('发送', exact=True)).to_be_enabled()
        page.get_by_label('关闭画像提示').click()

        # Keep an upload in flight while both changes happen between list reads.
        delay_uploads = True
        with page.expect_request('**/api/upload'):
            picker.set_input_files(dict(name='between.txt', mimeType='text/plain', buffer=b'between'))
        page.get_by_text('上传中…', exact=True).wait_for()
        db.patch('shared_aba', 4, {'persona': 'Bob'})
        db.patch('shared_aba', 5, {'persona': 'Alice', 'title': 'Alice again'})
        page.evaluate("window.dispatchEvent(new Event('focus'))")
        expect(active).to_contain_text('Alice again')
        expect(composer).to_have_value('')
        expect(page.locator('.attach-chip')).to_have_count(0)
        page.get_by_text('已清除原画像', exact=False).wait_for()
        page.get_by_label('关闭画像提示').click()
        expect(page.locator('.composer-attach-btn')).to_be_enabled()
        composer.fill('latest Alice')
        pending, data = held_uploads.pop()
        delay_uploads = False
        pending.fulfill(json=data)
        page.get_by_text('未加入当前草稿', exact=False).wait_for()
        expect(composer).to_have_value('latest Alice')
        expect(page.locator('.attach-chip')).to_have_count(0)
        expect(page.get_by_title('发送', exact=True)).to_be_enabled()
        page.get_by_label('关闭画像提示').click()
        composer.fill('')
        other.close()

        # A successful local PATCH is held before React can see its response.
        page.evaluate("location.hash = '#/chat/shared_patching'")
        expect(active).to_contain_text('Patching Alice')
        expect(page.locator('.persona-control .proto-label')).to_have_text('Alice')
        delay_patch = True
        page.locator('.persona-control button').click()
        with page.expect_request('**/api/conversations/shared_patching'):
            page.get_by_role('option', name='Bob', exact=True).click()
        pending, data = held_patches.pop()
        assert data['persona'] == 'Bob' and db.get('shared_patching')['persona'] == 'Bob'
        expect(page.locator('.composer-attach-btn')).to_be_disabled()
        expect(picker).to_be_disabled()
        count = len(uploads)
        composer.evaluate("""el => {
          const data = new DataTransfer();
          data.items.add(new File(['secret'], 'blocked.txt', {type:'text/plain'}));
          el.dispatchEvent(new DragEvent('drop',{bubbles:true, dataTransfer:data}));
          el.dispatchEvent(new ClipboardEvent('paste',{bubbles:true, clipboardData:data}));
        }""")
        pending.fulfill(json=data)
        delay_patch = False
        expect(page.locator('.persona-control .proto-label')).to_have_text('Bob')
        expect(page.locator('.composer-attach-btn')).to_be_enabled()
        expect(page.locator('.attach-chip')).to_have_count(0)
        assert len(uploads) == count
        choose('Alice')

        # Switching away during an upload must leave the draft with its owner.
        page.locator('.new-chat-btn').click()
        get_id = "sessionStorage.getItem('easel_tab_session')"
        alice = page.evaluate(get_id)
        delay_uploads = True
        with page.expect_request('**/api/upload'):
            page.locator('input[type=file]').set_input_files(dict(name='alice.txt', mimeType='text/plain', buffer=b'a'))
        page.get_by_text('上传中…', exact=True).wait_for()
        choose('Bob')
        assert page.evaluate(get_id) != alice and page.evaluate(probe) is False
        page.get_by_text('显示所有画像对话', exact=True).click()
        alice_row = page.locator('.session-item:not(.active):not(:has(.session-toggle))', has_text='New Chat').filter(has_text='Alice')
        expect(alice_row).to_have_count(1)
        upload, data = held_uploads.pop()
        assert data['files'][0]['path'].startswith('_inbox/' + web._attachment_scope(alice.removeprefix('shared_')) + '/')
        with page.expect_response('**/api/upload'):
            upload.fulfill(json=data)
        delay_uploads = False
        expect(page.locator('.attach-chip')).to_have_count(0)
        alice_row.click()
        expect(page.locator('.attach-chip')).to_contain_text('alice.txt')
        assert page.evaluate(get_id) == alice
        expect(page.locator('.persona-control .proto-label')).to_have_text('Alice')
        page.locator('.attach-x').click()
        assert page.evaluate(probe) is True

        # The pending GET knows the blank's ID in React but not on the server.
        delay_lists = True
        with page.expect_request('**/api/conversations'):
            page.evaluate("window.dispatchEvent(new Event('focus'))")
        page.locator('.chat-input').fill('keep through stale list')
        page.locator('input[type=file]').set_input_files(dict(name='note.txt', mimeType='text/plain', buffer=b'n'))
        page.locator('.attach-chip').wait_for()
        page.locator('.chat-side-icon').click()
        with page.expect_request('**/derive'):
            page.locator('.ssp-new').click()
            page.get_by_text('5 轮', exact=True).click()
        pending, result = delayed.pop()
        assert result['parent']['id'] == alice and result['parent']['revision'] == 1
        pending.fulfill(json=result)
        page.locator('.ssp .chat-input').wait_for()
        page.locator('.ssp-x').click()
        assert held_lists
        for pending, rows in held_lists:
            assert all(row['id'] != alice for row in rows)
            with page.expect_response('**/api/conversations'):
                pending.fulfill(json=rows)
        held_lists.clear()
        page.evaluate('() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))')
        expect(active.locator('.session-side-count')).to_have_text('1')
        assert page.evaluate(get_id) == alice
        expect(page.locator('.chat-input')).to_have_value('keep through stale list')
        expect(page.locator('.attach-chip')).to_contain_text('note.txt')
        assert page.evaluate(probe) is False
        delay_lists = False
    context.close()
    print('FastAPI persona races / stale list / upload ownership / legacy read-only / drafts / incremental history PASS')


if __name__ == '__main__':
    handler = partial(SimpleHTTPRequestHandler, directory=str(ROOT / 'web/frontend/dist'))
    with ThreadingHTTPServer(('127.0.0.1', 0), handler) as server, sync_playwright() as pw:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        browser = pw.chromium.launch()
        for width in (1440, 850, 390):
            with TemporaryDirectory() as directory:
                check(browser, f'http://127.0.0.1:{server.server_port}/',
                      Conversations(Path(directory) / 'history.sqlite'), width)
        with TemporaryDirectory() as directory:
            check_account_and_history(browser, f'http://127.0.0.1:{server.server_port}/', Path(directory))
        browser.close()
        server.shutdown()
