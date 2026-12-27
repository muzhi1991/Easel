import { useEffect, useRef, useState } from 'react';

type InstallPrompt = Event & { prompt: () => Promise<void>; userChoice: Promise<{ outcome: string }> };
let registration: Promise<ServiceWorkerRegistration> | undefined;

// The URL is always sw.js. Ask each installed worker for its own build hash.
function workerVersion(worker: ServiceWorker): Promise<string | null> {
  return new Promise(resolve => {
    const channel = new MessageChannel();
    const finish = (version: unknown) => {
      clearTimeout(timeout);
      channel.port1.close();
      resolve(typeof version === 'string' && version ? version : null);
    };
    const timeout = setTimeout(() => finish(null), 2500);
    channel.port1.onmessage = event => finish(event.data?.version);
    try {
      worker.postMessage({ type: 'GET_VERSION' }, [channel.port2]);
    } catch {
      finish(null);
    }
  });
}

export default function PwaNotice({ busy, hasSavedDraft }: { busy: boolean; hasSavedDraft: boolean }) {
  const busyRef = useRef(busy);
  busyRef.current = busy || hasSavedDraft;
  const [waiting, setWaiting] = useState<ServiceWorker | null>(null);
  const [install, setInstall] = useState<InstallPrompt | null>(null);
  const [notice, setNotice] = useState('');
  const [updating, setUpdating] = useState(false);
  useEffect(() => {
    const onInstall = (event: Event) => { event.preventDefault(); setInstall(event as InstallPrompt); };
    const installed = () => setInstall(null);
    window.addEventListener('beforeinstallprompt', onInstall);
    window.addEventListener('appinstalled', installed);
    return () => { window.removeEventListener('beforeinstallprompt', onInstall); window.removeEventListener('appinstalled', installed); };
  }, []);
  useEffect(() => {
    if (!import.meta.env.PROD || !window.isSecureContext || !('serviceWorker' in navigator)) return;
    let disposed = false;
    let cleanup = () => {};
    let controlled = !!navigator.serviceWorker.controller;
    const onChange = () => {
      // The initial claim needs no reload, but subsequent upgrades do.
      if (controlled) window.location.reload();
      controlled = !!navigator.serviceWorker.controller;
    };
    const onMessage = (event: MessageEvent) => {
      if (event.data?.type === 'CAN_UPDATE') {
        const hasDraft = Array.from(document.querySelectorAll('textarea')).some(el => !!el.value.trim());
        const hasAttachments = !!document.querySelector('.composer-attachments');
        event.ports[0]?.postMessage({ safe: !busyRef.current && !hasDraft && !hasAttachments });
      }
    };
    navigator.serviceWorker.addEventListener('controllerchange', onChange);
    navigator.serviceWorker.addEventListener('message', onMessage);
    registration ??= navigator.serviceWorker.register('./sw.js', { scope: './', updateViaCache: 'none' });
    void registration.then(reg => {
      if (disposed) return;
      let generation = 0;
      const checkWaiting = async (candidate = reg.waiting) => {
        const current = ++generation;
        const active = reg.active;
        if (disposed) return;
        setWaiting(null);
        setUpdating(false);
        setNotice('');
        if (!candidate || !active || active === candidate) return;
        const [running, pending] = await Promise.all([workerVersion(active), workerVersion(candidate)]);
        // A newer install or activation may have overtaken the version replies.
        if (disposed || current !== generation || candidate.state !== 'installed' || reg.active !== active) return;
        // Legacy workers cannot answer. Keep real updates reachable in that case.
        if (!running || running !== pending) setWaiting(candidate);
      };
      const found = () => {
        const worker = reg.installing;
        worker?.addEventListener('statechange', () => {
          // During the installed event reg.waiting may not be assigned yet.
          void checkWaiting(worker.state === 'installed' ? worker : reg.waiting);
        });
      };
      reg.addEventListener('updatefound', found);
      void checkWaiting();
      found();
      const check = () => { if (document.visibilityState === 'visible' && navigator.onLine) void reg.update().catch(() => {}); };
      document.addEventListener('visibilitychange', check);
      const timer = setInterval(check, 60 * 60 * 1000);
      cleanup = () => { clearInterval(timer); reg.removeEventListener('updatefound', found); document.removeEventListener('visibilitychange', check); };
    }).catch(() => { registration = undefined; });
    return () => {
      disposed = true; cleanup();
      navigator.serviceWorker.removeEventListener('controllerchange', onChange);
      navigator.serviceWorker.removeEventListener('message', onMessage);
    };
  }, []);
  const update = () => {
    if (!waiting || busy) return;
    setUpdating(true);
    const channel = new MessageChannel();
    const timeout = setTimeout(() => { setUpdating(false); setNotice('更新暂未完成，请稍后重试。'); channel.port1.close(); }, 5000);
    channel.port1.onmessage = (event) => {
      clearTimeout(timeout); channel.port1.close();
      if (!event.data?.safe) { setUpdating(false); setNotice('请先结束其他窗口的对话，并发送或清空草稿后更新。'); }
    };
    waiting.postMessage({ type: 'UPDATE' }, [channel.port2]);
  };
  if (!waiting && !install && !notice) return null;
  return <div className="history-notice pwa-notice" role="status">
    {waiting && <><span>新版本已准备好。</span><button className="btn btn-sm" disabled={busy || updating} onClick={update}>
      {busy ? '对话结束后可更新' : updating ? '正在更新…' : '更新并刷新'}
    </button></>}
    {install && <button className="btn btn-sm" onClick={async () => {
      try { await install.prompt(); await install.userChoice; } finally { setInstall(null); }
    }}>安装 Easel</button>}
    {notice && <span>{notice}</span>}
  </div>;
}
