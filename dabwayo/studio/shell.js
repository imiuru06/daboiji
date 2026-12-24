/* dabwayo Studio — 앱 셸(항목 1260 IA-2). 탭 4개(홈·프로젝트·작업·라이브러리):
   900px 미만 = 아래 탭, 이상 = 왼쪽 레일. 화면 상태는 주소에(Q.get/Q.set), 목록은 커서 계약(pager).
   사용: <body data-tab="home"> … <script src="/shell.js"></script> → APP.mount({title, back}) */
(function () {
  "use strict";
  var ICON = {   /* 선 아이콘 한 세트(18px, 선 1.5) */
    home: '<path d="M3.5 8.5 9 4l5.5 4.5V14a.5.5 0 0 1-.5.5h-3v-4h-4v4H4a.5.5 0 0 1-.5-.5z"/>',
    projects: '<path d="M2.5 5.5a1 1 0 0 1 1-1h3.2l1.5 1.5h6.3a1 1 0 0 1 1 1v6.5a1 1 0 0 1-1 1h-11a1 1 0 0 1-1-1z"/>',
    live: '<path d="M2.5 9h3l2-4.5 3 9 2-4.5h3"/>',
    library: '<rect x="2.5" y="2.5" width="5.5" height="5.5" rx="1"/><rect x="10" y="2.5" width="5.5" height="5.5" rx="1"/><rect x="2.5" y="10" width="5.5" height="5.5" rx="1"/><rect x="10" y="10" width="5.5" height="5.5" rx="1"/>'
  };
  /* 값: 탭 목록 */
  var TABS = [["/", "홈", "home"], ["/projects", "프로젝트", "projects"], ["/live", "작업", "live"], ["/library", "라이브러리", "library"]];
  var A = window.APP = window.APP || {};

  A.h = function (x) { return String(x == null ? "" : x).replace(/[&<>"']/g, function (c) { return "&#" + c.charCodeAt(0) + ";"; }); };
  A.icon = function (k) { return '<svg class="ic" viewBox="0 0 18 18" aria-hidden="true">' + (ICON[k] || "") + "</svg>"; };
  A.when = function (iso) {           /* 12-23 22:41 — 연도는 올해가 아니면만 */
    if (!iso) return "";
    var d = new Date(iso); if (isNaN(d)) return "";
    var p = function (n) { return (n < 10 ? "0" : "") + n; };
    var s = p(d.getMonth() + 1) + "-" + p(d.getDate()) + " " + p(d.getHours()) + ":" + p(d.getMinutes());
    return d.getFullYear() === new Date().getFullYear() ? s : d.getFullYear() + "-" + s;
  };
  A.dur = function (s) { if (s == null) return ""; s = Math.max(0, Math.round(s)); var m = Math.floor(s / 60); return m + ":" + (s % 60 < 10 ? "0" : "") + (s % 60); };
  A.api = function (path, opt) {
    opt = opt || {};
    return fetch(path, { method: opt.method || "GET", headers: opt.body ? { "Content-Type": "application/json" } : {},
                         body: opt.body ? JSON.stringify(opt.body) : undefined })
      .then(function (r) { return r.json().catch(function () { return {}; }).then(function (d) {
        if (!r.ok) throw new Error(d.error || r.statusText); return d; }); });
  };
  A.toast = function (msg, kind) {
    var box = document.querySelector(".toasts");
    if (!box) { box = document.createElement("div"); box.className = "toasts"; box.setAttribute("role", "status"); document.body.appendChild(box); }
    var t = document.createElement("div"); t.className = "toast" + (kind ? " toast--" + kind : ""); t.textContent = msg;
    box.appendChild(t); setTimeout(function () { t.remove(); }, 4200);
  };
  /* 사람 말 우선(항목 1260 IA-5): 원 이름(영어·도구 id)은 화면에서 작게 따로 보인다 */
  var WORDS = {
    kind: { video: "영상", image: "이미지", audio: "소리" },
    role: { raw: "원본", edited: "편집본", render: "렌더", final: "완성본", upload: "올린 파일", dewatermarked: "워터마크 지움",
            broll: "B롤", reference: "기준 이미지", expression: "표정", qc_frame: "점검 프레임", other: "기타" },
    action: { "edit.autocut": "자동 컷 편집", "speech.tts": "음성 만들기", render: "편집기 렌더", upload: "올린 파일",
              generate: "영상 만들기", dewatermark: "워터마크 지우기", "compose / edit": "편집·합성", "render / preview": "렌더·미리보기",
              deliver: "전달" },
    status: { done: "끝남", error: "실패", start: "시작", cancelled: "취소", queued: "대기", running: "진행 중" }
  };
  A.say = function (group, v) { var w = WORDS[group] || {}; v = v == null ? "" : String(v); var own = function (k) { return Object.prototype.hasOwnProperty.call(w, k) ? w[k] : ""; };
    return own(v) || own(v.replace(/^aistack\//, "")) || v; };
  A.wide = function () { return window.matchMedia("(min-width:900px)").matches; };

  /* 주소 = 화면 상태. set 은 replaceState(필터·정렬), go 는 pushState(다른 대상으로 이동) */
  A.Q = {
    get: function (k, d) { var v = new URLSearchParams(location.search).get(k); return v == null || v === "" ? d : v; },
    set: function (obj) {
      var u = new URL(location.href);
      Object.keys(obj).forEach(function (k) { if (obj[k] == null || obj[k] === "") u.searchParams.delete(k); else u.searchParams.set(k, obj[k]); });
      history.replaceState(history.state, "", u.pathname + u.search);
    }
  };
  A.go = function (path) { history.pushState({ inapp: 1 }, "", path); window.dispatchEvent(new PopStateEvent("popstate")); };

  A.mount = function (o) {
    o = o || {};
    var cur = document.body.getAttribute("data-tab") || "";
    var bar = document.createElement("header"); bar.className = "app-bar";
    bar.innerHTML = (o.back ? '<a class="app-bar__back" href="' + A.h(o.back) + '" aria-label="뒤로">‹</a>' : '<span class="app-bar__brand">다봐요</span>') +
      '<span class="app-bar__title" id="app-title">' + A.h(o.title || "") + '</span><span class="spacer"></span>' +
      '<span class="app-bar__slot" id="app-actions"></span><span class="live-dot" id="app-dot" title="진행 중 작업"></span>';
    var nav = document.createElement("nav"); nav.className = "app-tabs"; nav.setAttribute("aria-label", "주요 화면");
    nav.innerHTML = TABS.map(function (t) {
      return '<a href="' + t[0] + '"' + (t[2] === cur ? ' class="on" aria-current="page"' : "") + ">" + A.icon(t[2]) + "<span>" + t[1] + "</span></a>";
    }).join("");
    document.body.insertBefore(nav, document.body.firstChild);
    document.body.insertBefore(bar, document.body.firstChild);
    document.body.classList.add("app");
    var poll = function () {
      fetch("/api/live/jobs").then(function (r) { return r.json(); }).then(function (d) {
        var on = (d.jobs || []).some(function (j) { return j.status === "running" || j.status === "queued" || j.status === "waiting"; });
        var el = document.getElementById("app-dot"); if (el) el.className = "live-dot" + (on ? " on" : "");
      }).catch(function () {});
    };
    poll(); setInterval(poll, 8000);
  };
  A.title = function (t) { var el = document.getElementById("app-title"); if (el) el.textContent = t; document.title = "다봐요 — " + t; };

  /* 커서 목록: 끝에 닿으면 다음 쪽(IntersectionObserver), 실패·미지원이면 「더 보기」 버튼 */
  A.pager = function (o) {
    var el = o.el, cursor = null, busy = false, done = false, gen = 0, total = null;
    var foot = document.createElement("div"); foot.className = "pager";
    el.after(foot);
    var io = "IntersectionObserver" in window ? new IntersectionObserver(function (es) {
      if (es.some(function (e) { return e.isIntersecting; })) more(); }, { rootMargin: "400px" }) : null;
    function url() {
      var u = new URL(o.url(), location.origin);
      u.searchParams.set("limit", o.limit || 30);
      if (cursor) u.searchParams.set("cursor", cursor);
      return u.pathname + u.search;
    }
    function paintFoot() {
      if (done) { foot.innerHTML = total ? '<span class="faint">' + total + "개 모두</span>" : ""; return; }
      foot.innerHTML = '<button class="btn btn--quiet" type="button">더 보기</button>';
      foot.firstChild.onclick = more;
      /* 한 쪽을 붙인 뒤에도 끝이 화면 안이면 관찰자가 다시 안 불리므로 직접 이어 부른다 */
      /* 숨은 칸(display:none)은 크기가 0 이라 화면 안처럼 재어지므로 보일 때만 */
      if (io && foot.offsetParent !== null && foot.getBoundingClientRect().top < window.innerHeight + 400) setTimeout(more, 0);
    }
    function more() {
      if (busy || done) return;
      busy = true; var my = gen;
      foot.innerHTML = '<span class="faint">불러오는 중</span>';
      A.api(url()).then(function (d) {
        if (my !== gen) return;
        total = d.total;
        if (!cursor && !d.items.length) el.innerHTML = o.empty || '<p class="empty">없음</p>';
        else el.insertAdjacentHTML("beforeend", d.items.map(o.row).join(""));
        cursor = d.next_cursor; done = !cursor;
        if (o.onPage) o.onPage(d);
        busy = false; paintFoot();
      }).catch(function (e) {
        if (my !== gen) return;
        busy = false; foot.innerHTML = '<span class="err">' + A.h(e.message) + '</span> <button class="btn btn--quiet" type="button">다시</button>';
        foot.lastChild.onclick = more;
      });
    }
    if (io) io.observe(foot);
    var api = { reset: function () { gen++; cursor = null; done = false; busy = false; el.innerHTML = ""; more(); },
                destroy: function () { gen++; if (io) io.disconnect(); foot.remove(); } };
    api.reset();
    return api;
  };
})();
