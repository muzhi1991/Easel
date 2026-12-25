import { useEffect, useState } from 'react';
import { fetchPushKey } from '../lib/api';

const denied = '通知权限已关闭。请在系统设置的「通知」中允许 Easel 发送通知。';

export default function ChatNotifications() {
  const supported = window.isSecureContext && 'serviceWorker' in navigator &&
    'Notification' in window && 'PushManager' in window;
  const [manager, setManager] = useState<PushManager>();
  const [key, setKey] = useState('');
  const [subscription, setSubscription] = useState<PushSubscription | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    if (!supported) return;
    let disposed = false;
    async function load() {
      const reg = await navigator.serviceWorker.getRegistration();
      if (!reg?.active) throw new Error('请联网刷新页面后重试。');
      const current = await reg.pushManager.getSubscription();
      if (disposed) return;
      setManager(reg.pushManager);
      setSubscription(current);
      if (Notification.permission === 'denied') setError(denied);
      const { key } = await fetchPushKey();
      if (!disposed) setKey(key);
    }
    void load().catch(err => { if (!disposed) setError(err.message || '无法读取通知设置'); });
    return () => { disposed = true; };
  }, [supported]);

  async function toggle() {
    if (!manager || busy) return;
    setBusy(true);
    setError('');
    try {
      if (subscription) {
        await subscription.unsubscribe();
        setSubscription(null);
      } else {
        // Call subscribe directly from the tap so iOS retains user activation.
        const raw = atob(key.replace(/-/g, '+').replace(/_/g, '/'));
        const applicationServerKey = Uint8Array.from(raw, ch => ch.charCodeAt(0));
        const sub = await manager.subscribe({ userVisibleOnly: true, applicationServerKey });
        setSubscription(sub);
      }
    } catch {
      setError(Notification.permission === 'denied' ? denied : '通知设置未完成，请检查网络和通知权限后重试。');
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="board" style={{ padding: 14, marginBottom: 16 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 12, justifyContent: 'space-between' }}>
        <strong>对话完成通知</strong>
        {supported && <button className={`btn btn-sm ${subscription ? 'btn-ghost' : 'btn-primary'}`}
          disabled={busy || !manager || (!subscription && !key)} onClick={toggle}>
          {busy ? '正在设置…' : subscription ? '关闭通知' : '开启通知'}
        </button>}
      </div>
      <div className="foot-note">
        {supported ? '本设备发起的每轮对话结束时通知一次，成功或失败都会提醒。通知不显示对话内容。'
          : '请通过 HTTPS 访问。iPhone 需使用 iOS 16.4 或更高版本，并从主屏幕图标打开 Easel。'}
      </div>
      {error && <div className="env-error" role="alert">{error}</div>}
    </div>
  );
}
