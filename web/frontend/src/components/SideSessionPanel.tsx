import { useState, useRef, useLayoutEffect, type ReactNode } from 'react';
import type { ChatDraft } from './ChatPage';
import type { ChatSession, StreamState } from '../lib/store';
import { buildBringBackDraft, sideTitle } from '../lib/side-session';
import { IconSideSession, IconArrowLeft, IconPlus } from './icons';

interface SideSessionPanelProps {
  mainSession: ChatSession;                     // 面板锚定的主会话
  sideSessions: ChatSession[];                  // 该主会话的全部旁路会话
  openSideId: string | null;                    // chat 模式打开的旁路会话；null = list 模式
  streams?: Record<string, StreamState>;        // 各会话的流式态（列表角标与 chat 模式共用）
  onClose: () => void;                          // 关闭整个面板
  onSelectSide: (id: string | null) => void;    // 切换 chat/list 模式
  onDerive: (turns: number | 'all') => void;    // 新建旁路会话（携带主会话最近 N 轮）
  children?: ReactNode;
  readOnly: boolean;
  canBring: boolean;
  conclusion?: ChatDraft['conclusion'];
  bringing: boolean;
  onEdit: (value?: ChatDraft['conclusion']) => void;
  historyError?: string;
  onBringBack: () => Promise<boolean>;
  onDeleteSide: (sideId: string) => void;
}

const GRAN_OPTIONS = [5, 10, 20, 'all'] as const;

/** 会话待答问题数：只统计仍处于 pending 的卡片（已答/过期不提示）。 */
function pendingQuestionCount(stream?: StreamState): number {
  return (stream?.questions || []).filter((q) => (q.status || 'pending') === 'pending').length;
}

