// 사용: node cdp_scenario.mjs <scenario.json> <outdir>
// 휴대폰(390xH, dpr2, 터치) 흉내로 열고, 배경에서 every_ms 마다 캡처하면서 단계(steps)를 실행한다.
// 단계: {wait:ms} {goto:url} {tap:css} {tapAt:[x,y]} {pinch:{css,scale}} {eval:js} {scroll:{css}} {until:{js,timeout}}
// 녹화용 표시: 누른 자리에 반투명 점(제품 화면 아님 — 녹화 도구가 넣음).
import { spawn } from 'node:child_process';
import fs from 'node:fs';
const [scenFile, outdir] = process.argv.slice(2);
const S = JSON.parse(fs.readFileSync(scenFile, 'utf8'));
fs.mkdirSync(outdir, { recursive: true });
const port = 9300 + Math.floor(Math.random() * 500);
const chrome = spawn('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  ['--headless=new', '--disable-gpu', `--remote-debugging-port=${port}`, `--user-data-dir=/tmp/dbw-cdp-chrome-${port}`, 'about:blank'],
  { stdio: 'ignore' });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let ws;
for (let i = 0; i < 50; i++) {
  try { const t = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
        const p = t.find((x) => x.type === 'page'); if (p) { ws = new WebSocket(p.webSocketDebuggerUrl); break; } } catch {}
  await sleep(200);
}
await new Promise((r) => ws.addEventListener('open', r));
let id = 0; const pend = new Map();
ws.addEventListener('message', (m) => { const d = JSON.parse(m.data); if (d.method === 'Runtime.exceptionThrown') console.log('EXC', JSON.stringify(d.params.exceptionDetails).slice(0, 400)); if (d.method === 'Runtime.consoleAPICalled' && d.params.type === 'error') console.log('CERR', JSON.stringify(d.params.args).slice(0, 300)); if (d.id && pend.has(d.id)) { pend.get(d.id)(d.result || d.error); pend.delete(d.id); } });
const send = (method, params = {}, to = 8000) => Promise.race([new Promise((r) => { const i = ++id; pend.set(i, r); ws.send(JSON.stringify({ id: i, method, params })); }), sleep(to).then(() => ({ timeout: method }))]);
const H = S.height || 844;
await send('Emulation.setDeviceMetricsOverride', { width: 390, height: H, deviceScaleFactor: 2, mobile: true });
await send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 });
if (S.reduce) await send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-reduced-motion', value: 'reduce' }] });
await send('Page.enable'); await send('Runtime.enable');
const ev = async (js) => { const r = await send('Runtime.evaluate', { expression: js, returnByValue: true, awaitPromise: true }); return r && r.result ? r.result.value : undefined; };
const dot = (x, y) => ev(`(()=>{const d=document.createElement('div');d.style.cssText='position:fixed;left:${x - 14}px;top:${y - 14}px;width:28px;height:28px;border-radius:50%;background:rgba(127,127,127,.45);border:2px solid rgba(255,255,255,.8);z-index:9999;pointer-events:none';document.body.appendChild(d);setTimeout(()=>d.remove(),700)})()`);
const center = (css) => ev(`(()=>{const e=document.querySelector(${JSON.stringify(css)});if(!e)return null;const r=e.getBoundingClientRect();if(r.top<60||r.bottom>${H - 60}||r.left<44||r.right>380){e.scrollIntoView({block:'center',inline:'center'});}const q=e.getBoundingClientRect();return [q.left+q.width/2,q.top+q.height/2]})()`);
const tapAt = async (x, y) => {
  await dot(x, y);
  await send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x, y }] });
  await sleep(60);
  await send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
};
let n = 0, capturing = true, loop = null;
const startLoop = () => { loop = (async () => {
  while (capturing) {
    const t0 = Date.now();
    const r = await send('Page.captureScreenshot', { format: 'jpeg', quality: 82, captureBeyondViewport: false });
    if (r && r.data) fs.writeFileSync(`${outdir}/f_${String(++n).padStart(4, '0')}.jpg`, Buffer.from(r.data, 'base64'));
    await sleep(Math.max(0, (S.every_ms || 250) - (Date.now() - t0)));
  }
})(); };
let lastPath = null;
for (const st of S.steps) { if (st.tap === '#rerun') lastPath = await ev('location.pathname'); console.log("step", JSON.stringify(st).slice(0,60), n);
  if (st.goto) { await send('Page.navigate', { url: st.goto }); await sleep(800); if (!loop) startLoop(); }
  else if (st.wait) await sleep(st.wait);
  else if (st.tap) { await sleep(150); const c = await center(st.tap); await sleep(250); const c2 = await center(st.tap); if (c2) await tapAt(c2[0], c2[1]); else console.log('no el', st.tap); }
  else if (st.tapAt) await tapAt(st.tapAt[0], st.tapAt[1]);
  else if (st.pinch) { const c = await center(st.pinch.css); if (c) { await dot(c[0], c[1]);
      await send('Input.synthesizePinchGesture', { x: c[0], y: c[1], scaleFactor: st.pinch.scale, relativeSpeed: 400, gestureSourceType: 'touch' }); } }
  else if (st.pinch2) { const c = await center(st.pinch2.css); if (c) { const [x, y] = c, d0 = st.pinch2.from || 60, d1 = st.pinch2.to || 160;
      await dot(x - d0 / 2, y); await dot(x + d0 / 2, y);
      await send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x: x - d0 / 2, y, id: 1 }, { x: x + d0 / 2, y, id: 2 }] });
      for (let k = 1; k <= 14; k++) { const d = d0 + (d1 - d0) * k / 14; await sleep(45);
        await send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [{ x: x - d / 2, y, id: 1 }, { x: x + d / 2, y, id: 2 }] }); }
      await send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] }); } }
  else if (st.tapIfSame) { const here = await ev('location.pathname'); if (here === lastPath) { console.log('retap'); const c = await center(st.tapIfSame); if (c) await tapAt(c[0], c[1]); } }
  else if (st.eval) console.log('eval', JSON.stringify(await ev(st.eval)));
  else if (st.scroll) await ev(`document.querySelector(${JSON.stringify(st.scroll.css)}).scrollIntoView({block:'${st.scroll.block || 'center'}'})`);
  else if (st.until) { const t0 = Date.now(); while (Date.now() - t0 < (st.until.timeout || 60000)) { if (await ev(st.until.js)) break; await sleep(300); } }
  else if (st.drag) { const c = await center(st.drag.css); if (c) { let [x, y] = c; await dot(x, y);
      await send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x, y }] });
      for (let k = 1; k <= 12; k++) { await sleep(40); await send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [{ x: x + st.drag.dx * k / 12, y }] }); }
      await send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] }); } }
}
capturing = false; if (loop) await loop;
console.log('frames', n);
ws.close(); chrome.kill();
