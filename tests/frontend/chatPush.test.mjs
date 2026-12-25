import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { runInNewContext } from 'node:vm';

const script = readFileSync(new URL('../../web/frontend/sw-template.js', import.meta.url), 'utf8');
const scope = 'https://example.org/easel/';
function worker(windows = []) {
  const events = {}, notices = [], launches = [];
  const self = {
    addEventListener(name, fn) { events[name] = fn; },
    registration: { scope, async showNotification(title, options) { notices.push({ title, ...options }); } },
    clients: { async matchAll() { return windows; }, async openWindow(url) { launches.push(url); } },
  };
  runInNewContext(script, { self, URL, __PRECACHE_FILES__: [] });
  async function dispatch(type, event) {
    let work;
    events[type]({ ...event, waitUntil(promise) { work = promise; } });
    await work;
  }
  return { notices, launches, dispatch };
}

test('completion push displays one generic notification and opens a scoped conversation', async () => {
  const { dispatch, notices, launches } = worker();
  const payload = { type: 'chat-complete', session: 'shared_phone', turn: 'abc', content: 'sensitive' };
  await dispatch('push', { data: { json: () => payload } });
  assert.equal(notices.length, 1);
  assert.equal(notices[0].tag, 'chat-abc');
  assert.ok(!JSON.stringify(notices[0]).includes('sensitive'));
  await dispatch('notificationclick', { notification: { ...notices[0], close() {} } });
  assert.deepEqual(launches, [scope + '#/chat/shared_phone']);
});

test('click focuses an existing app, never an attachment or arbitrary URL', async () => {
  const actions = [];
  const app = { url: scope, focus() { actions.push('focus'); }, postMessage(msg) { actions.push(msg.session); } };
  const { dispatch, launches } = worker([{ url: scope + 'image.png' }, app]);
  await dispatch('notificationclick', { notification: { data: { session: 'shared_phone' }, close() {} } });
  assert.deepEqual(actions, ['focus', 'shared_phone']);
  assert.equal(launches.length, 0);
  const cold = worker();
  await cold.dispatch('notificationclick', { notification: { data: { session: '//other.example' }, close() {} } });
  assert.deepEqual(cold.launches, [scope]);
});
