import { isLegacySide, missingDetails } from './sessionHistory';
import type { ChatSession } from './store';
import { loadSessions, MIGRATED_KEY } from './store';
import { cacheSummaries, cacheMessagePage, removeCachedSession, readCachedSummaries } from './historyCache';

const base = window.location.pathname.replace(/\/index\.html$/, '').replace(/\/$/, '');
async function request<T>(path = '', method = 'GET', body?: unknown, signal?: AbortSignal): Promise<T> {
  const response = await fetch(`${base}/api/conversations${path}`, {
    cache: 'no-store', method, signal, headers: { 'Content-Type': 'application/json' },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw Object.assign(new Error(typeof error.detail === 'string' ? error.detail : `会话保存失败 (${response.status})`), { status: response.status });
  }
  // A successful write invalidates every earlier list, including one whose
  // IndexedDB work is still pending. Never apply it to React afterwards.
  if (method !== 'GET' && !path.endsWith('/suggest-title')) invalidateSharedLists();
  return response.json() as Promise<T>;
}
const summarySession = (summary: Omit<ChatSession, 'messages'>): ChatSession => ({ ...summary, messages: [],
  messageStart: 0, historyLoaded: summary.messageCount === 0 && !missingDetails(summary) });
let listSequence = 0;
let pendingList: number | undefined;
export function invalidateSharedLists() { listSequence++; }

async function fetchSummaries(timeoutMs: number) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await request<Omit<ChatSession, 'messages'>[]>('', 'GET', undefined, controller.signal);
  } catch (error) {
    if (controller.signal.aborted) throw new Error('会话列表请求超时，正在自动重试。');
    throw error;
  } finally {
    clearTimeout(timer);
  }
}

export const loadSharedSessions = async (background = false, timeoutMs = 15_000) => {
  // A timer tick cannot supersede a valid slow list. Explicit refreshes and
  // writes can still invalidate it without waiting for an obsolete response.
  if (background && pendingList === listSequence) return null;
  const sequence = ++listSequence;
  pendingList = sequence;
  try {
    const known = await readCachedSummaries();
    if (sequence !== listSequence) return null;
    const summaries = (await fetchSummaries(timeoutMs)).map(summarySession);
    if (sequence !== listSequence) return null;
    await cacheSummaries(summaries, true, new Map(known.map(s => [s.id, s.revision])));
    return sequence === listSequence ? summaries : null;
  } catch (error) {
    if (sequence === listSequence) throw error;
    return null;
  } finally {
    if (pendingList === sequence) pendingList = undefined;
  }
};
export const getSharedSession = async (id: string, options: { before?: number; after?: number; epoch?: number } = {}) => {
  const query = new URLSearchParams({ limit: '50' });
  for (const [key, value] of Object.entries(options)) if (value !== undefined) query.set(key, String(value));
  const page = await request<ChatSession>(`/${encodeURIComponent(id)}?${query}`);
  await cacheMessagePage(page);
  return page;
};
export const ensureSharedSession = async (s: ChatSession) => {
  if (s.revision) return s;
  const saved = summarySession(await request<Omit<ChatSession, 'messages'>>('', 'POST', s));
  await cacheSummaries([saved], false);
  return saved;
};
export async function patchSharedSession(s: ChatSession, changes: Partial<ChatSession>): Promise<ChatSession> {
  const current = await ensureSharedSession(s);
  const saved = summarySession(await request(`/${encodeURIComponent(s.id)}`, 'PATCH', { ...changes, ...(Object.hasOwn(changes, 'persona') ? { persona: changes.persona || null } : {}), revision: current.revision }));
  await cacheSummaries([saved], false);
  return saved;
}
export const deleteSharedSession = async (s: ChatSession) => {
  if (s.revision) await request(`/${encodeURIComponent(s.id)}?revision=${s.revision}`, 'DELETE');
  await removeCachedSession(s.id);
};

/** This runs only after an explicit click in the browser chosen for migration. */
export async function importLocalSessions(): Promise<number> {
  const records = loadSessions();
  if (records.some(isLegacySide)) {
    throw new Error('发现旧版旁路会话或带回结论，无法安全导入。原记录已保留在本机。');
  }
  const local = records.filter(s => s.messages.length > 0);
  if (!local.length) return 0;
  // If backup cannot be written, abort before uploading anything.
  const raw = localStorage.getItem('easel_sessions') || '[]';
  if (!localStorage.getItem('easel_sessions_before_shared_import')) {
    localStorage.setItem('easel_sessions_before_shared_import', raw);
  }
  await request<(ChatSession | null)[]>('/import', 'POST', local.map((s) => ({
    ...s, id: `shared_${s.id}`, messages: s.messages,
  })));
  const migrated = new Set<string>(JSON.parse(localStorage.getItem(MIGRATED_KEY) || '[]'));
  local.forEach((s) => migrated.add(s.id));
  localStorage.setItem(MIGRATED_KEY, JSON.stringify([...migrated]));
  return local.length;
}

export const suggestSessionTitle = (session: ChatSession, messageIndex?: number) =>
  request<{ title: string }>(`/${encodeURIComponent(session.id)}/suggest-title`, 'POST', {
    messageIndex, historyEpoch: session.historyEpoch || 0,
  });

export async function transferSharedSession(session: ChatSession, persona: string, copy: boolean) {
  const saved = summarySession(await request<Omit<ChatSession, 'messages'>>(
    `/${encodeURIComponent(session.id)}/transfer`, 'POST', { revision: session.revision, persona, copy }));
  if (!copy) await removeCachedSession(session.id);
  await cacheSummaries([saved], false);
  return saved;
}

export async function deriveSharedSession(parent: ChatSession, turns: number | 'all') {
  type Derivation = { side: ChatSession; parent: Omit<ChatSession, 'messages'> };
  const { side, parent: summary } = await request<Derivation>(`/${encodeURIComponent(parent.id)}/derive`, 'POST', {
    turns, revision: parent.revision || 0, newParent: parent.revision ? undefined : parent,
  });
  const saved = summarySession(summary);
  await cacheSummaries([side, saved], false);
  await cacheMessagePage(side);
  return { side: { ...side, historyLoaded: true }, parent: saved };
}

async function updateQueue(parent: ChatSession, path: string, body?: object) {
  const result = await request<Omit<ChatSession, 'messages'>>(
    `/${encodeURIComponent(parent.id)}/injections${path}`, body ? 'POST' : 'DELETE', body);
  const summary = summarySession(result);
  await cacheSummaries([summary], false);
  if (parent.historyLoaded && !parent.optimistic) {
    await cacheMessagePage({ ...summary, messages: parent.messages, messageStart: parent.messageStart });
  }
  return summary;
}

export const enqueueSharedInjection = (parent: ChatSession, sideId: string, sideRevision: number, text: string) =>
  updateQueue(parent, '', { revision: parent.revision, sideId, sideRevision, text });

export const removeSharedInjection = (parent: ChatSession, injectionId: string) =>
  updateQueue(parent, `/${encodeURIComponent(injectionId)}?revision=${parent.revision}`);
