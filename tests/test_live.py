"""Studio /live — 진행 이벤트 계약을 읽는 실시간 작업 화면(SSE·파일·Range·취소·경로 막기)."""
import json
import os
import pathlib
import threading
import time
import urllib.error
import urllib.request

import pytest


@pytest.fixture
def studio(media_api):
    _FAKE["api"] = media_api
    from http.server import ThreadingHTTPServer
    from dabwayo.studio import server
    srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield "http://127.0.0.1:%d" % srv.server_address[1], media_api.live_dir
    srv.shutdown()


_FAKE = {}


def studio_seen(base, what):
    return [x for x in _FAKE["api"].seen if x[1].endswith(what)]


def _job(live_dir, job, events, status="running"):
    d = live_dir / job
    (d / "frames").mkdir(parents=True)
    (d / "frames" / "a.jpg").write_bytes(b"\xff\xd8" + b"x" * 98)
    (d / "out.mp4").write_bytes(bytes(range(256)) * 4)
    (d / "events.jsonl").write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in events), encoding="utf-8")
    (d / "job.json").write_text(json.dumps({"job_id": job, "kind": "edit.autocut", "status": status, "pct": 40}))
    return d


def _get(url, headers=None, method="GET"):
    req = urllib.request.Request(url, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


EVENTS = [{"seq": 1, "type": "queued"}, {"seq": 2, "type": "timeline", "duration": 10},
          {"seq": 3, "type": "clip_placed", "i": 0, "out_at": 0, "dur": 2, "msg": "한글 메시지"},
          {"seq": 4, "type": "done", "out": "out.mp4"}]


def test_list_page_and_job(studio):
    base, live_dir = studio
    _job(live_dir, "abc123", EVENTS)
    st, _, body = _get(base + "/api/live/jobs")
    d = json.loads(body)
    assert st == 200 and d["enabled"] and d["jobs"][0]["job_id"] == "abc123"
    assert json.loads(_get(base + "/api/live/abc123")[2])["kind"] == "edit.autocut"
    for path in ("/live", "/live/abc123"):
        st, h, body = _get(base + path)
        assert st == 200 and b"/live.js" in body and b"/ui.js" in body
    assert _get(base + "/ui.js")[0] == 200 and _get(base + "/theme.css")[0] == 200
    assert b"EventSource" in _get(base + "/live.js")[2]


def test_sse_streams_until_done_and_resumes(studio):
    base, live_dir = studio
    _job(live_dir, "abc123", EVENTS)
    st, h, body = _get(base + "/api/live/abc123/events")
    assert st == 200 and h["Content-Type"].startswith("text/event-stream")
    text = body.decode("utf-8")
    assert [int(x[4:]) for x in text.splitlines() if x.startswith("id: ")] == [1, 2, 3, 4] and "한글 메시지" in text
    again = _get(base + "/api/live/abc123/events", {"Last-Event-ID": "2"})[2].decode()
    assert [int(x[4:]) for x in again.splitlines() if x.startswith("id: ")] == [3, 4]
    assert [x for x in studio_seen(base, "events") if x[5] == "2" and x[2] == "dabwayo" and x[3]]   # Last-Event-ID·호출자·토큰이 API 까지 감


def test_files_range_and_path_guard(studio):
    base, live_dir = studio
    _job(live_dir, "abc123", EVENTS)
    st, h, body = _get(base + "/live-files/abc123/out.mp4", {"Range": "bytes=10-19"})
    assert st == 206 and h["Content-Range"] == "bytes 10-19/1024" and body == bytes(range(10, 20))
    st, h, body = _get(base + "/live-files/abc123/out.mp4")
    assert st == 200 and len(body) == 1024 and h["Accept-Ranges"] == "bytes"
    assert _get(base + "/live-files/abc123/frames/a.jpg")[1]["Content-Type"] == "image/jpeg"
    (live_dir / "abc123" / "result.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\n<b>자막</b>\n", encoding="utf-8")
    st, h, body = _get(base + "/live-files/abc123/result.srt")   # 자막 작업 결과(12-24 정식 주소에서 404 였음)
    assert st == 200 and h["Content-Type"].startswith("text/plain") and h["X-Content-Type-Options"] == "nosniff"
    for bad in ("/live-files/abc123/events.jsonl", "/live-files/abc123/..%2Fjob.json", "/live-files/ZZ/out.mp4",
                "/live-files/abc123/frames/sub/x.jpg", "/api/live/../x"):
        assert _get(base + bad)[0] == 404, bad
    assert _get(base + "/live-files/abc123/out.mp4", {"Range": "bytes=5000-"})[0] == 416
    st, h, body = _get(base + "/live-files/abc123/out.mp4", {"Range": "bytes=-4"})
    assert st == 206 and body == bytes(range(252, 256))


def test_cancel(studio):
    base, live_dir = studio
    d = _job(live_dir, "abc123", EVENTS[:2])
    st, _, body = _get(base + "/api/live/abc123/cancel", method="POST")
    assert st == 200 and json.loads(body)["ok"] and (d / "cancel.req").exists()
    (d / "job.json").write_text(json.dumps({"job_id": "abc123", "status": "done"}))
    assert _get(base + "/api/live/abc123/cancel", method="POST")[0] == 409
    assert _get(base + "/api/live/ffffff/cancel", method="POST")[0] == 404


def test_disabled_and_api_down_keep_screens_but_refuse_requests(studio, monkeypatch):
    base, live_dir = studio
    _rerun_job(live_dir)
    monkeypatch.delenv("DABWAYO_MEDIA_API")
    assert json.loads(_get(base + "/api/live/jobs")[2]) == {"enabled": False, "jobs": []}      # 꺼짐 — 화면은 뜨고 목록만 빔
    assert _get(base + "/live")[0] == 200
    for url, body, want in (("/api/live/abc123/rerun", {"shots": [[0, 2]]}, 501), ("/contract/v1/audio/speech", {"input": "a"}, 501)):
        req = urllib.request.Request(base + url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}, method="POST")
        with pytest.raises(urllib.error.HTTPError) as ei:
            urllib.request.urlopen(req, timeout=10)
        assert ei.value.code == want and "DABWAYO_MEDIA_API" in json.loads(ei.value.read())["error"]
    monkeypatch.setenv("DABWAYO_MEDIA_API", "http://127.0.0.1:9")                                # 켜져 있어야 하는데 안 닿음
    d = json.loads(_get(base + "/api/live/jobs")[2])
    assert d["enabled"] and d["jobs"] == [] and "연결할 수 없음" in d["error"]
    assert _get(base + "/live")[0] == 200 and _get(base + "/live-files/abc123/out.mp4")[0] == 502
    assert _get(base + "/api/live/abc123/events")[0] == 502
    assert json.loads(_get(base + "/contract/health")[2])["ok"] is False
    for url, body in (("/api/live/abc123/rerun", {"shots": [[0, 2]]}), ("/contract/v1/audio/speech", {"input": "a"})):
        req = urllib.request.Request(base + url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}, method="POST")
        with pytest.raises(urllib.error.HTTPError) as ei:
            urllib.request.urlopen(req, timeout=10)
        assert ei.value.code == 502 and "연결할 수 없음" in json.loads(ei.value.read())["error"]


