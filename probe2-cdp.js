const list = await (await fetch('/json/list')).json();
const pg = list.find(t => t.type === 'page' && (t.url || '').includes('arena.ai'));
if (!pg) return 'no arena page';
const wsUrl = pg.webSocketDebuggerUrl.replace('ws://localhost:9222', location.origin.replace('https', 'wss'));
const ws = new WebSocket(wsUrl);
await new Promise(function (res, rej) { ws.onopen = res; ws.onerror = rej; setTimeout(function(){ rej(new Error('ws timeout')); }, 8000); });
let nextId = 1;
function call(method, params) {
  const myId = nextId++;
  return new Promise(function (resolve) {
    const onMsg = function (ev) {
      const d = JSON.parse(ev.data);
      if (d.id === myId) { ws.removeEventListener('message', onMsg); resolve(d); }
    };
    ws.addEventListener('message', onMsg);
    ws.send(JSON.stringify({ id: myId, method: method, params: params }));
    setTimeout(function(){ resolve({ timeout: true }); }, 12000);
  });
}
const expr = "JSON.stringify({url: location.href, composer: !!document.querySelector('[role=textbox]'), dialog: !!document.querySelector('[role=dialog]'), head: document.body.innerText.slice(0,150)})";
const r = await call('Runtime.evaluate', { expression: expr, returnByValue: true });
ws.close();
return JSON.stringify(r.result ? r.result.result.value : r);
