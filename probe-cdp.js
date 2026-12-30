const list = await (await fetch('/json/list')).json();
const pg = list.find(t => t.type === 'page' && (t.url || '').includes('arena.ai'));
if (!pg) return 'no arena page: ' + JSON.stringify(list.filter(t=>t.type==='page').map(t=>t.url));

const wsUrl = pg.webSocketDebuggerUrl.replace('ws://localhost:9222', location.origin.replace('https', 'wss'));
const ws = new WebSocket(wsUrl);
await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; setTimeout(() => rej(new Error('ws timeout')), 8000); });

let nextId = 1;
function call(method, params) {
  const myId = nextId++;
  return new Promise((resolve) => {
    const onMsg = (ev) => {
      const d = JSON.parse(ev.data);
      if (d.id === myId) { ws.removeEventListener('message', onMsg); resolve(d); }
    };
    ws.addEventListener('message', onMsg);
    ws.send(JSON.stringify({ id: myId, method, params }));
    setTimeout(() => resolve({ timeout: true }), 12000);
  });
}

const expr = "(async () => { const out = {}; "
  + "try { const r = await fetch('/api/me'); out.me_status = r.status; const j = await r.json(); out.email = j.user ? j.user.email : null; } catch (e) { out.me_err = String(e); } "
  + "out.url = location.href; "
  + "const ta = document.querySelector('[role=textbox]'); out.composer = ta ? (ta.getAttribute('aria-label') || 'yes') : 'none'; "
  + "out.modal = !!document.querySelector('[role=dialog]'); "
  + "out.body = document.body.innerText.slice(0, 200).replace(/\\s+/g, ' '); "
  + "return JSON.stringify(out); })()";

const r = await call('Runtime.evaluate', { expression: expr, awaitPromise: true, returnByValue: true });
ws.close();
return (r.result && r.result.result && r.result.result.value) || JSON.stringify(r).slice(0, 400);