def test_theme_tokens_cover_live_page():
    """live.html·ui.js 는 #hex 하드코딩 없이 theme.css 토큰만 쓴다(var(--X) 가 정의돼 있어야 함)."""
    import re
    here = os.path.join(os.path.dirname(__file__), "..", "dabwayo", "studio")
    theme = "".join(open(os.path.join(here, n), encoding="utf-8").read() for n in ("tokens.css", "theme.css"))
    defined = set(re.findall(r"(--[\w-]+)\s*:", theme))
    for name in ("live.html", "live.js", "ui.js"):
        src = open(os.path.join(here, name), encoding="utf-8").read()
        assert not re.findall(r"#[0-9a-fA-F]{3,6}\b(?![\w-])", re.sub(r"&#\d+;|'#'|\"#\"|'&#'", "", src)), name
        missing = set(re.findall(r"var\((--[\w-]+)", src)) - defined
        assert not missing, (name, missing)
        assert not re.findall(r"['\"](KEEP|DROP|RUN)\b", src), name   # unslop: 화면 라벨은 한국어(남김·버림·실행), 대문자 영어 라벨 없음



def test_theme_text_tokens_meet_wcag_aa():
    """글자로 쓰는 토큰(--fg·--fg-muted·--fg-faint, 상태색 --accent·--good·--warn·--danger)은 밝음·어둠 모든 배경(--bg·--surface·--surface-2·--inset)에서 4.5:1 이상."""
    import re
    theme = open(os.path.join(os.path.dirname(__file__), "..", "dabwayo", "studio", "tokens.css"), encoding="utf-8").read()

    def lum(h):
        c = [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        c = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in c]
        return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]

    blocks = [b for b in re.findall(r"\{([^{}]*)\}", theme) if "--fg-faint:" in b]
    assert len(blocks) == 4   # 밝음·어둠 × (기본·data-theme)
    for b in blocks:
        tok = dict(re.findall(r"(--[\w-]+):(#[0-9a-fA-F]{6})", b))
        for fg in ("--fg", "--fg-muted", "--fg-faint", "--accent", "--good", "--warn", "--danger"):
            for bg in ("--bg", "--surface", "--surface-2", "--inset"):
                a, z = sorted((lum(tok[fg]), lum(tok[bg])))
                assert (z + 0.05) / (a + 0.05) >= 4.5, (fg, tok[fg], bg, tok[bg])

