import type { ChatSession } from './store';

const legacySideFields = ['parentSessionId', 'derivedAt', 'seedTurns', 'seedSnapshot', 'pendingInjections', 'pendingInjectionCount'];
export const isLegacySide = (s: ChatSession) => s.source !== 'server' &&
  (legacySideFields.some(field => Object.hasOwn(s, field)) || s.messages.some(m => m && Object.hasOwn(m, 'injectedFrom')));

export const missingDetails = (s: Omit<ChatSession, 'messages'>) =>
  !!(s.parentSessionId && !s.seedSnapshot) || (s.pendingInjectionCount ?? 0) > (s.pendingInjections?.length ?? 0);

export const missingBody = (s: ChatSession) => !!s.messageCount && !s.messages.length;

export const historyEnd = (session: ChatSession) => (session.messageStart || 0) + session.messages.length;

// Fetch the last sent message together with its reply. Its local placeholder
// may have a different clock, and only confirmed messages enter IndexedDB.
export const nextMessageStart = (session: ChatSession) =>
  historyEnd(session) - (session.messages.at(-1)?.role === 'user' ? 1 : 0);

/** Metadata refreshes preserve loaded pages; an epoch change invalidates them. */
export function mergeSessionSummary(current: ChatSession | undefined, summary: ChatSession): ChatSession {
  if (current?.source === 'server' && (current.revision || 0) > (summary.revision || 0)) return current;
  if (current?.source === 'server' && current.revision === summary.revision && !current.optimistic) {
    return (current.persona || '') === (summary.persona || '') ? current : { ...current, persona: summary.persona };
  }
  if (current?.historyLoaded && current.historyEpoch === summary.historyEpoch) {
    const start = Math.min(current.messageStart || 0, summary.messageCount || 0);
    const length = Math.max(0, (summary.messageCount || 0) - start);
    return { ...summary, messageStart: start, historyLoaded: !summary.messageCount || current.messages.length > 0,
      ...(current.seedSnapshot ? { seedSnapshot: current.seedSnapshot } : {}),
      messages: current.messages.length > length ? current.messages.slice(0, length) : current.messages };
  }
  return { ...summary, messages: [], messageStart: 0, historyLoaded: summary.messageCount === 0 && !missingDetails(summary) };
}

export type HistoryPageMode = 'latest' | 'older' | 'newer' | 'details';

/** Apply only contiguous pages from the same history, tolerating stale replies. */
export function mergeMessagePage(current: ChatSession, page: ChatSession, mode: HistoryPageMode): ChatSession {
  if (current.id !== page.id) return current;
  if (mode !== 'older' && current.optimistic) return current;
  if (missingBody(page)) {
    if (current.historyEpoch === page.historyEpoch && current.messages.length) return current;
    return { ...current, historyLoaded: false, messageStart: 0 };
  }
  if (mode === 'details' && current.historyEpoch === page.historyEpoch && current.messages.length) {
    if ((page.revision || 0) < (current.revision || 0)) return current;
    // A reply may have arrived while fetching queue details. Keep the window
    // and let the next incremental request bridge any gap.
    const offset = historyEnd(current) - (page.messageStart || 0);
    const messages = offset >= 0 && offset < page.messages.length
      ? [...current.messages, ...page.messages.slice(offset)] : current.messages;
    return { ...page, messages, messageStart: current.messageStart, historyLoaded: true };
  }
  if (mode === 'latest' || mode === 'details') {
    if ((page.revision || 0) < (current.revision || 0)) return current;
    return { ...page, historyLoaded: true };
  }
  if (!current.historyLoaded || current.historyEpoch !== page.historyEpoch) return current;
  if (mode === 'older' && historyEnd(page) !== (current.messageStart || 0)) return current;
  const replaceLast = mode === 'newer' && page.messageStart === historyEnd(current) - 1 &&
    current.messages.at(-1)?.role === 'user' && page.messages[0]?.role === 'user';
  if (mode === 'newer' && !replaceLast && page.messageStart !== historyEnd(current)) return current;
  const { messages: _messages, messageStart: _start, ...summary } = page;
  // A page can outrun the list poll. Its full server metadata also clears
  // omitted fields (e.g. pendingTurnId when that turn has just finished).
  const metadata = (page.revision || 0) >= (current.revision || 0) && !current.optimistic ? summary : current;
  return { ...metadata, historyLoaded: true,
    messageStart: mode === 'older' ? page.messageStart : current.messageStart,
    messages: mode === 'older' ? [...page.messages, ...current.messages]
      : [...(replaceLast ? current.messages.slice(0, -1) : current.messages), ...page.messages] };
}
