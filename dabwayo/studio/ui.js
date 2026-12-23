/* dabwayo Studio — 옛 DBW 셸 API 호환층(항목 1260 IA-2b). 셸은 shell.js(APP) 하나다:
   탭 4개(홈·프로젝트·작업·라이브러리), 900px 미만 아래 탭·이상 왼쪽 레일. 이 파일은 /live(live.js)가
   쓰는 DBW.h·fmt·toast·mountShell 이름만 APP 로 잇는다. 사용: <script src="/shell.js"></script><script src="/ui.js"></script> */
(function () {
  var A = window.APP;
  var D = window.DBW = window.DBW || {};
  D.h = A.h;
  D.fmt = function (s) { if (s == null) return ""; s = Math.max(0, Math.round(s)); return (s >= 60 ? Math.floor(s / 60) + "분 " : "") + (s % 60) + "초"; };
  D.toast = A.toast;
  D.mountShell = function (title) { A.mount({ title: title === "실시간" ? "작업" : title }); };
})();
