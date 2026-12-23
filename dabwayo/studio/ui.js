/* dabwayo Studio — 공통 셸(앱 바·이동 탭·토스트·도우미). 모든 화면이 같은 셸을 쓴다.
   사용: <body data-tab="live"> … <script src="/ui.js"></script>  (앱 바는 body 맨 앞에 끼워 넣음) */
(function () {
  var TABS = [["/", "편집", "editor"], ["/live", "실시간", "live"], ["/board", "보드", "board"],
              ["/sheets", "시트", "sheets"], ["/gallery", "갤러리", "gallery"]];
  var D = window.DBW = window.DBW || {};
  D.h = function (x) { return String(x == null ? "" : x).replace(/[&<>"']/g, function (c) { return "&#" + c.charCodeAt(0) + ";"; }); };
  D.fmt = function (s) { if (s == null) return ""; s = Math.max(0, Math.round(s)); return (s >= 60 ? Math.floor(s / 60) + "분 " : "") + (s % 60) + "초"; };
  D.toast = function (msg, kind) {
    var box = document.querySelector(".toasts");
    if (!box) { box = document.createElement("div"); box.className = "toasts"; document.body.appendChild(box); }
    var t = document.createElement("div"); t.className = "toast" + (kind ? " toast--" + kind : ""); t.textContent = msg;
    box.appendChild(t); setTimeout(function () { t.remove(); }, 4200);
  };
  D.mountShell = function (title) {
    var cur = document.body.getAttribute("data-tab") || "";
    var bar = document.createElement("header"); bar.className = "appbar";
    bar.innerHTML = '<span class="live-dot" id="dbw-dot"></span><span class="brand">다봐요</span><span class="faint">' + D.h(title || "") +
      '</span><span class="spacer"></span>';
    // 탭은 앱 바 밖 별도 요소 — 앱 바의 backdrop-filter 가 fixed 자식의 기준 상자가 되어 아래 고정이 깨지기 때문
    var nav = document.createElement("nav"); nav.className = "tabs tabbar";
    nav.innerHTML = TABS.map(function (t) {
      return '<a href="' + t[0] + '" class="' + (t[2] === cur ? "on" : "") + '">' + t[1] + "</a>"; }).join("");
    document.body.insertBefore(nav, document.body.firstChild);
    document.body.insertBefore(bar, document.body.firstChild); document.body.classList.add("has-tabs");
    // 어느 화면에서든 진행 중 작업이 있으면 앱 바 점이 깜빡인다
    var poll = function () {
      fetch("/api/live/jobs").then(function (r) { return r.json(); }).then(function (d) {
        var on = (d.jobs || []).some(function (j) { return j.status === "running" || j.status === "queued"; });
        var el = document.getElementById("dbw-dot"); if (el) el.className = "live-dot" + (on ? " on" : "");
      }).catch(function () {});
    };
    poll(); setInterval(poll, 5000);
  };
})();
