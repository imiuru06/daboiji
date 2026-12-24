/* dabwayo Studio /live — 실시간 작업 화면(EventSource 로 진행 이벤트를 그린다).
   1) 사람 개입: 끝난 자동 컷에서 조각·버린 구간·판단 줄을 눌러 KEEP/DROP 을 뒤집고, 경계를 끌어 고친 뒤 「다시 만들기」
      → POST /api/live/<job>/rerun(고친 shots) → 같은 계약으로 새 작업(/live/<새 id>)이 돈다.
   2) 원본↔결과 연결: render 중 지금 놓이는 조각의 원본 구간을 SRC 에 같은 색으로 칠하고 두 트랙을 잇는다.
   3) 휴대폰 타임라인: 처리 위치를 따라 자동 확대·가로 스크롤, 두 손가락(핀치)·ctrl+휠 확대, 좁은 조각은 색 막대.
   움직임은 transform·opacity 만, prefers-reduced-motion 이면 끈다. 색은 theme.css 토큰만. */
(function () {
const D = window.DBW, h = D.h, $ = function (i) { return document.getElementById(i); };
D.mountShell('실시간');
const ST = {queued:'대기', waiting:'GPU 대기', running:'진행 중', done:'완료', error:'실패', failed:'실패', cancelled:'취소됨', stale:'멈춤(갱신 없음)'};
// 사람이 읽는 이름(원 이름은 title 로 남김). 모르는 값은 그대로 보인다.
const KIND = {'edit.autocut': '자동 컷 편집', 'speech.tts': '음성 합성', 'caption.asr': '자막 만들기', 'gen.image': '그림 생성', 'gen.video': '영상 생성'};
const STG = {engine: '엔진 실행', probe: '원본 읽기', waveform: '파형', analyze: '분석', plan: '컷 계획', render: '렌더', report: '정리', caption: '자막', transcribe: '받아 적기', generate: '생성', upload: '그림 올림', gpu_wait: 'GPU 대기', load: '모델 불러오기', sample: '샘플링'};
const kindName = function (k) { return KIND[k] || k || ''; }, stgName = function (x) { return STG[x] || x || ''; };
const REDUCE = window.matchMedia && matchMedia('(prefers-reduced-motion: reduce)').matches;
const m = location.pathname.match(/^\/live\/([0-9a-f]{6,32})$/);

async function loadList() {
  try {
    const d = await (await fetch('/api/live/jobs')).json();
    if (!d.enabled) { $('jobs').innerHTML = '<div class="empty-state">미디어 API 주소가 설정되지 않음(DABWAYO_MEDIA_API)</div>'; return; }
    if (d.error) { $('count').textContent = '0'; $('jobs').innerHTML = '<div class="empty-state">' + h(d.error) + ' — 화면은 그대로, 작업 요청만 안 됩니다</div>'; return; }
    $('count').textContent = d.jobs.length;
    $('jobs').innerHTML = d.jobs.length ? d.jobs.map(function (j) {
      const p = +j.pct || 0, s = j.status || 'queued', human = j.requester === 'dabwayo-studio';
      return `<a class="jobrow" href="/live/${h(j.job_id)}">
      <span class="st st--${h(s)}">${h(ST[s] || s)}</span>
      <span><span class="k" title="${h(j.kind)}">${h(kindName(j.kind))}</span> <span class="sub">${h(j.engine || '')} · ${h(stgName(j.stage))}${human ? ' · 사람 수정' : ''}</span><br>
      <span class="sub">${h(String(j.updated_at || j.started_at || '').slice(5, 19).replace('T', ' '))} · ${h(j.job_id)}</span></span>
      <span class="p">${Math.round(p)}%</span>
      <div class="progress ${s === 'done' ? 'done' : (s === 'error' || s === 'stale') ? 'failed' : ''}"><i style="transform:scaleX(${p / 100})"></i></div></a>`;
    }).join('') : '<div class="empty-state">아직 작업 없음</div>';
  } catch (e) {}
}

// ── 구간 계산(초) — 고친 shots 는 [[s,e],…] 정렬·안 겹침 ─────────────────
const EPS = 0.02;
const norm = function (a) {
  const out = [];
  a.map(function (x) { return [+x[0], +x[1]]; }).filter(function (x) { return x[1] - x[0] > 0.05; })
    .sort(function (p, q) { return p[0] - q[0]; })
    .forEach(function (x) { const l = out[out.length - 1]; if (l && x[0] <= l[1] + EPS) l[1] = Math.max(l[1], x[1]); else out.push(x); });
  return out;
};
const minus = function (a, s, e) {
  const out = [];
  a.forEach(function (x) { if (x[1] <= s + EPS || x[0] >= e - EPS) { out.push(x.slice()); return; }
    if (x[0] < s - EPS) out.push([x[0], s]); if (x[1] > e + EPS) out.push([e, x[1]]); });
  return norm(out);
};
const covered = function (a, s, e) { return a.some(function (x) { return x[0] <= s + EPS && x[1] >= e - EPS; }); };
const diff = function (a, b) { let out = a.map(function (x) { return x.slice(); }); b.forEach(function (x) { out = minus(out, x[0], x[1]); }); return out; };
const total = function (a) { return a.reduce(function (t, x) { return t + x[1] - x[0]; }, 0); };

function jobPage(job) {
  $('listView').classList.add('hide'); $('jobView').classList.remove('hide'); $('jid').textContent = job;
  const api = '/api/live/' + job, file = function (rel) { return '/live-files/' + job + '/' + String(rel).split('/').map(encodeURIComponent).join('/'); };
  let stages = [], stage = '', done = false, logN = 0, aiN = 0, srcDur = 0, outDur = 0, peaks = [], peaksOut = [], caps = [], proxy = null, frames = 0, waveQ = false, outQ = false,
      plan = null, ghosted = false, srcPos = 0, outPos = 0, jobKind = '', clips = {}, lastCut = null, human = false, lastStep = '', loadExp = null, loadAi = null;
  const pctOf = function (t, d) { return d > 0 ? Math.max(0, Math.min(100, t / d * 100)) : 0; };
  const tc = function (s) { s = Math.max(0, +s || 0); const mm = Math.floor(s / 60), ss = (s % 60); return String(mm).padStart(2, '0') + ':' + ss.toFixed(1).padStart(4, '0'); };
  const status = function (s) { $('status').textContent = ST[s] || s; $('status').className = 'st st--' + s;
    $('bar').className = 'progress ' + (s === 'done' ? 'done' : (s === 'error' || s === 'stale') ? 'failed' : ''); $('vbadge').textContent = ST[s] || s; };
  const pct = function (p, eta) { if (p == null) return; $('fill').style.transform = 'scaleX(' + (p / 100) + ')'; $('pct').textContent = Math.round(p) + '%';
    $('eta').textContent = (eta != null && p < 100) ? '남음 ' + D.fmt(eta) : ''; };
  // 미리보기 표시: 자동 컷은 원본·결과 시각, 생성은 그 그림이 나온 샘플링 스텝(frame 이벤트 msg) — 없으면 숨김(빈 칸은 CSS 로 안 보임)
  const setKind = function (k) { if (k !== jobKind && k !== 'edit.autocut' && $('vtc').textContent === '00:00.0') $('vtc').textContent = '';
    jobKind = k; $('kind').textContent = kindName(k); $('kind').title = k; };
  const drawSteps = function () { $('steps').innerHTML = stages.map(function (s, i) { return `<span class="${i === stages.length - 1 && !done ? 'now' : 'past'}" title="${h(s)}">${h(stgName(s))}</span>`; }).join(''); };
  const log = function (ev) { const l = $('log'), x = document.createElement('div');
    x.textContent = String(ev.at || '').slice(11, 19) + '  ' + (ev.type === 'log' ? '' : '[' + ev.type + (ev.stage ? ' ' + ev.stage : '') + '] ') + (ev.msg || '');
    l.appendChild(x); if (++logN > 400) l.removeChild(l.firstChild); l.scrollTop = l.scrollHeight; };

  // ── 3) 확대·스크롤: 두 타임라인이 같은 배율, 처리 위치를 따라간다 ─────────────
  let z = 1, follow = true, userZoomed = false;
  const ZMIN = 1, ZMAX = 24;
  const LW = {};
  const measure = function () { LW.srcLane = $('srcLane').clientWidth; LW.v1 = $('v1').clientWidth; };
  const NICE = [0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600];
  const ruler = function (el, d, w) { if (!(d > 0)) { el.innerHTML = ''; return; }
    const want = d / Math.max(2, Math.floor((w || 320) / 64)), step = NICE.find(function (x) { return x >= want; }) || 600;
    let html = ''; for (let t = 0; t < d - step * 0.3; t += step) html += `<span style="left:${pctOf(t, d).toFixed(3)}%">${tc(t).slice(0, step < 1 ? 7 : 5)}</span>`;
    el.innerHTML = html; };
  const rulers = function () { ruler($('srcRuler'), srcDur, LW.srcLane); ruler($('outRuler'), outDur, LW.v1); };
  const setZoom = function (nz, anchor) {          // anchor = {el: 스크롤 상자, x: 화면 x} — 그 자리의 시각을 고정
    nz = Math.max(ZMIN, Math.min(ZMAX, nz)); if (Math.abs(nz - z) < 1e-3) return;
    const keep = [];
    ['srcScroll', 'outScroll'].forEach(function (id) { const sc = $(id), r = sc.getBoundingClientRect();
      const ax = anchor && anchor.el === sc ? anchor.x - r.left : sc.clientWidth / 2;
      keep.push([sc, ax, (sc.scrollLeft + ax - 40) / Math.max(1, sc.scrollWidth - 40)]); });
    z = nz; document.getElementById('tlbox').style.setProperty('--z', z.toFixed(3));
    $('zLabel').textContent = (z < 10 ? z.toFixed(1).replace(/\.0$/, '') : Math.round(z)) + '×';
    measure();
    keep.forEach(function (k) { k[0].scrollLeft = Math.max(0, k[2] * (k[0].scrollWidth - 40) + 40 - k[1]); });
    rulers(); bars(); heads(); drawEdit(); linkQ(); miniQ();
  };
  const reveal = function (sc, laneW, frac, wfrac) {   // 처리 위치(frac~frac+wfrac)가 상자 안에 보이게
    if (z <= 1.01) return;
    const x0 = 40 + frac * laneW, x1 = x0 + (wfrac || 0) * laneW, vw = sc.clientWidth;
    if (x0 < sc.scrollLeft + 48 || x1 > sc.scrollLeft + vw - 24) {
      const to = Math.max(0, Math.min(sc.scrollWidth - vw, x0 - Math.min(vw * 0.3, Math.max(48, (vw - (x1 - x0)) / 2))));
      sc.scrollTo({left: to, behavior: REDUCE ? 'auto' : 'smooth'});
    }
  };
  const userTook = function () { if (!done) { follow = false; $('follow').classList.remove('hide'); } userZoomed = true; };
  $('zIn').onclick = function () { userTook(); setZoom(z * 1.6); };
  $('zOut').onclick = function () { userTook(); setZoom(z / 1.6); };
  $('zFit').onclick = function () { userTook(); setZoom(1); };
  $('follow').onclick = function () { follow = true; $('follow').classList.add('hide'); heads(true); };
  // 두 손가락 핀치 = 확대(한 손가락 가로 스크롤은 브라우저 그대로) + 트랙패드 핀치(ctrl+휠)
  ['srcScroll', 'outScroll'].forEach(function (id) {
    const sc = $(id); let d0 = 0, z0 = 1;
    const dist = function (ts) { return Math.hypot(ts[0].clientX - ts[1].clientX, ts[0].clientY - ts[1].clientY); };
    sc.addEventListener('touchstart', function (e) { if (e.touches.length === 2) { d0 = dist(e.touches); z0 = z; userTook(); } }, {passive: true});
    sc.addEventListener('touchmove', function (e) { if (e.touches.length !== 2 || !d0) return; e.preventDefault();
      setZoom(z0 * dist(e.touches) / d0, {el: sc, x: (e.touches[0].clientX + e.touches[1].clientX) / 2}); }, {passive: false});
    sc.addEventListener('touchend', function (e) { if (e.touches.length < 2) d0 = 0; }, {passive: true});
    sc.addEventListener('wheel', function (e) { if (!e.ctrlKey) return; e.preventDefault(); userTook(); setZoom(z * Math.exp(-e.deltaY / 200), {el: sc, x: e.clientX}); }, {passive: false});
    sc.addEventListener('scroll', function () { linkQ(); miniQ(); }, {passive: true});
  });
  // 미니맵: 확대했을 때만 — 전체 길이 위 남긴 조각과 지금 보이는 범위. 누르거나 끌면 그 자리로
  const MINI = [['srcScroll', 'srcMini', function (k) { return [k.s, k.e, srcDur]; }], ['outScroll', 'outMini', function (k) { return [k.a, k.b, outDur]; }]];
  let miniPend = false;
  const miniQ = function () { if (!miniPend) { miniPend = true; requestAnimationFrame(drawMini); } };
  const drawMini = function () { miniPend = false;
    MINI.forEach(function (m) { const sc = $(m[0]), mm = $(m[1]), laneW = sc.scrollWidth - 40, on = z > 1.01 && laneW > sc.clientWidth - 40 + 2;
      mm.classList.toggle('hide', !on); if (!on) return;
      if (plan && ghosted && +mm.dataset.n !== plan.length) { mm.dataset.n = plan.length;   // 보이는 미니맵마다 따로 — 숨은 동안은 안 그린 것으로
        mm.querySelectorAll('b').forEach(function (b) { b.remove(); });
        plan.forEach(function (k) { const r = m[2](k); if (r[0] == null || !r[2]) return; const b = document.createElement('b');
          b.style.left = pctOf(r[0], r[2]) + '%'; b.style.width = Math.max(0.3, pctOf(r[1] - r[0], r[2])) + '%'; mm.insertBefore(b, mm.firstChild); }); }
      const v = mm.querySelector('i'), f0 = Math.max(0, sc.scrollLeft / laneW), fw = Math.min(1, (sc.clientWidth - 40) / laneW);
      v.style.left = (f0 * 100).toFixed(2) + '%'; v.style.width = (fw * 100).toFixed(2) + '%'; }); };
  MINI.forEach(function (m) { const mm = $(m[1]), sc = $(m[0]);
    const go = function (e) { const r = mm.getBoundingClientRect(), f = Math.max(0, Math.min(1, (e.clientX - r.left) / r.width)), laneW = sc.scrollWidth - 40;
      sc.scrollLeft = Math.max(0, f * laneW - (sc.clientWidth - 40) / 2); };
    mm.addEventListener('pointerdown', function (e) { userTook(); mm.setPointerCapture(e.pointerId); go(e); });
    mm.addEventListener('pointermove', function (e) { if (mm.hasPointerCapture(e.pointerId)) go(e); }); });
  // 좁은 조각(24px 미만)은 썸네일 대신 색 막대
  const bars = function () { if (!outDur || !LW.v1) return;
    $('v1').querySelectorAll('.tl-clip').forEach(function (c) { c.classList.toggle('bar', (+c.dataset.dur / outDur) * LW.v1 < 24); }); };
  // 처리 시작(render, 계획 확정) 때 한 번: 좁은 화면이면 계획 조각 중앙값이 56px 이상 되게 자동 확대
  const autoZoom = function () { if (userZoomed || !plan || !plan.length || !outDur) return; measure();
    const ds = plan.map(function (x) { return x.e - x.s; }).sort(function (a, b) { return a - b; }), med = ds[ds.length >> 1];
    const px = med / outDur * LW.v1; if (px < 56) setZoom(Math.min(12, 56 / px)); };

  // ── 2) 지금 조각의 원본 구간 ↔ 결과 자리 잇기 ─────────────────────────
  let pair = null;           // {s,e,a,b} 원본 s~e ↔ 결과 a~b
  const showPair = function (p) { pair = p; const el = $('pairSrc');
    if (!p || !srcDur) { el.classList.add('hide'); $('v1').querySelectorAll('.pairon').forEach(function (c) { c.classList.remove('pairon'); }); linkQ(); return; }
    el.classList.remove('hide'); el.style.left = pctOf(p.s, srcDur) + '%'; el.style.width = Math.max(0.3, pctOf(p.e - p.s, srcDur)) + '%';
    $('v1').querySelectorAll('.tl-clip,.tl-ghost').forEach(function (c) { c.classList.toggle('pairon', p.i != null && +c.dataset.i === p.i); });
    linkQ(); };
  let linkW = false;
  const linkQ = function () { if (!linkW) { linkW = true; requestAnimationFrame(drawLink); } };
  const drawLink = function () { linkW = false; const svg = $('link'), box = $('tlbox').getBoundingClientRect();
    if (!pair || !srcDur || !outDur || pair.a == null) { svg.innerHTML = ''; return; }
    const sl = $('srcLane').getBoundingClientRect(), vl = $('v1').getBoundingClientRect();
    const ss = $('srcScroll').getBoundingClientRect(), os = $('outScroll').getBoundingClientRect();
    const clip = function (x, r) { return Math.max(r.left + 40, Math.min(r.right, x)) - box.left; };
    const x1 = clip(sl.left + pair.s / srcDur * sl.width, ss), x2 = clip(sl.left + pair.e / srcDur * sl.width, ss);
    const x3 = clip(vl.left + pair.b / outDur * vl.width, os), x4 = clip(vl.left + pair.a / outDur * vl.width, os);
    const y1 = sl.bottom - box.top, y2 = vl.top - box.top;
    svg.setAttribute('viewBox', '0 0 ' + box.width.toFixed(0) + ' ' + box.height.toFixed(0));
    svg.innerHTML = `<path class="band" d="M${x1.toFixed(1)} ${y1.toFixed(1)}L${x2.toFixed(1)} ${y1.toFixed(1)}L${x3.toFixed(1)} ${y2.toFixed(1)}L${x4.toFixed(1)} ${y2.toFixed(1)}Z"/>` +
      `<path class="edge" d="M${x1.toFixed(1)} ${y1.toFixed(1)}L${x4.toFixed(1)} ${y2.toFixed(1)}M${x2.toFixed(1)} ${y1.toFixed(1)}L${x3.toFixed(1)} ${y2.toFixed(1)}"/>`; };

  // 재생 헤드는 transform 으로만(레이아웃 없이)
  const head = function (el, lane, frac) { if (!LW[lane]) measure(); el.style.transform = 'translateX(' + (Math.max(0, Math.min(1, frac)) * LW[lane]).toFixed(1) + 'px)'; };
  const heads = function (force) {
    if (srcDur) { head($('srcHead'), 'srcLane', srcPos / srcDur); $('srcScan').style.transform = 'scaleX(' + Math.min(1, stage === 'render' || done ? 1 : srcPos / srcDur) + ')'; }
    if (outDur) head($('outHead'), 'v1', outPos / outDur);
    if (!(follow || force) || done) return;
    if (stage === 'render' && pair && outDur) { reveal($('outScroll'), LW.v1, pair.a / outDur, (pair.b - pair.a) / outDur); reveal($('srcScroll'), LW.srcLane, pair.s / srcDur, (pair.e - pair.s) / srcDur); }
    else if (srcDur) reveal($('srcScroll'), LW.srcLane, srcPos / srcDur, 0);
  };
  window.addEventListener('resize', function () { measure(); rulers(); bars(); heads(); drawEdit(); linkQ(); miniQ(); });

  const DL = {keep: '남김', drop: '버림', tool: '실행'};
  const tally = {keep: 0, drop: 0};
  const ai = function (cls, who, text, at, rng, s, e, edited) { const box = $('ai'); if (!aiN) box.innerHTML = ''; const x = document.createElement('div'); x.className = 'ai-step ' + cls;
    x.innerHTML = `<span class="t">${h(String(at || '').slice(11, 19))}</span><span class="d">${h(DL[cls] || '·')}</span>` +
      `<span><span class="who">${h(who)}</span>${rng ? ` <span class="who rng">${h(rng)}</span>` : ''}<br><span class="why">${h(text)}</span></span>`;
    if ((cls === 'keep' || cls === 'drop') && s != null && e != null) { x.dataset.s = s; x.dataset.e = e; x.dataset.d = cls; x.classList.add('pick'); }
    if (edited) x.classList.add('human');
    box.appendChild(x); if (++aiN > 300) box.removeChild(box.firstChild); box.scrollTop = box.scrollHeight; if (cls in tally) tally[cls]++;
    $('aiN').textContent = (tally.keep || tally.drop) ? '남김 ' + tally.keep + ' · 버림 ' + tally.drop : aiN; return x; };
  const frame = function (rel, strip) { const v = $('viewer'), im = document.createElement('img'); im.src = file(rel);
    im.onload = function () { requestAnimationFrame(function () { im.classList.add('show'); }); const old = v.querySelectorAll('img'); if (old.length > 2) old[0].remove(); }; v.appendChild(im);
    if (strip === false) return; const s = document.createElement('img'); s.src = file(rel); s.loading = 'lazy'; $('strip').appendChild(s); $('strip').scrollLeft = 1e9; $('frameNote').textContent = ++frames; };
  // 구간 피크 → 막대 경로(가로 1000). at(p) 가 null 이면 그 피크는 그리지 않는다(버린 구간)
  const wavePath = function (list, dur, at) { const W = 1000; let d = '';
    list.forEach(function (p) { const t = at ? at(p) : p.t; if (t == null) return; const x = pctOf(t, dur) * W / 100, w = Math.max(1, pctOf(p.dt, dur) * W / 100), y = Math.max(1, p.v * 46);
      d += `M${x.toFixed(1)} ${(50 - y).toFixed(1)}h${w.toFixed(1)}v${(2 * y).toFixed(1)}h${(-w).toFixed(1)}z`; });
    return d; };
  const drawWave = function () { waveQ = false; if (!srcDur || !peaks.length) return;
    $('wave').innerHTML = `<path class="wave" d="${wavePath(peaks, srcDur)}"/>`; outLater(); };
  // A1: 처리 전(원본 피크를 계획대로 결과 시간축에 옮김, 윤곽) 위에 결과 파일의 실제 파형(채움)
  // T1 자막 → 결과 재생기 자막 트랙(WebVTT, 화면에서 만듦 — 서버 파일 없음)
  const vtt = function (t) { const p = function (n, w) { return String(n).padStart(w, '0'); }, ms = Math.max(0, Math.round(t * 1000));   // 정수 ms 로 먼저 — 59.9996 → 1:00.000
    return p(Math.floor(ms / 3600000), 2) + ':' + p(Math.floor(ms / 60000) % 60, 2) + ':' + p(Math.floor(ms / 1000) % 60, 2) + '.' + p(ms % 1000, 3); };
  const subtitles = function () { const v = $('result').querySelector('video'); if (!v || !caps.length) return;
    const body = 'WEBVTT\n\n' + caps.map(function (c) { return vtt(c.s) + ' --> ' + vtt(c.e) + '\n' + String(c.text).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/-->/g, '→').replace(/\s*[\r\n]+\s*/g, ' '); }).join('\n\n') + '\n';
    const tr = document.createElement('track'); tr.kind = 'subtitles'; tr.label = '자막'; tr.srclang = 'ko'; tr.default = true;
    tr.src = URL.createObjectURL(new Blob([body], {type: 'text/vtt'})); v.appendChild(tr); };
  // 샷 번호 칸: 많으면(12개 넘게) 한 줄 요약으로 접는다 — 누르면 펼침. 사람이 한 번 고르면 그대로 둔다
  let sbOpen = null, sbList = [];
  const sbSum = function (list) { sbList = list; const n = list.length, d = list.filter(function (x) { return x.status === '완료'; }).length,
      run = list.find(function (x) { return x.status === '자르는 중'; }), b = $('sbSum'), fold = n > 12 && !(sbOpen === true);
    b.classList.toggle('hide', n <= 12); $('shotBoard').classList.toggle('hide', fold && n > 12);
    b.setAttribute('aria-expanded', String(!fold));
    b.textContent = '샷 ' + n + '개 · 완료 ' + d + (run ? ' · 자르는 중 #' + (run.i + 1) : '') + (fold ? '  — 모두 보기' : '  — 접기'); };
  $('sbSum').onclick = function () { sbOpen = $('sbSum').getAttribute('aria-expanded') !== 'true'; sbSum(sbList); };
  // 타임라인·미리보기는 쓰는 작업만(자동 컷, 또는 timeline·frame 이벤트가 온 작업). TTS 처럼 진행을 못 내는 엔진은 단계 경과 시간
  let hasTL = false, evT = Date.now(), stageT = 0, etaTick = false;   // etaTick = 상단 글을 경과 타이머가 썼음(다음 이벤트에 지움)
  const layout = function () { const cut = jobKind === 'edit.autocut';
    $('secTL').classList.toggle('hide', !cut && !hasTL); $('secPreview').classList.toggle('hide', !cut && !frames); };
  const quiet = setInterval(function () { if (done) { clearInterval(quiet); return; }
    if (stage && stageT && Date.now() - evT > 3000) { const n = Math.round((Date.now() - stageT) / 1000);   // 기록 없는 동안 단계 경과
      etaTick = true; $('eta').textContent = stage === 'load' ? '모델 불러오는 중 ' + n + '초째' + (loadExp ? ' · 예상 ' + D.fmt(loadExp) : '') : stgName(stage) + ' ' + n + '초째'; } }, 1000);
  // 완료 뒤 원본/결과 A/B — 같은 순간끼리(계획의 조각 a↔s). 원본은 실행기가 만든 저해상 사본(proxy 이벤트)
  let abMode = 'out';        // 지금 재생기가 보이는 쪽 — 결과 시간축 이동(seek)은 원본일 때 원본 시각으로 바꿔 간다
  const outToSrc = function (t) { if (!plan) return null; const k = plan.find(function (x) { return x.a != null && t >= x.a && t < x.b; });
    if (k) return k.s + (t - k.a); const last = plan.filter(function (x) { return x.a != null; }).pop(); return last && t >= last.b ? last.e : null; };
  const srcToOut = function (t) { if (!plan) return 0; const k = plan.find(function (x) { return x.a != null && t >= x.s && t < x.e; });
    if (k) return k.a + (t - k.s); const nx = plan.find(function (x) { return x.a != null && x.s > t; }); return nx ? nx.a : outDur; };
  const abSwitch = function () { const v = $('result').querySelector('video'); if (!v || !proxy || !plan) return;
    const bar = document.createElement('div'); bar.className = 'ab'; bar.setAttribute('role', 'group'); bar.setAttribute('aria-label', '원본과 결과 비교');
    bar.innerHTML = '<button class="btn btn--ghost btn--sm" data-ab="out" aria-pressed="true">결과</button><button class="btn btn--ghost btn--sm" data-ab="src" aria-pressed="false">원본</button><span class="mono faint" id="abNote" aria-live="polite"></span>';
    $('result').insertBefore(bar, v); const srcs = {out: v.currentSrc || v.src, src: file(proxy)};
    let gen = 0, pend = null, trackMode = null;     // pend = 불러오는 중인 목표 {t, playing} — 빨리 두 번 눌러도 마지막 것만
    bar.addEventListener('click', function (e) { const b = e.target.closest('button'); if (!b || b.dataset.ab === abMode) return;
      const t = pend ? pend.t : v.currentTime, playing = pend ? pend.playing : !v.paused, to = b.dataset.ab;
      const at = to === 'src' ? outToSrc(t) : srcToOut(t), my = ++gen;
      abMode = to; pend = {t: Math.max(0, at || 0), playing: playing};
      bar.querySelectorAll('button').forEach(function (x) { x.setAttribute('aria-pressed', String(x.dataset.ab === abMode)); });
      $('abNote').textContent = to === 'src' ? '원본 ' + tc(pend.t) : '';
      [].forEach.call(v.textTracks || [], function (tr) {   // 자막은 결과 시간축 — 원본일 땐 끄고, 돌아오면 사람이 두었던 상태로
        if (to === 'src') { if (trackMode == null) trackMode = tr.mode; tr.mode = 'disabled'; } else if (trackMode != null) { tr.mode = trackMode; } });
      if (to === 'out') trackMode = null;
      v.src = srcs[to]; v.addEventListener('loadedmetadata', function () { if (my !== gen) return; const p = pend; pend = null;
        try { v.currentTime = p.t; } catch (_) {} if (p.playing) v.play().catch(function () {}); }, {once: true}); }); };
  const outLater = function () { if (!outQ) { outQ = true; requestAnimationFrame(drawOut); } };
  // 결과 파형이 온 작업만(옛 작업 A1 은 그대로). 피크는 가운데 시각이 든 조각으로 옮긴다
  const drawOut = function () { outQ = false; if (!outDur || !peaksOut.length) return; $('a1').classList.add('a1');
    let html = `<path class="wave" d="${wavePath(peaksOut, outDur)}"/>`;
    if (plan && ghosted && peaks.length) html += `<path class="wave-before" d="${wavePath(peaks, outDur, function (p) { const m = p.t + p.dt / 2;
      const x = plan.find(function (k) { return m >= k.s && m < k.e; }); return x && x.a != null ? x.a + (p.t - x.s) : null; })}"/>`;
    $('waveOut').innerHTML = html; };
  const mark = function (lane, cls, s, e, title) { const el = document.createElement('div'); el.className = cls; el.style.left = pctOf(s, srcDur) + '%';
    if (e != null) { el.style.width = Math.max(0.3, pctOf(e - s, srcDur)) + '%'; el.dataset.s = s; el.dataset.e = e; } if (title) el.title = title; $(lane).appendChild(el); return el; };
  // 클립이 원본 자리에서 출발해 결과 자리로 당겨 붙는다(ripple)
  const place = function (ev) { const lane = $('v1'), v = document.createElement('div'); v.className = 'tl-clip'; v.id = 'clip' + ev.i;
    v.dataset.i = ev.i; v.dataset.dur = ev.dur; v.dataset.s = ev.src_s; v.dataset.e = ev.src_e; v.dataset.a = ev.out_at;
    v.style.left = pctOf(ev.out_at, outDur) + '%'; v.style.width = Math.max(0.5, pctOf(ev.dur, outDur)) + '%';
    v.innerHTML = ev.thumb ? `<img src="${h(file(ev.thumb))}" alt="">` : ''; v.title = `#${ev.i + 1} 원본 ${tc(ev.src_s)}–${tc(ev.src_e)}`; lane.appendChild(v);
    clips[ev.i] = {i: ev.i, s: +ev.src_s, e: +ev.src_e, a: +ev.out_at, b: +ev.out_at + +ev.dur};
    const a = document.createElement('div'); a.className = 'tl-clip audio'; a.style.left = v.style.left; a.style.width = v.style.width; $('a1').appendChild(a);
    mark('srcLane', 'tl-take', ev.src_s, ev.src_e);
    if (!LW.v1) measure(); bars();
    if (!REDUCE && srcDur && v.animate) { const sl = $('srcLane').getBoundingClientRect(), vl = lane.getBoundingClientRect();
      const dx = (sl.left + ev.src_s / srcDur * sl.width) - (vl.left + ev.out_at / outDur * vl.width);
      const k = [{transform: `translateX(${dx.toFixed(1)}px)`, opacity: 0.35}, {transform: 'none', opacity: 1}], o = {duration: 520, easing: 'cubic-bezier(.16,1,.3,1)'};
      v.animate(k, o); a.animate(k, o); }
    const g = $('ghost' + ev.i); if (g) g.remove(); if (ev.thumb) frame(ev.thumb, false);
    if (pair && pair.i === ev.i) v.classList.add('pairon');
    $('tlNote').textContent = lane.querySelectorAll('.tl-clip').length + (plan ? ' / ' + plan.length : '') + ' 조각'; };
  // plan: 계획 샷을 결과 트랙에 흐린 윤곽으로 먼저 놓는다
  const ghosts = function () { if (ghosted || !plan || !outDur) return; ghosted = true; let at = 0;
    plan.forEach(function (x) { const g = document.createElement('div'); g.className = 'tl-ghost'; g.id = 'ghost' + x.i; g.dataset.i = x.i;
      g.style.left = pctOf(at, outDur) + '%'; g.style.width = Math.max(0.5, pctOf(x.e - x.s, outDur)) + '%'; x.a = at; x.b = at + (x.e - x.s);
      $('v1').appendChild(g); at += x.e - x.s; });
    $('tlNote').textContent = '0 / ' + plan.length + ' 조각'; outLater(); miniQ(); };
  // render 중: 결과 위치 → 지금 조각(계획 k) → 원본 헤드도 그 조각 안 같은 자리로
  const renderAt = function (t) { if (!plan) return;
    const k = plan.find(function (x) { return x.a != null && t >= x.a && t < x.b; }) || (t >= outDur - 0.05 ? plan[plan.length - 1] : null);
    $('v1').querySelectorAll('.tl-ghost').forEach(function (g) { g.classList.toggle('on', k != null && +g.dataset.i === k.i); });
    if (!k) return;
    if (!pair || pair.i !== k.i) showPair({i: k.i, s: k.s, e: k.e, a: k.a, b: k.b});
    srcPos = Math.min(k.e, k.s + (t - k.a)); };
  const notify = function (msg) { try { if (navigator.vibrate) navigator.vibrate(200); if (window.Notification && Notification.permission === 'granted') new Notification('다봐요 작업', {body: msg}); } catch (e) {} };

  // ── 1) 사람 개입: 끝난 자동 컷을 고쳐 다시 만들기 ────────────────────────
  let orig = null, segs = null, sel = null;   // sel = {kind:'seg', k} | {kind:'gap', s, e}
  const editable = function () { return done && jobKind === 'edit.autocut' && plan && plan.length && srcDur > 0; };
  const enableEdit = function () { if (!editable()) return;
    orig = norm(plan.map(function (x) { return [x.s, x.e]; })); segs = orig.map(function (x) { return x.slice(); });
    $('editbar').classList.remove('hide'); $('aiHint').classList.remove('hide'); $('tlbox').classList.add('editing'); refresh(); };
  const segAt = function (t) { return segs.findIndex(function (x) { return t >= x[0] - EPS && t <= x[1] + EPS; }); };
  const refresh = function () { if (!segs) return; drawEdit();
    const add = diff(segs, orig), del = diff(orig, segs), n = add.length + del.length, len = total(segs);
    $('editSum').textContent = (n ? '고침 ' + n + '곳 · ' : '') + '결과 ' + tc(len) + (n ? '  (전 ' + tc(total(orig)) + ')' : '');
    $('undoAll').disabled = !n; $('rerun').disabled = !n || !segs.length;
    document.querySelectorAll('#ai .ai-step.pick').forEach(function (r) { const s = +r.dataset.s, e = +r.dataset.e, now = covered(segs, s, e) ? 'keep' : 'drop';
      r.classList.toggle('flip', now !== r.dataset.d); r.querySelector('.d').textContent = DL[now]; r.classList.toggle('keep', now === 'keep'); r.classList.toggle('drop', now === 'drop'); });
    let txt = '조각이나 버린 구간, 판단 줄을 눌러 고친다', act = null;
    if (sel && sel.kind === 'seg' && segs[sel.k]) { const x = segs[sel.k]; txt = `남김 ${tc(x[0])}–${tc(x[1])} · ${(x[1] - x[0]).toFixed(1)}초 — 양 끝 손잡이를 끌어 경계 조정`; act = '빼기'; }
    else if (sel && sel.kind === 'gap') { txt = `버림 ${tc(sel.s)}–${tc(sel.e)} · ${(sel.e - sel.s).toFixed(1)}초`; act = '되살리기'; }
    $('selInfo').textContent = txt; $('selAct').textContent = act || '빼기'; $('selAct').disabled = !act; };
  // SRC 위 편집 층: 남길 구간(밑줄), 되살린 곳(초록), 뺀 곳(빨강), 고른 구간 손잡이
  const drawEdit = function () { const box = $('srcEdit'); if (!segs || !srcDur) { box.innerHTML = ''; return; }
    if (!box.firstChild) box.innerHTML = '<div class="ed-layers"></div><div class="ed-grips"></div>';
    const seg = function (cls, x, extra) { return `<div class="${cls}" style="left:${pctOf(x[0], srcDur)}%;width:${Math.max(0.3, pctOf(x[1] - x[0], srcDur))}%"${extra || ''}></div>`; };
    let html = segs.map(function (x) { return seg('ed-keep', x); }).join('') + diff(segs, orig).map(function (x) { return seg('ed-add', x); }).join('') +
      diff(orig, segs).map(function (x) { return seg('ed-del', x); }).join('');
    let grips = '';
    if (sel && sel.kind === 'seg' && segs[sel.k]) { const x = segs[sel.k];
      html += seg('ed-sel', x) + '';
      grips = `<div class="ed-grip" data-g="0" style="left:${pctOf(x[0], srcDur)}%" role="slider" aria-label="시작 경계" tabindex="0"></div>` +
        `<div class="ed-grip" data-g="1" style="left:${pctOf(x[1], srcDur)}%" role="slider" aria-label="끝 경계" tabindex="0"></div>`; }
    else if (sel && sel.kind === 'gap') html += seg('ed-sel gap', [sel.s, sel.e]);
    box.firstChild.innerHTML = html;
    if (drag) { const x = segs[drag.k]; if (x) box.lastChild.querySelectorAll('.ed-grip').forEach(function (g) { g.style.left = pctOf(x[+g.dataset.g], srcDur) + '%'; }); }
    else box.lastChild.innerHTML = grips; };
  const pickSeg = function (k) { sel = k < 0 ? null : {kind: 'seg', k: k}; const x = segs[k];
    if (x) { const c = Object.values(clips).find(function (c) { return Math.abs(c.s - x[0]) < 0.05 && Math.abs(c.e - x[1]) < 0.05; });
      showPair(c ? c : {s: x[0], e: x[1]}); if (c) { reveal($('outScroll'), LW.v1, c.a / outDur, (c.b - c.a) / outDur); seek(c.a); } reveal($('srcScroll'), LW.srcLane, x[0] / srcDur, (x[1] - x[0]) / srcDur); }
    else showPair(null);
    refresh(); };
  const pickGap = function (s, e) { sel = {kind: 'gap', s: s, e: e}; showPair(null); reveal($('srcScroll'), LW.srcLane, s / srcDur, (e - s) / srcDur); refresh(); };
  const seek = function (t) { const v = document.querySelector('#result video'); if (!v || !isFinite(t)) return; if (abMode === 'src') { const x = outToSrc(t); if (x == null) return; t = x; }
    try { v.currentTime = t + 0.01; } catch (e) {} };
  $('t1').addEventListener('click', function (e) { const c = e.target.closest('.tl-cap'); if (c) seek(+c.dataset.s); });
  // 원본 트랙 누르기: 남긴 구간이면 고르고, 버린 구간이면 그 틈을 고른다
  const laneT = function (e, lane) { const r = $(lane).getBoundingClientRect(); return (e.clientX - r.left) / r.width; };
  $('srcLane').addEventListener('click', function (e) { if (!segs || e.target.classList.contains('ed-grip') || Date.now() - dragEnd < 400) return;
    const t = laneT(e, 'srcLane') * srcDur, k = segAt(t);
    if (k >= 0) return pickSeg(k);
    let s = 0, en = srcDur; segs.forEach(function (x) { if (x[1] <= t) s = Math.max(s, x[1]); if (x[0] >= t) en = Math.min(en, x[0]); });
    pickGap(s, en); });
  $('v1').addEventListener('click', function (e) { const c = e.target.closest('.tl-clip'); if (!c) return;
    const k = segs ? segAt((+c.dataset.s + +c.dataset.e) / 2) : -1;
    if (segs && k >= 0) return pickSeg(k);
    const p = clips[+c.dataset.i]; if (p) { showPair(p); seek(p.a); } });
  $('ai').addEventListener('click', function (e) { const r = e.target.closest('.ai-step.pick'); if (!r || !segs) return;
    const s = +r.dataset.s, en = +r.dataset.e;
    segs = covered(segs, s, en) ? minus(segs, s, en) : norm(segs.concat([[s, en]]));
    const k = segAt((s + en) / 2); if (k >= 0) pickSeg(k); else pickGap(s, en);
    if (!REDUCE && r.animate) r.animate([{opacity: 0.4}, {opacity: 1}], {duration: 220}); });
  $('selAct').onclick = function () { if (!sel) return;
    if (sel.kind === 'seg') { const x = segs[sel.k]; segs = minus(segs, x[0], x[1]); pickGap(x[0], x[1]); }
    else { segs = norm(segs.concat([[sel.s, sel.e]])); pickSeg(segAt((sel.s + sel.e) / 2)); } };
  $('undoAll').onclick = function () { segs = orig.map(function (x) { return x.slice(); }); sel = null; showPair(null); refresh(); };
  // 경계 끌기: 손잡이를 잡고 좌우로(0.05초 단위, 옆 구간·원본 끝을 못 넘음)
  let drag = null, dragEnd = 0;
  const bounds = function (k, g) { const x = segs[k];   // 끌 수 있는 범위: 옆 구간·원본 끝을 못 넘고 최소 0.2초
    return g ? [x[0] + 0.2, k < segs.length - 1 ? segs[k + 1][0] - 0.05 : srcDur] : [k > 0 ? segs[k - 1][1] + 0.05 : 0, x[1] - 0.2]; };
  $('srcEdit').addEventListener('pointerdown', function (e) { const g = e.target.closest('.ed-grip'); if (!g || !sel || sel.kind !== 'seg') return;
    e.preventDefault(); e.stopPropagation(); try { g.setPointerCapture(e.pointerId); } catch (_) {}
    drag = {g: +g.dataset.g, k: sel.k, id: e.pointerId}; g.classList.add('on'); });
  document.addEventListener('pointermove', function (e) { if (!drag || e.pointerId !== drag.id) return; const x = segs[drag.k];
    if (!x) return endDrag(); const b = bounds(drag.k, drag.g); if (b[0] > b[1]) return;
    x[drag.g] = Math.max(b[0], Math.min(b[1], Math.round(laneT(e, 'srcLane') * srcDur / 0.05) * 0.05)); $('vtc').textContent = tc(x[drag.g]);
    if (!drag.q) { drag.q = true; requestAnimationFrame(function () { if (drag) { drag.q = false; drawEdit(); } }); } });
  const endDrag = function (e) { if (!drag || (e && e.pointerId != null && e.pointerId !== drag.id)) return; drag = null; dragEnd = Date.now(); refresh();
    if (sel && segs[sel.k]) showPair({s: segs[sel.k][0], e: segs[sel.k][1]}); };
  document.addEventListener('pointerup', endDrag); document.addEventListener('pointercancel', endDrag);
  $('srcEdit').addEventListener('lostpointercapture', endDrag);
  $('srcEdit').addEventListener('keydown', function (e) { const g = e.target.closest('.ed-grip'); if (!g || !sel || sel.kind !== 'seg') return;
    const d = e.key === 'ArrowLeft' ? -0.1 : e.key === 'ArrowRight' ? 0.1 : 0; if (!d) return; e.preventDefault();
    const x = segs[sel.k], i = +g.dataset.g, b = bounds(sel.k, i); if (b[0] > b[1]) return; x[i] = Math.max(b[0], Math.min(b[1], x[i] + d));
    refresh(); const ng = $('srcEdit').querySelector('.ed-grip[data-g="' + i + '"]'); if (ng) ng.focus(); });
  $('rerun').onclick = function () { const b = $('rerun'); b.disabled = true; b.textContent = '보내는 중';
    fetch(api + '/rerun', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({shots: segs.map(function (x) { return [+x[0].toFixed(3), +x[1].toFixed(3)]; })})})
      .then(function (r) { return r.json().then(function (d) { return [r.status, d]; }); })
      .then(function (a) { if (a[0] === 202) { D.toast('다시 만들기 시작 — 새 작업으로 넘어간다', 'done'); setTimeout(function () { location.href = a[1].href; }, 500); }
        else { D.toast('다시 만들기 실패 — ' + (a[1].error || a[0]), 'failed'); b.disabled = false; b.textContent = '다시 만들기'; } })
      .catch(function () { D.toast('다시 만들기 실패 — 연결', 'failed'); b.disabled = false; b.textContent = '다시 만들기'; }); };

  // ── 이벤트 흐름 ───────────────────────────────────────────────────
  // 흐름 다시 잇기. 원인(12-24 재현): studio 재시작 중 EventSource 가 다시 붙으면 앞단(tailscale serve)이 502 를 주고,
  // EventSource 는 200 이 아닌 답이면 영영 닫힌다(readyState CLOSED, 자동 재접속 없음) → 화면이 그 자리에 멈춤.
  // 그래서 ① 닫히면 마지막 seq 다음부터 1·2·4…초 간격으로 다시 붙고, ② 서버 ping(15초)이 45초 넘게 안 오면 죽은 연결로 보고 다시 붙는다.
  let es = null, lastSeq = 0, lastAt = Date.now(), backoff = 1000, retryT = null;
  const PING_DEAD_MS = 45000;
  const reconnect = function (why) { if (done || retryT) return; if (es) es.close();
    log({type: 'log', at: new Date(Date.now() - new Date().getTimezoneOffset() * 60000).toISOString(), msg: '연결 끊김(' + why + ') — ' + Math.round(backoff / 1000) + '초 뒤 #' + (lastSeq + 1) + '부터 다시 잇기'});
    retryT = setTimeout(function () { retryT = null; start(); }, backoff); backoff = Math.min(backoff * 2, 16000); };
  setInterval(function () { if (!done && es && !retryT && Date.now() - lastAt > PING_DEAD_MS) reconnect('ping 없음'); }, 5000);
  const start = function () {
    lastAt = Date.now();
    es = new EventSource(api + '/events' + (lastSeq ? '?after=' + lastSeq : ''));
    es.onmessage = function (e) { let ev; try { ev = JSON.parse(e.data); } catch (_) { return; }
      lastAt = Date.now(); backoff = 1000; if (ev.seq) { if (ev.seq <= lastSeq) return; lastSeq = ev.seq; } evT = Date.now(); if (etaTick) { etaTick = false; $('eta').textContent = ''; }
      if (ev.kind) { setKind(ev.kind); } if (ev.engine) $('engine').textContent = ev.engine + (human ? ' · 사람 수정' : '');
      switch (ev.type) {
        case 'stage': if (stages[stages.length - 1] !== ev.stage) { stages.push(ev.stage); stageT = Date.parse(ev.at) || Date.now(); } stage = ev.stage; drawSteps(); status(ev.stage === 'gpu_wait' ? 'waiting' : 'running');
          { const row = ai('tool', (ev.engine || '실행기') + ' · ' + stgName(ev.stage), ev.msg || stgName(ev.stage) + ' 시작', ev.at);
            if (ev.stage === 'load') { loadExp = ev.expect_s || null; loadAi = row; } else loadAi = null; }   // 불러오는 동안 이 줄을 n초째로 갱신
          if (ev.stage === 'render') autoZoom(); break;
        case 'log': if (loadAi && stage === 'load' && /^모델 불러오는 중/.test(ev.msg || '')) loadAi.querySelector('.why').textContent = ev.msg; break;
        case 'timeline': hasTL = true; layout(); measure();
          if (ev.duration) { srcDur = ev.duration; $('srcDurL').textContent = tc(srcDur); }
          if (ev.out_duration) { outDur = ev.out_duration; $('outDurL').textContent = tc(outDur) + (srcDur ? '  (−' + Math.round((1 - outDur / srcDur) * 100) + '%)' : ''); ghosts(); }
          rulers(); break;
        case 'waveform': { const to = ev.track === 'A1' ? peaksOut : peaks;
          (ev.peaks || []).forEach(function (v, k) { to.push({t: ev.start + k * ev.step, dt: ev.step, v: v}); });
          if (to === peaksOut) outLater(); else if (!waveQ) { waveQ = true; requestAnimationFrame(drawWave); } break; }
        case 'caption': { if (!ev.text) break; caps.push(ev); const t1 = $('t1'), n = t1.querySelector('.tl-note'); if (n) n.remove();
          const c = document.createElement('div'); c.className = 'tl-cap'; c.style.left = pctOf(ev.s, outDur) + '%'; c.style.width = Math.max(0.3, pctOf(ev.e - ev.s, outDur)) + '%';
          c.textContent = ev.text; c.title = tc(ev.s) + ' ' + ev.text; c.dataset.s = ev.s; t1.appendChild(c); break; }
        case 'proxy': if (ev.out) proxy = ev.out; break;
        case 'loudness': { const f = function (x) { return (x < 0 ? '−' : '') + Math.abs(x).toFixed(1); };
          $('loudV').textContent = '라우드니스 ' + f(ev.before_lufs) + ' → ' + f(ev.after_lufs) + ' LUFS' + (ev.target_lufs != null ? ' (목표 ' + f(ev.target_lufs) + ')' : '');
          $('loudL').classList.remove('hide'); break; }
        case 'scene_cut': mark('srcLane', 'tl-scene', ev.t, null, '장면 전환 ' + tc(ev.t)); break;
        case 'silence': mark('srcLane', 'tl-sil', ev.s, ev.e, '무음 ' + tc(ev.s) + '–' + tc(ev.e)); break;
        case 'cut_marked': lastCut = [ev.s, ev.e]; mark('srcLane', 'tl-cut', ev.s, ev.e, ev.reason || '버림'); break;
        case 'clip_placed': place(ev); break;
        case 'shots': { const st = {'대기': '', '자르는 중': 'running', '완료': 'done'}; if (!plan) { plan = (ev.shots || []).map(function (x) { return {i: x.i, s: +x.s, e: +x.e}; }); ghosts(); }
          $('shotBoard').innerHTML = (ev.shots || []).map(function (x) { return `<span class="${st[x.status] || ''}" title="#${h(x.i + 1)} ${h(x.status)} · 원본 ${h(tc(x.s))}–${h(tc(x.e))}">${h(x.i + 1)}</span>`; }).join('');
          sbSum(ev.shots || []); break; }
        case 'region': { const a = $('a1'), r = document.createElement('div'); r.className = 'tl-reg'; r.style.left = pctOf(ev.s, outDur) + '%'; r.style.width = pctOf(ev.e - ev.s, outDur) + '%'; r.title = ev.op || ''; a.appendChild(r); break; }
        case 'ai_step': { let s = ev.s, e2 = ev.e;     // 옛 기록(s·e 없음): 버림은 바로 앞 cut_marked, 남김은 「샷 N」 계획
          if (s == null && ev.actor === '컷 계획') { const mm = /샷 (\d+)/.exec(ev.step || '');
            if (ev.decision === 'drop' && lastCut) { s = lastCut[0]; e2 = lastCut[1]; }
            else if (ev.decision === 'keep' && mm && plan && plan[+mm[1] - 1]) { s = plan[+mm[1] - 1].s; e2 = plan[+mm[1] - 1].e; } }
          ai(ev.decision || '', ev.actor || 'AI', ev.reason || ev.msg || '', ev.at, ev.step || '', s, e2, ev.edited); break; }
        case 'frame': if (ev.frame) { frames || setTimeout(layout); frame(ev.frame); if (ev.msg && jobKind !== 'edit.autocut') $('vtc').textContent = ev.msg; } break;
        case 'progress': if (/^gen\./.test(jobKind) && ev.msg && ev.msg !== lastStep) { lastStep = ev.msg;      // 생성: 샘플링 스텝마다 판단 패널에 한 줄
            ai('tool', (ev.engine || '실행기') + ' · 샘플링', ev.msg, ev.at); } break;
      }
      if (ev.pct != null) pct(ev.pct, ev.eta_s);
      if (ev.pos_s != null) { srcPos = ev.pos_s; heads(); $('vtc').textContent = tc(ev.pos_s); }
      if (ev.out_pos_s != null) { outPos = ev.out_pos_s; renderAt(outPos); heads(); $('vtc').textContent = tc(ev.out_pos_s); }
      if (['queued', 'log', 'done', 'error', 'cancelled', 'stale'].includes(ev.type)) log(ev);
      if (['done', 'error', 'cancelled', 'stale'].includes(ev.type)) { done = true; status(ev.type); drawSteps(); $('cancel').disabled = true; $('cancel').classList.add('hide'); es.close();
        if (!hasTL && ev.msg) ai('tool', (ev.engine || '실행기') + ' · ' + (ST[ev.type] || ev.type), ev.msg, ev.at);
        $('v1').querySelectorAll('.tl-ghost.on').forEach(function (g) { g.classList.remove('on'); }); showPair(null); $('follow').classList.add('hide'); heads();
        if (ev.type === 'done' && !ev.out) $('result').textContent = '결과 파일이 작업 폴더 밖에 있어 여기서는 재생하지 않는다';
        if (ev.type === 'done') { pct(100, 0); if (ev.out) { const u = h(file(ev.out)); $('result').innerHTML = /\.(mp4|webm)$/.test(ev.out) ?
          `<video controls playsinline src="${u}"></video>` : /\.(wav|mp3|flac)$/.test(ev.out) ? `<audio controls src="${u}"></audio>` :
          /\.(png|jpe?g|webp)$/.test(ev.out) ? `<img alt="생성 결과" src="${u}">` :
          /\.(srt|vtt)$/.test(ev.out) ? `<a href="${u}" download>자막 파일 받기</a> <span class="faint">${h(ev.out.split('.').pop().toUpperCase())} · ${caps.length}줄</span>` : `<a href="${u}">${h(ev.out)}</a>`; subtitles(); abSwitch(); } enableEdit(); }
        D.toast((ev.type === 'done' ? '완료 — ' : '멈춤 — ') + (ev.msg || ''), ev.type === 'done' ? 'done' : 'failed'); notify((ev.type === 'done' ? '완료: ' : '멈춤: ') + (ev.msg || '')); } };
    es.addEventListener('ping', function () { lastAt = Date.now(); backoff = 1000; });
    es.onopen = function () { lastAt = Date.now(); };
    es.onerror = function () { if (done) { es.close(); return; } if (es.readyState === EventSource.CLOSED) reconnect('응답 오류'); };
  };
  // 작업 폴더가 아직 없으면(다시 만들기 직후) 실행기가 집을 때까지 기다린다
  const boot = function (tries) {
    fetch(api).then(function (r) { return r.ok ? r.json() : Promise.reject(r.status); }).then(function (j) {
      boot.wait = 0;
      setKind(j.kind || ''); layout(); $('engine').textContent = j.engine || ''; status(j.status || 'queued');
      human = j.requester === 'dabwayo-studio'; if (human) $('engine').textContent = (j.engine || '') + ' · 사람 수정';
      start();
    }).catch(function (code) {
      if (code !== 404) {   // 재시작 중 502 등 — 없는 작업으로 보지 않음. 간격을 늘려 가며 약 5분까지 기다린다
        const n = (boot.wait = (boot.wait || 0) + 1);
        if (n > 40) { status('error'); $('steps').textContent = '연결 실패 — 새로 고침으로 다시 시도'; return; }
        $('steps').textContent = '연결 대기(' + (typeof code === 'number' ? code : '네트워크') + ')';
        return setTimeout(function () { boot(tries); }, Math.min(1500 * n, 10000));
      }
      boot.wait = 0;
      fetch('/api/live/rerun/' + job).then(function (r) { return r.ok ? r.json() : (r.status === 404 ? null : Promise.reject(r.status)); }).then(function (rr) {
        if (rr && rr.error) { status('error'); $('steps').textContent = '다시 만들기 실패 — ' + rr.error; return; }
        if (!rr && tries > 3) { $('steps').textContent = '없는 작업'; return; }
        status('queued'); $('steps').textContent = '요청 접수 — 실행기 대기'; if (tries < 120) setTimeout(function () { boot(tries + 1); }, 700);
      }).catch(function () { setTimeout(function () { boot(tries); }, 1500); });
    });
  };
  $('cancel').onclick = function () { fetch(api + '/cancel', {method: 'POST'}).then(function (r) { D.toast(r.ok ? '취소 요청 — 다음 단계 사이에 멈춘다' : '취소 실패', r.ok ? '' : 'failed'); }); };
  $('notify').onclick = function () { if (window.Notification) Notification.requestPermission().then(function (p) { D.toast(p === 'granted' ? '끝나면 알림을 보낸다' : '알림이 거부됐다'); }); };
  boot(0);
}
if (m) jobPage(m[1]); else { loadList(); setInterval(loadList, 3000); }
})();