export default function SideSessionPanel({
  mainSession, sideSessions, openSideId, streams, historyError, readOnly, canBring, conclusion, bringing, onEdit,
  onClose, onSelectSide, onDerive, onBringBack, onDeleteSide, children,
}: SideSessionPanelProps) {
  const [granOpen, setGranOpen] = useState(false);
  const [bringFailed, setBringFailed] = useState(false);
  const bringOpen = conclusion !== undefined;
  const draft = conclusion?.text ?? '';
  const [brought, setBrought] = useState<string | null>(null);  // 已带回过的旁路会话 id（提示用）
  const draftRef = useRef<HTMLTextAreaElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  // Switching between the list and a branch unmounts the focused control.
  useLayoutEffect(() => {
    if (document.activeElement === document.body) closeRef.current?.focus();
  }, []);

  const side = openSideId ? sideSessions.find((s) => s.id === openSideId) || null : null;
  const stale = !!conclusion && conclusion.sideRevision !== side?.revision;
  // 打开带回表单：预填确定性草稿
  const openBringForm = () => {
    if (!side?.revision || !canBring) return;
    setBringFailed(false);
    onEdit({ text: buildBringBackDraft(side), sideRevision: side.revision });
    requestAnimationFrame(() => draftRef.current?.focus());
  };

  const confirmBringBack = async () => {
    if (!side || !canBring || stale || bringing || !draft.trim()) return;
    setBringFailed(false);
    if (await onBringBack()) setBrought(side.id);
    else setBringFailed(true);
  };

  if (!side) {
    // ---- list 模式 ----
    return (
      <aside className="ssp" onClick={(e) => e.stopPropagation()}>
        <header className="ssp-head">
          <span className="ssp-title"><IconSideSession size={14} className="ssp-title-icon" />旁路会话</span>
          <button ref={closeRef} className="ssp-x" onClick={onClose} title="关闭">×</button>
        </header>
        {historyError && <div className="ssp-error" role="alert">{historyError}</div>}
        <div className="ssp-sub">{sideSessions.length ? `${sideSessions.length} 条 · 与主对话互不污染` : '与主对话互不污染的试错 / 探索对话'}</div>
        <div className="ssp-list">
          {sideSessions.map((sd) => {
            const waiting = pendingQuestionCount(streams?.[sd.id]);
            return (
              <div key={sd.id} className="ssp-item">
                <button className="ssp-item-main" onClick={() => onSelectSide(sd.id)} title={sd.title}>
                  <span className="ssp-item-icon"><IconSideSession size={13} /></span>
                  <span className="ssp-item-body">
                    <span className="ssp-item-title">
                      {sideTitle(sd.title)}
                      {waiting > 0 && <span className="ssp-item-dot" title="有待回答的问题" />}
                    </span>
                    <span className="ssp-item-meta">
                      {waiting > 0 ? `待答 ${waiting}` : sd.pendingTurnId ? '执行中' : sd.messageCount ? `${sd.messageCount} 条消息` : '尚未开局'}
                    </span>
                  </span>
                </button>
                <button className="ssp-item-x" onClick={() => onDeleteSide(sd.id)} title="删除">×</button>
              </div>
            );
          })}
          {!sideSessions.length && <div className="ssp-empty">还没有旁路会话。新建一个，携带主会话最近的上下文开局。</div>}
        </div>
        {!granOpen ? (
          <button className="ssp-new" disabled={readOnly} onClick={() => setGranOpen(true)}>
            <IconPlus size={13} /> 新建旁路会话
          </button>
        ) : (
          <div className="ssp-gran">
            <div className="ssp-gran-label">携带「{mainSession.title}」最近：</div>
            <div className="ssp-gran-opts">
              {GRAN_OPTIONS.map((n) => (
                <button key={String(n)} className="ssp-gran-opt" disabled={readOnly}
                  onClick={() => { setGranOpen(false); onDerive(n); }}>
                  {n === 'all' ? '全部轮次' : `${n} 轮`}
                </button>
              ))}
            </div>
            <button className="ssp-gran-cancel" onClick={() => setGranOpen(false)}>取消</button>
          </div>
        )}
      </aside>
    );
  }

  // ---- chat 模式 ----
  return (
    <aside className="ssp" onClick={(e) => e.stopPropagation()}>
      <header className="ssp-head">
        <button className="ssp-back" onClick={() => onSelectSide(null)} title="返回旁路会话列表"><IconArrowLeft size={15} /></button>
        <span className="ssp-title ssp-title-ellipsis" title={side.title}>
          <IconSideSession size={13} className="ssp-title-icon" />
          <span className="ssp-title-text">{sideTitle(side.title)}</span>
        </span>
        {side.persona && <span className="ssp-persona" title={`画像：${side.persona}`}>{side.persona}</span>}
        <button className="ssp-bring-btn" onClick={openBringForm} disabled={!canBring || bringOpen}
          title="把这段旁路对话的结论整理后带回主会话">带回主会话</button>
        <button ref={closeRef} className="ssp-x" onClick={onClose} title="关闭">×</button>
      </header>

      {historyError && <div className="ssp-error" role="alert">{historyError}</div>}
      {bringOpen && (
        <div className="ssp-bring">
          <div className="ssp-bring-label">带回内容（可编辑，默认取最近回复，最多 4000 字）：</div>
          <textarea ref={draftRef} className="ssp-bring-text" value={draft}
            onChange={(e) => onEdit({ ...conclusion, text: [...e.target.value].slice(0, 4000).join('') })} rows={6} />
          {stale && <div role="alert" className="ssp-error">
            旁路会话已更新，请核对最新回复后再带回。
            <button disabled={!canBring || bringing} onClick={openBringForm}>用最新回复替换草稿</button>
          </div>}
          {bringFailed && !historyError && <div className="ssp-error" role="alert">
            {mainSession.pendingInjectionCount === 5 ? '待带入结论已满，请先在主会话发送或移除。' : '带回未确认，请核对主会话的待带入结论。'}
          </div>}
          <div className="ssp-bring-bar">
            <button className="ssp-bring-cancel" onClick={() => onEdit(undefined)}>不带回</button>
            <button className="ssp-bring-ok" onClick={confirmBringBack} disabled={!canBring || stale || bringing || !draft.trim()}>带回主会话</button>
          </div>
        </div>
      )}
      {!bringOpen && brought === side.id && mainSession.pendingInjections?.some(item => item.sideId === side.id) && (
        <div className="ssp-brought-note">已加入待带入：主会话下一次提问会一并送达 ✓</div>
      )}

      {/* The same ChatPage owns recovery, scrolling, questions and attachments in both views. */}
      {children}
    </aside>
  );
}
