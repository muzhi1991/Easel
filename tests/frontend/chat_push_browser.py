"""Exercise the built app with a local worker and simulated push service. No device is contacted."""
import argparse
import base64
import functools
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import threading
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright


def check(browser, url):
    context = browser.new_context(viewport={'width': 390, 'height': 844}, is_mobile=True, has_touch=True)
    context.add_init_script("""localStorage.setItem('easel_onboarding_seen','1');
      Object.defineProperty(window, 'Notification', {value:{permission:'granted'}});
      let current;
      class FakePushManager {
        async getSubscription() { return current; }
        async subscribe(options) {
          if (!navigator.userActivation.isActive || !options.userVisibleOnly || options.applicationServerKey.length !== 65)
            throw Error('Subscription requires a tap and a public key');
          return current = {
            toJSON: () => ({endpoint:'https://web.push.apple.com/test',keys:{auth:'test',p256dh:'test'}}),
            unsubscribe: async () => {current = null; return true;}
          };
        }
      }
      Object.defineProperty(window,'PushManager',{value:FakePushManager});
      Object.defineProperty(ServiceWorkerRegistration.prototype,'pushManager',{value:new FakePushManager()});
    """)
    turns = []
    def api(route):
        path = urlsplit(route.request.url).path
        if path == '/api/conversations':
            data = [{'id': 'shared_phone', 'title': 'Phone', 'revision': 1, 'created': 1, 'source': 'server',
                     'historyEpoch': 0, 'messageCount': 0}]
        elif path == '/api/push/public-key':
            data = {'key': base64.urlsafe_b64encode(bytes(65)).decode().rstrip('=')}
        elif path in ('/api/status', '/api/settings/bootstrap'):
            data = {'gateway': True, 'transport': 'api', 'personas': [], 'modelConfigured': True}
        elif path == '/api/chat/stream':
            turns.append(route.request.post_data_json)
            route.fulfill(content_type='text/event-stream', body='event: error\ndata: "test"\n\nevent: done\ndata: {}\n\n')
            return
        else:
            route.fulfill(status=404, json={})
            return
        route.fulfill(json=data)
    context.route('**/api/**', api)
    page = context.new_page()
    page.set_default_timeout(6000)
    page.goto(url + '#/chat/shared_phone', wait_until='domcontentloaded')
    page.wait_for_function('!!navigator.serviceWorker.controller')
    page.locator('textarea').wait_for()
    def settings():
        page.get_by_role('button', name='打开导航').click()
        page.locator('.settings-gear').click()
        page.get_by_role('button', name='更多设置').click()
    settings()
    page.get_by_role('button', name='开启通知').click()
    page.get_by_role('button', name='关闭通知').wait_for()
    page.locator('.settings-close').click()
    page.locator('textarea').fill('test')
    page.get_by_title('发送', exact=True).click()
    page.wait_for_timeout(500)
    assert len(turns) == 1 and turns[0]['pushSubscription']['endpoint'] == 'https://web.push.apple.com/test'
    settings()
    page.get_by_role('button', name='关闭通知').click()
    page.get_by_role('button', name='开启通知').wait_for()
    assert page.evaluate('navigator.serviceWorker.ready.then(r => r.pushManager.getSubscription())') is None
    context.close()
    print('Mobile cold launch, enable, submit, disable: PASS')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--dist', default='web/frontend/dist')
    args = parser.parse_args()
    handler = functools.partial(SimpleHTTPRequestHandler, directory=args.dist)
    with ThreadingHTTPServer(('127.0.0.1', 0), handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        with sync_playwright() as p, p.chromium.launch() as browser:
            check(browser, f'http://127.0.0.1:{server.server_port}/')
        server.shutdown()
