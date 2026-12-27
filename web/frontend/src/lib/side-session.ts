import type { ChatSession } from './store';

export function sideTitle(title: string) {
  return title.replace(/^旁路\s*·\s*/, '').trim() || '旁路会话';
}

export function buildBringBackDraft(side: ChatSession) {
  const text = side.messages.findLast(m => m.role === 'assistant' && m.content.trim())?.content.trim() ?? '';
  return [...text].slice(0, 4000).join('');
}

export function groupVisibleSessions(visible: ChatSession[]) {
  const parents = new Set(visible.filter(s => !s.parentSessionId).map(s => s.id));
  const roots: ChatSession[] = [];
  const children = new Map<string, ChatSession[]>();
  for (const item of visible) {
    const id = item.parentSessionId;
    if (!id || !parents.has(id)) roots.push(item);
    else {
      if (!children.has(id)) children.set(id, []);
      children.get(id)!.push(item);
    }
  }
  return { roots, children };
}
