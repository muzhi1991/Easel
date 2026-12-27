import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { runInNewContext } from 'node:vm';
import { test } from 'node:test';

const require = createRequire(new URL('../../web/frontend/package.json', import.meta.url));
const ts = require('typescript');
const read = path => readFileSync(new URL(`../../web/frontend/src/${path}`, import.meta.url), 'utf8');
const compile = source => ts.transpileModule(source, {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
}).outputText;

const sideExports = {};
runInNewContext(compile(read('lib/side-session.ts')), { exports: sideExports });

// 从 App.tsx 抽取指定 hook 的源码，在 vm 里以注入的上下文执行（与现有前端测试同一套夹具思路）。
const app = ts.createSourceFile('App.tsx', read('App.tsx'), ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
function callback(name) {
  let result;
  function visit(node) {
    if (ts.isVariableDeclaration(node) && node.name.getText(app) === name) result = node;
    ts.forEachChild(node, visit);
  }
  visit(app);
  assert.ok(result, `App.tsx 中找不到 ${name}`);
  return compile(`const ${result.getText(app)}; ${name};`);
}

const history = {};
runInNewContext(compile(read('lib/sessionHistory.ts')), { exports: history });
const cache = {};
runInNewContext(compile(read('lib/historyCache.ts')), { exports: cache, require: () => history });
const parent = { id: 'shared_m', title: '主会话', source: 'server', revision: 3, historyEpoch: 0,
  messages: [], historyLoaded: true, messageCount: 0, pendingInjectionCount: 1,
  pendingInjections: [{ id: 'one', sideId: 'shared_s', sideTitle: '方案', text: '结论' }] };
const side = { id: 'shared_s', source: 'server', title: '旁路 · 方案', revision: 1, historyEpoch: 0,
  parentSessionId: parent.id, messages: [], messageCount: 0,
  seedSnapshot: { mainTitle: parent.title, turnsLabel: '最近 1 轮', items: [{ role: 'user', content: '背景' }] } };

test('derive and queue mutations use server IDs, revision checks and cache authoritative pages', async () => {
  const calls = [], pages = [], summaries = [], api = {};
  const responses = [{ side, parent }, parent, { ...parent, pendingInjections: [], pendingInjectionCount: 0, revision: 4 }];
  runInNewContext(compile(read('lib/sharedSessions.ts')), {
    exports: api, window: { location: { pathname: '/easel/' } },
    require: id => id === './sessionHistory' ? history : ({ cacheSummaries: rows => summaries.push(...rows.map(cache.summaryOnly)),
      cacheMessagePage: page => pages.push(page) }),
    fetch: async (url, init) => {
      calls.push([url, init.method, init.body && JSON.parse(init.body)]);
      return { ok: true, json: async () => responses.shift() };
    },
  });
  const {side: result, parent: authoritative} = await api.deriveSharedSession(parent, 'all');
  assert.equal(authoritative.revision, parent.revision);
  assert.equal(result.historyLoaded, true);
  assert.equal(result.messages.length, 0);
  assert.equal(result.seedSnapshot, side.seedSnapshot);
  await api.enqueueSharedInjection({ ...parent, revision: 2 }, side.id, side.revision, '结论');
  await api.removeSharedInjection(parent, 'one');
  assert.deepEqual(calls, [
    ['/easel/api/conversations/shared_m/derive', 'POST', { revision: 3, turns: 'all' }],
    ['/easel/api/conversations/shared_m/injections', 'POST', { revision: 2, sideId: side.id, sideRevision: 1, text: '结论' }],
    ['/easel/api/conversations/shared_m/injections/one?revision=3', 'DELETE', undefined],
  ]);
  assert.ok(summaries.every(s => !('seedSnapshot' in s) && !('pendingInjections' in s)));
  assert.equal(summaries[1].pendingInjectionCount, 1);
  assert.equal(pages[1].pendingInjections[0].text, '结论');
  assert.equal(pages[0].seedSnapshot, side.seedSnapshot);
  assert.equal(summaries[0].historyLoaded, false, 'empty side still needs its snapshot page');
});

test('polling retains immutable snapshots but invalidates stale queues even at the same count', () => {
  const next = s => ({ ...cache.summaryOnly(s), revision: s.revision + 1 });
  assert.equal(history.mergeSessionSummary({ ...side, historyLoaded: true }, next(side)).seedSnapshot, side.seedSnapshot);
  const updated = history.mergeSessionSummary(parent, next(parent));
  assert.equal(updated.pendingInjections, undefined);
  assert.equal(updated.pendingInjectionCount, 1);
});

test('group only visible children, keep orphans and skip the snapshot in editable drafts', () => {
  assert.equal(sideExports.groupVisibleSessions([side]).roots[0], side);
  const { roots, children } = sideExports.groupVisibleSessions([side, parent]);
  assert.equal(roots.length, 1);
  assert.equal(children.get(parent.id)[0], side);
  assert.equal(sideExports.sideTitle(side.title), '方案');
  assert.equal(sideExports.buildBringBackDraft(side), '');
  assert.equal(sideExports.buildBringBackDraft({ ...side, messages: [{role:'assistant', content:'  answer  '}] }), 'answer');
});

function sender(session, online = true, result = true, selectedPersona = '') {
  const calls = [], sessionsRef = { current: [session] };
  const send = runInNewContext(callback('sendUserAndStream'), {
    useCallback: fn => fn, sessionsRef, streamCtl: { current: {} }, streamAcc: { current: {} },
    historyBusy: { current: new Set() }, historyReady: true, historyVerified: true, navigator: { onLine: online },
    selectedPersona, setPersonaError() {}, personasLoaded: true, personas: [], ...history,
    ensureSharedSession: async s => s, setHistoryError() {}, reportHistoryError(e) { throw e; }, refreshShared() {},
    saveSessions() {}, updateSessionTitle() {}, setSessions() {},
    startStream: async (...args) => { calls.push(args); return result; },
  });
  return { send, calls, sessionsRef };
}

test('async sends request only queue IDs, never clear a rejected turn or inject on the client', async () => {
  const { send, calls, sessionsRef } = sender(parent, true, false);
  assert.equal(await send(parent.id, '继续'), false);
  assert.equal(calls[0][1], '继续');
  assert.equal(calls[0][5].displayMessage, '继续');
  assert.deepEqual([...calls[0][5].consumeInjectionIds], ['one']);
  assert.equal(sessionsRef.current[0].pendingInjections, parent.pendingInjections);
  for (const [s, online] of [[parent, false], [{...parent, pendingTurnId:'busy'}, true],
    [{...parent, pendingInjections:undefined}, true]]) {
    const blocked = sender(s, online);
    assert.equal(await blocked.send(parent.id, 'now'), false);
    assert.equal(blocked.calls.length, 0);
  }
});

test('retries preserve committed content and absolute index without consuming newer conclusions', async () => {
  const { send, calls } = sender({ ...parent, messageStart: 50, messageCount: 51,
    messages: [{role:'user', content:'继续', agentContent:'stored'}] });
  await send(parent.id, '继续', [], 'stored', 0);
  assert.equal(calls[0][1], 'stored');
  assert.equal(calls[0][5].truncateAt, 50);
  assert.equal(calls[0][5].consumeInjectionIds, undefined);
});

test('general-mode side sends only the real first user turn', async () => {
  const { send, calls, sessionsRef } = sender({ ...side, historyLoaded: true });
  assert.ok(await send(side.id, 'first'));
  assert.equal(calls[0][1], 'first');
  assert.equal(calls[0][2], undefined);
  assert.equal(sessionsRef.current[0].messages.length, 1);
});

function effectContaining(fragment, context) {
  const effect = app.statements.find(n => ts.isFunctionDeclaration(n) && n.name.text === 'App')
    .body.statements.find(n => n.getText(app).startsWith('useEffect(') && n.getText(app).includes(fragment));
  assert.ok(effect);
  runInNewContext(compile(effect.getText(app)), { useEffect: fn => fn(), ...context });
}

test('drawer replays only loaded history and finishes independently of the main stream, even after close', () => {
  const loads = [], resumed = [], refreshed = [];
  const pending = { ...side, pendingTurnId:'job', historyLoaded:true, messageCount:1, messages:[{role:'user'}] };
  const ctx = { panelOpen:true, panelSideId:side.id, panelSide:pending, online:true, historyVerified:true,
    sessions:[parent, pending], finishingStreams:{current:new Map()}, messageLoading:{}, messageErrors:{},
    loadMessages:id => loads.push(id), resumePendingTurn:id => resumed.push(id), ...history };
  effectContaining('ids.add(panelSideId)', ctx);
  effectContaining('resumePendingTurn(panelSideId)', { ...ctx, panelSide:side });
  effectContaining('resumePendingTurn(panelSideId)', ctx);
  assert.deepEqual(resumed, [side.id]);
  const append = runInNewContext(callback('appendAssistant'), { useCallback: fn => fn,
    sessionsRef:{current:ctx.sessions}, reportHistoryError(e) { throw e; }, refreshShared:async id => refreshed.push(id) });
  append(side.id, {role:'assistant', content:'ok'});
  assert.deepEqual(refreshed, [side.id]);
  ctx.finishingStreams.current.set(side.id, 'job');
  ctx.panelOpen = false;
  effectContaining('ids.add(panelSideId)', ctx);
  assert.deepEqual(loads, [side.id, side.id]);
  let streams = { [side.id]:{}, [parent.id]:{} };
  ctx.setStreams = fn => { streams = fn(streams); };
  effectContaining('const settled =', ctx);
  assert.ok(streams[side.id]);
  ctx.sessions[1] = { ...pending, pendingTurnId:undefined, messageCount:2, messages:[...pending.messages,{role:'assistant'}] };
  effectContaining('const settled =', ctx);
  assert.deepEqual(Object.keys(streams), [parent.id]);
  assert.equal(ctx.finishingStreams.current.size, 0);
});

test('shared ChatPage renders a collapsible seed without a fake bubble and renders pending actions', () => {
  const exports = {};
  runInNewContext(compile(read('components/ChatPage.tsx')), {
    exports, require: id => id === '../lib/sessionHistory' ? history : id.startsWith('react') ? require(id) :
      new Proxy({}, {get: () => () => null}),
  });
  const render = session => require('react-dom/server').renderToStaticMarkup(
    require('react').createElement(exports.default, { session, apiDirect:true }));
  const html = render({ ...side, historyLoaded:true });
  assert.match(html, /<details class="seed-card">/);
  assert.match(html, /背景/);
  assert.doesNotMatch(html, /data-message-index/);
  assert.match(render(parent), /待带入结论.*立即发送/);
});

test('an empty positive-count tail cannot become a loaded history after eviction', () => {
  const evicted = { ...parent, messageCount: 2, historyLoaded: false };
  const empty = { ...evicted, messageStart: 2, historyLoaded: true, messages: [] };
  for (const mode of ['newer', 'latest', 'details']) {
    const missing = history.mergeMessagePage(evicted, empty, mode);
    assert.equal(missing.historyLoaded, false);
    assert.equal(missing.messageStart, 0);
    const page = { ...evicted, messages: [{role:'user'}, {role:'assistant'}], messageStart: 0 };
    const restored = history.mergeMessagePage(missing, page, 'latest');
    assert.ok(restored.historyLoaded);
    assert.equal(history.historyEnd(restored), 2);
    assert.equal(history.mergeMessagePage(restored, empty, mode), restored);
  }
});

test('draft truncation preserves an emoji at the code point limit', () => {
  const prefix = 'a'.repeat(3999);
  const draft = sideExports.buildBringBackDraft({ ...side,
    messages: [{role:'assistant', content:prefix + '🐈x'}] });
  assert.equal(draft, prefix + '🐈');
});

test('legacy side imports preserve local records and never mark a hidden conclusion migrated', async () => {
  const store = {}, api = {}, values = new Map();
  const localStorage = { getItem: key => values.get(key) ?? null, setItem: (key, value) => values.set(key, value) };
  runInNewContext(compile(read('lib/store.ts')), { exports: store, localStorage });
  runInNewContext(compile(read('lib/sharedSessions.ts')), {
    exports: api, window: {location: {pathname:'/'}}, localStorage,
    require: id => ({ './store':store, './sessionHistory':history, './historyCache':cache })[id],
    fetch: () => assert.fail('unsafe record uploaded'),
  });
  const message = {role:'user', content:'visible', agentContent:'legacy-hidden'};
  for (const fields of [{parentSessionId:'legacy'}, {pendingInjections:[]},
    {messages:[{...message, injectedFrom:[{text:'legacy-hidden'}]}]}]) {
    const raw = JSON.stringify([{id:'old', messages:[message], ...fields}]);
    values.set('easel_sessions', raw);
    await assert.rejects(api.importLocalSessions(), /无法安全导入/);
    assert.equal(values.get('easel_sessions'), raw);
    assert.equal(values.has(store.MIGRATED_KEY), false);
  }
});

test('a detail fetch racing a new exchange keeps the full loaded window', () => {
  const messages = Array.from({length:102}, (_, i) => ({role:i % 2 ? 'assistant' : 'user', content:String(i)}));
  const current = {...parent, messageCount:100, messageStart:0, messages:messages.slice(0,100), pendingInjections:undefined};
  const latest = {...parent, messageCount:102, revision:4, messageStart:52, messages:messages.slice(52)};
  const merged = history.mergeMessagePage(current, latest, 'details');
  assert.equal(merged.messageStart, 0);
  assert.equal(merged.messages.length, 102);
  assert.equal(merged.messages[0], messages[0]);
  assert.equal(merged.messages.at(-1), messages.at(-1));
  assert.equal(merged.pendingInjections[0].text, '结论');
});

test('a legacy local conclusion cannot enter the send or retry path', async () => {
  const local = {id:'old', messages:[{role:'user', content:'text', agentContent:'old', injectedFrom:[]}]};
  const { send, calls } = sender(local);
  assert.equal(await send(local.id, 'text', [], 'old', 0), false);
  assert.equal(await send(local.id, 'send'), false);
  assert.equal(calls.length, 0);
});

test('an appended page ahead of the summary clears the finished turn and carries queue details', () => {
  const current = {...parent, messageCount:1, messageStart:0, pendingTurnId:'first',
    messages:[{role:'user', content:'question'}], pendingInjections:undefined};
  const reply = {...parent, revision:4, messageCount:2, messageStart:1, messages:[{role:'assistant', content:'done'}]};
  const merged = history.mergeMessagePage(current, reply, 'newer');
  assert.equal(merged.pendingTurnId, undefined);
  assert.equal(merged.pendingInjections[0].id, 'one');
  assert.equal(merged.messages.length, 2);
});


test('shared sends fail closed if the selected account differs from the bound persona', async () => {
  const { send, calls } = sender(parent, true, true, 'Bob');
  assert.equal(await send(parent.id, 'do not dispatch'), false);
  assert.deepEqual(calls, []);
});

test('legacy side actions do not open dialogs or touch storage, history or remote sessions', async () => {
  const record = { id: 'old', parentSessionId: 'old-main', sessionKey: 'remote', messages: [] };
  for (const name of ['handleSessionArchive', 'handleSessionDelete', 'handleSessionRename', 'handleTransfer']) {
    const fail = () => assert.fail(name);
    const action = runInNewContext(callback(name), {
      ...history, sessionsRef: { current: [record] }, activeSessionId: record.id, selectedPersona: '',
      useCallback: fn => fn, window: {confirm: fail}, setRenameTarget: fail, setTransferTarget: fail,
      setSessions: fail, updateShared: fail, clearStream: fail, refreshShared: fail, reportHistoryError: fail,
      deleteRemoteSession: fail, saveSessions: fail,
    });
    await action(record.id, true);
  }
});

test('a late list cannot supersede a newer list in React or the summary cache', async () => {
  const api = {}, saved = [], pending = [];
  runInNewContext(compile(read('lib/sharedSessions.ts')), {
    exports: api, AbortController, setTimeout, clearTimeout, window: { location: { pathname: '/' } },
    require: id => id === './sessionHistory' ? history : {
      readCachedSummaries: async () => [], cacheSummaries: rows => saved.push(rows),
    },
    fetch: () => new Promise(resolve => pending.push(rows => resolve({ok: true, json: async () => rows}))),
  });
  const old = api.loadSharedSessions();
  await new Promise(resolve => setImmediate(resolve));
  const latest = api.loadSharedSessions();
  await new Promise(resolve => setImmediate(resolve));
  pending[1]([parent]);
  assert.equal((await latest)[0].id, parent.id);
  pending[0]([]);
  assert.equal(await old, null);
  assert.equal(saved.length, 1);
  assert.equal(saved[0][0].id, parent.id);
});

test('timer ticks skip valid lists but do not block a fresh list after a shared write', async () => {
  const api = {}, saved = [], pending = [];
  runInNewContext(compile(read('lib/sharedSessions.ts')), {
    exports: api, AbortController, setTimeout, clearTimeout, window: { location: { pathname: '/' } },
    require: id => id === './sessionHistory' ? history : {
      readCachedSummaries: async () => [], cacheSummaries: rows => saved.push(rows),
    },
    fetch: () => new Promise(resolve => pending.push(rows => resolve({ok: true, json: async () => rows}))),
  });
  const tick = () => api.loadSharedSessions(true);
  const old = tick();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(await tick(), null);
  assert.equal(pending.length, 1);
  api.invalidateSharedLists();
  const fresh = tick();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(pending.length, 2);
  pending[0]([]);
  assert.equal(await old, null);
  assert.equal(await tick(), null);
  pending[1]([parent]);
  assert.equal((await fresh)[0].revision, parent.revision);
  assert.equal(saved.length, 1);
});

test('timeout aborts a stuck list and frees the next background poll to update the cache', async () => {
  const api = {}, saved = [];
  let first;
  runInNewContext(compile(read('lib/sharedSessions.ts')), {
    exports: api, AbortController, setTimeout, clearTimeout, window: { location: { pathname: '/' } },
    require: id => id === './sessionHistory' ? history : {
      readCachedSummaries: async () => [], cacheSummaries: rows => saved.push(rows),
    },
    fetch: async (_, {signal}) => {
      if (first) return {ok: true, json: async () => [parent]};
      first = signal;
      return new Promise((_, reject) => signal.addEventListener('abort', () => reject(signal.reason)));
    },
  });
  await assert.rejects(api.loadSharedSessions(true, 25), /会话列表请求超时/);
  assert.equal(first.aborted, true);
  assert.equal(saved.length, 0);
  const fresh = await api.loadSharedSessions(true);
  assert.equal(fresh[0].id, parent.id);
  assert.deepEqual(saved, [fresh]);
});