def _rerun_job(live_dir, job="abc123", status="done", kind="edit.autocut"):
    d = _job(live_dir, job, EVENTS, status=status)
    j = json.loads((d / "job.json").read_text())
    (d / "job.json").write_text(json.dumps(dict(j, kind=kind)))
    (d / "autocut.report.json").write_text(json.dumps({"source": "/x/src.mp4", "duration_src": 10.0}))
    return d


@pytest.mark.parametrize("shots,status,kind,want", [
    ([[0, 2], [2, 3.5], [6, 9]], "done", "edit.autocut", 202),     # 맞닿은 구간은 이어서 넘김
    ([[0, 2], [1.5, 3]], "done", "edit.autocut", 400),              # 겹침
    ([[0, 12]], "done", "edit.autocut", 400),                       # 원본보다 김
    ([], "done", "edit.autocut", 400),                              # 빈 목록
    ([[0, "2"]], "done", "edit.autocut", 400),                      # 숫자 아님
    ([[float("nan"), 5]], "done", "edit.autocut", 400),             # NaN·Infinity(JSON 리터럴)도 거부
    ([[0, float("inf")]], "done", "edit.autocut", 400),
    ([[0, 2]], "running", "edit.autocut", 409),                     # 끝난 작업만
    ([[0, 2]], "done", "speech.tts", 409),                          # 자동 컷만
])
def test_rerun_validates_and_hands_ids_to_api(studio, media_api, shots, status, kind, want):
    """다시 만들기: 다봐요는 종류·작업 id·고친 shots·새 id 만 API 에 제출한다(원본 경로는 넘기지 않음)."""
    base, live_dir = studio
    _rerun_job(live_dir, status=status, kind=kind)
    media_api.mode = "accept"
    req = urllib.request.Request(base + "/api/live/abc123/rerun", data=json.dumps({"shots": shots}).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            st, body = r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        st, body = e.code, json.loads(e.read())
    assert st == want, body
    if want != 202:
        assert not media_api.submits
        return
    new = body["job_id"]
    assert body["href"] == "/live/" + new and body["out_duration"] == 6.5
    assert media_api.submits == [{"kind": "edit.autocut", "params": {"from_job": "abc123", "shots": "0.000-3.500,6.000-9.000"}, "job_id": new, "requester": "dabwayo-studio"}]
    assert "/x/src.mp4" not in json.dumps(media_api.submits)
    assert json.loads(_get(base + "/api/live/rerun/" + new)[2])["state"] == "starting"          # 접수만 — 작업 폴더 전
    assert _get(base + "/api/live/" + new)[0] == 404                                              # 화면은 이 상태를 보고 기다린다
    media_api._accepted.discard(new)
    media_api.mode = "done"
    media_api.on_submit({"kind": "edit.autocut", "params": {}, "job_id": new})                    # 실행기가 폴더를 만듦
    rs = json.loads(_get(base + "/api/live/rerun/" + new)[2])
    assert rs["state"] == "exited" and rs["rc"] == 0 and "error" not in rs
    assert _get(base + "/api/live/" + new)[0] == 200
    assert _get(base + "/api/live/rerun/ffffff")[0] == 404


def test_rerun_failure_before_job_folder_is_reported(studio, media_api):
    """실행기가 폴더를 만들기 전에 죽으면(예: 이미 있는 job_id) 화면이 오류를 보게 — 경로는 파일 이름만."""
    base, live_dir = studio
    _rerun_job(live_dir)
    media_api.mode = "pre_fail"
    req = urllib.request.Request(base + "/api/live/abc123/rerun", data=json.dumps({"shots": [[0, 2]]}).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    new = json.loads(urllib.request.urlopen(req, timeout=10).read())["job_id"]
    media_api.failed[new] = "계약 오류 /Users/x/secret/dir/src.mp4 없음"
    rs = json.loads(_get(base + "/api/live/rerun/" + new)[2])
    assert rs["state"] == "exited" and rs["rc"] == 2 and "secret" not in rs["error"] and "…/src.mp4" in rs["error"]


_PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="


@pytest.mark.parametrize("path,body,headers,fail,want,ctype,kind,params,absent", [
    ("/contract/v1/audio/speech", {"input": "안녕", "voice": "v1", "response_format": "mp3", "model": "x"}, {}, False,
     200, "audio/mpeg", "speech.tts", {"input": "안녕", "voice": "v1"}, ["model"]),   # OpenAI 호환 — model 은 안 넘김, 엔진엔 늘 wav
    ("/contract/synthesize", {"text": "안녕", "voice": "ko-KR-SunHiNeural"}, {}, False,
     200, "audio/mpeg", "speech.tts", {"input": "안녕"}, ["voice"]),                                          # 옛 계약 — 기본 mp3, edge 목소리 이름은 버림
    ("/contract/synthesize", {"text": "안녕", "voice": "sohee", "format": "wav"}, {}, False,
     200, "audio/wav", "speech.tts", {"input": "안녕", "voice": "sohee"}, []),                                 # 엔진 목소리는 넘기고 형식은 요청대로
    ("/contract/synthesize", {"text": "안녕", "voice": "소희", "format": "wav"}, {}, False,
     200, "audio/wav", "speech.tts", {"input": "안녕", "voice": "소희"}, []),                                   # 한글 화자도 응답 머리가 안 깨짐
    ("/contract/generate", {"prompt": "boat", "mode": "i2v", "image_b64": _PNG, "num_frames": 49, "width": 512.0}, {}, False,
     200, "video/mp4", "gen.video", {"input": "boat", "width": 512, "frames": 49, "image_b64": _PNG}, []),
    ("/contract/v1/audio/speech", {"input": "안녕"}, {"X-Dabwayo-Caller": "media-exec"}, False,
     200, "audio/wav", "speech.tts", {"input": "안녕"}, []),                                                   # MCP 가 실은 에이전트 이름이 장부 요청자로(항목 1339)
    ("/contract/generate", {"prompt": "boat"}, {"X-Dabwayo-Caller": "Bad Name"}, False,
     200, "video/mp4", "gen.video", {"input": "boat"}, []),                                                    # 모양이 틀린 이름은 기본 dabwayo-mcp
    ("/contract/v1/audio/speech", {"input": "--engine=paid-x"}, {}, False,
     200, "audio/wav", "speech.tts", {"input": "--engine=paid-x"}, ["engine"]),                               # 글이 옵션이 되지 않음(값은 JSON 으로만 감)
    ("/contract/generate", {"prompt": "boat"}, {"X-Forwarded-For": "100.1.2.3"}, False, 403, None, None, None, None),   # tailscale 앞단 거친 요청
    ("/contract/v1/audio/speech", {"input": " "}, {}, False, 400, None, None, None, None),
    ("/contract/generate", {"prompt": "boat", "num_frames": True}, {}, False, 400, None, None, None, None),
    ("/contract/v1/audio/speech", {"input": "a"}, {}, True, 502, None, None, None, None),                        # 모든 엔진 실패
    ("/contract/v1/audio/speech", {"input": "a"}, {"Content-Type": "text/plain"}, False, 415, None, None, None, None),  # 브라우저 단순 요청 막음
    ("/contract/generate", {"prompt": "boat"}, {"Origin": "https://evil.example"}, False, 403, None, None, None, None),  # 다른 사이트의 JSON fetch
    ("/contract/generate", {"prompt": "boat"}, {"Sec-Fetch-Site": "same-origin"}, False, 403, None, None, None, None),   # Origin 없는 브라우저 요청
])
def test_contract_shim_routes(studio, media_api, tmp_path, monkeypatch, path, body, headers, fail, want, ctype, kind, params, absent):
    """옛 provider 두 개 대신: 다봐요 MCP 의 원격 TTS·영상 주소가 AIStack 미디어 API 로 이어진다(항목 1260 S3 → HTTP 전환)."""
    base, live_dir = studio
    media_api.mode = "fail" if fail else "done"
    req = urllib.request.Request(base + path, data=json.dumps(body).encode(), method="POST",
                                 headers=dict({"Content-Type": "application/json"}, **headers))
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            st, h, data = r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        st, h, data = e.code, dict(e.headers), e.read()
    assert st == want, data
    if want != 200:
        assert want in (400, 403, 415) or "boom" in data.decode()
        assert want == 502 or not media_api.submits
        return
    assert h["Content-Type"] == ctype
    sub = media_api.submits[0]
    assert sub["params"].pop("response_format", None) == ("wav" if kind == "speech.tts" else None)     # 엔진에는 늘 wav
    assert sub["kind"] == kind and sub["params"] == params and not set(absent) & set(sub["params"])
    want_req = headers.get("X-Dabwayo-Caller") if headers.get("X-Dabwayo-Caller", "").islower() else "dabwayo-mcp"
    assert sub.get("requester") == want_req                                                              # 항목 1339: 에이전트 이름 또는 기본값
    assert "out" not in sub["params"] and sub["job_id"]                                    # 결과 위치는 API 가 정함 — 경로를 넘기지 않음
    if ctype.startswith("audio/"):                                      # 엔진에는 늘 wav, mp3 는 shim 이 바꿈(wav 만 내는 폴백도 경로에 남게)
        assert data[:4] == b"RIFF" if ctype == "audio/wav" else (data[:3] == b"ID3" or data[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"))
    else:
        assert data == b"BYTES"
    if path.endswith("synthesize"):                                                             # 실제로 쓴 목소리를 머리로 알림
        from urllib.parse import quote
        named = not body["voice"].endswith("Neural")
        assert h["X-Voice"] == (quote(body["voice"], safe="") if named else "") and h["X-Engine"] == "eng"
        from dabwayo.tts.remote import RemoteTTSProvider                                        # 다봐요 MCP 의 원격 TTS 클라이언트가 그대로 받음
        monkeypatch.setenv("DABWAYO_TTS_URL", base + "/contract")
        got = RemoteTTSProvider().synth("안녕", str(tmp_path / "vo.mp3"), voice=body["voice"])
        assert (got["voice"], got["format"], got["engine"]) == (body["voice"] if named else "default", "mp3", "eng"), got   # 파일 이름 형식으로 요청
    assert all(x[2] == "dabwayo" and x[3] for x in media_api.seen if x[1] != "/v1/health")     # 모든 호출에 호출자 이름·토큰
    st, _, hb = _get(base + "/contract/health")
    assert st == 200 and json.loads(hb)["ok"] is True
    opt = urllib.request.Request(base + path, method="OPTIONS", headers={"Origin": "https://evil.example"})
    with pytest.raises(urllib.error.HTTPError, match="403"):
        urllib.request.urlopen(opt, timeout=5)                                                   # 사전 확인 통과 안 함


def test_asset_registers_result_downloaded_from_api(studio, media_api, tmp_path, monkeypatch):
    """끝난 결과를 자산으로 — 작업 폴더를 읽지 않고 API 에서 내려받아 다봐요 저장소에 둔다(AIStack 이 done 때 부르는 곳)."""
    base, live_dir = studio
    _job(live_dir, "abc123", EVENTS, status="done")
    (live_dir / "abc123" / "job.json").write_text(json.dumps({"job_id": "abc123", "kind": "edit.autocut", "status": "done", "out": "out.mp4", "engine": "ffmpeg"}))
    req = urllib.request.Request(base + "/api/live/abc123/asset", data=b"{}", headers={"Content-Type": "application/json"}, method="POST")
    d = json.loads(urllib.request.urlopen(req, timeout=20).read())
    assert d["ok"] and d["href"].startswith("/a/")
    from dabwayo.service import OUTPUT_DIR
    assert (pathlib.Path(OUTPUT_DIR) / "live_assets" / "abc123" / "out.mp4").read_bytes() == bytes(range(256)) * 4


def test_rerun_slot_held_until_api_reports_finished(studio, media_api, monkeypatch):
    """다시 만들기 동시 상한(2)은 화면 폴링·TTL 이 아니라 API 가 끝났다고 할 때까지 슬롯을 잡는다(검토 D1). 404 는 TTL 뒤, 안 닿으면 상한 시간 뒤에 풀린다."""
    from dabwayo.studio import live
    from dabwayo.studio.media_client import MediaError
    base, live_dir = studio
    _rerun_job(live_dir)
    states, orig = {}, live.media_client.job

    def fake_job(j):
        if j in states:
            v = states[j]
            if isinstance(v, Exception):
                raise v
            return v
        if j in live._reruns:
            raise MediaError(404, "unknown job")
        return orig(j)
    monkeypatch.setattr(live.media_client, "job", fake_job)
    monkeypatch.setattr(live.media_client, "submit", lambda *a, **k: {})
    live._reruns.clear()

    def go():
        return live.rerun("abc123", {"shots": [[0, 2]]})
    ids = []
    for _ in range(2):
        st, p = go()
        assert st == 202
        ids.append(p["job_id"])
        states[p["job_id"]] = {"status": "running"}
    assert go()[0] == 429
    live.rerun_status(ids[0])                                    # 화면이 폴링해 /live/<id> 로 넘어가도(state exited) 슬롯은 그대로
    assert live._reruns[ids[0]]["state"] == "exited" and go()[0] == 429
    states[ids[0]] = {"status": "done", "exit": {"state": "exited"}}
    st, p = go()
    assert st == 202                                              # 끝난 만큼만 풀림
    states[p["job_id"]] = MediaError(502, "unreachable")          # API 가 안 닿으면 상한 시간 전엔 붙잡음
    assert go()[0] == 429
    del states[ids[1]]                                            # API 가 모름(404) + TTL 지남 → 풀림
    live._reruns[ids[1]]["at"] -= live.RERUN_SLOT_TTL_S + 1
    assert go()[0] == 202
    for k in list(live._reruns):                                  # API 가 계속 running 만 답하는 고아 작업 — 상한 시간 뒤엔 풀림(재검토)
        states[k] = {"status": "running"}
        live._reruns[k]["slot"] = True
        live._reruns[k]["at"] -= live.RERUN_SLOT_MAX_S + 1
    assert go()[0] == 202


@pytest.mark.parametrize("errs,want", [
    ([502, 503], "done"),        # API 재시작·일시 불통은 마감까지 다시 묻는다(검토 D3 — 바로 그만두면 실행기는 도는데 자리만 풀림)
    ([404], "done"),
    ([401], 401),                # 인증 오류는 다시 물어도 소용없음 — 그대로 올림
])
def test_shim_wait_survives_transient_status_errors(monkeypatch, errs, want):
    from dabwayo.studio import contract_shim
    from dabwayo.studio.media_client import MediaError
    seq = [MediaError(s, "x") for s in errs] + [{"status": "done"}]

    def fake_job(_j):
        v = seq.pop(0)
        if isinstance(v, Exception):
            raise v
        return v
    monkeypatch.setattr(contract_shim.media_client, "job", fake_job)
    monkeypatch.setenv("DABWAYO_MEDIA_POLL_S", "0.01")
    if isinstance(want, int):
        with pytest.raises(MediaError) as ei:
            contract_shim._wait("abc123", 5)
        assert ei.value.status == want
    else:
        assert contract_shim._wait("abc123", 5)["status"] == want
