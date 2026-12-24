"""Studio /live — 진행 이벤트 계약을 읽는 실시간 작업 화면(SSE·파일·Range·취소·경로 막기)."""
import json
import os
import threading
import time
import urllib.error
import urllib.request

import pytest


@pytest.fixture
def studio(tmp_path, monkeypatch):
    live_dir = tmp_path / "live"
    live_dir.mkdir()
    monkeypatch.setenv("DABWAYO_LIVE_DIR", str(live_dir))
    monkeypatch.setenv("DABWAYO_LIVE_POLL_S", "0.05")
    from http.server import ThreadingHTTPServer
    from dabwayo.studio import server
    srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield "http://127.0.0.1:%d" % srv.server_address[1], live_dir
    srv.shutdown()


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


def test_sse_follows_appends_and_waits_for_half_line(studio, monkeypatch):
    """쓰는 쪽이 줄을 반쯤 쓴 순간에도 깨진 이벤트를 내보내지 않고, 줄이 끝나면 이어서 보낸다.
    기다리는 동안 이름 붙은 ping 이벤트(id 없음)를 보내 화면이 연결이 살아 있는지 안다(재시작 뒤 멈춤 재발 막기)."""
    monkeypatch.setenv("DABWAYO_LIVE_PING_S", "0.1")
    base, live_dir = studio
    d = _job(live_dir, "abc456", EVENTS[:2])
    got = {}

    def reader():
        got["text"] = _get(base + "/api/live/abc456/events")[2].decode()
    t = threading.Thread(target=reader)
    t.start()
    time.sleep(0.3)
    line = json.dumps({"seq": 3, "type": "log", "msg": "반쯤"}, ensure_ascii=False).encode()
    with open(d / "events.jsonl", "ab") as f:
        f.write(line[:-4])
        f.flush()
        time.sleep(0.3)
        f.write(line[-4:] + b"\n" + json.dumps({"seq": 4, "type": "done"}).encode() + b"\n")
    t.join(10)
    ids = [int(x[4:]) for x in got["text"].splitlines() if x.startswith("id: ")]
    assert ids == [1, 2, 3, 4] and "반쯤" in got["text"]
    assert "event: ping\ndata: {}\n\n" in got["text"] and "id: 0" not in got["text"]


def test_sse_closes_stale_job(studio, monkeypatch):
    base, live_dir = studio
    d = _job(live_dir, "dead99", EVENTS[:2])
    old = time.time() - 3600
    os.utime(d / "events.jsonl", (old, old))
    monkeypatch.setenv("DABWAYO_LIVE_STALE_S", "60")
    text = _get(base + "/api/live/dead99/events")[2].decode()
    assert '"type": "stale"' in text and "id: 2" in text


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
    assert _get(base + "/live-files/abc123/out.mp4", {"Range": "bytes=5-3"})[0] == 200      # 거꾸로 된 범위는 무시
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


def test_disabled_without_live_dir(studio, monkeypatch):
    base, _ = studio
    monkeypatch.delenv("DABWAYO_LIVE_DIR")
    assert json.loads(_get(base + "/api/live/jobs")[2]) == {"enabled": False, "jobs": []}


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


@pytest.mark.parametrize("shots,status,kind,cmd,want", [
    ([[0, 2], [2, 3.5], [6, 9]], "done", "edit.autocut", True, 202),     # 맞닿은 구간은 이어서 넘김
    ([[0, 2], [1.5, 3]], "done", "edit.autocut", True, 400),              # 겹침
    ([[0, 12]], "done", "edit.autocut", True, 400),                       # 원본보다 김
    ([], "done", "edit.autocut", True, 400),                              # 빈 목록
    ([[0, "2"]], "done", "edit.autocut", True, 400),                      # 숫자 아님
    ([[float("nan"), 5]], "done", "edit.autocut", True, 400),             # NaN·Infinity(JSON 리터럴)도 거부
    ([[0, float("inf")]], "done", "edit.autocut", True, 400),
    ([[0, 2]], "running", "edit.autocut", True, 409),                     # 끝난 작업만
    ([[0, 2]], "done", "speech.tts", True, 409),                          # 자동 컷만
    ([[0, 2]], "done", "edit.autocut", False, 501),                       # 런처가 명령을 안 주면 꺼짐
])
def test_rerun_validates_and_hands_ids_to_runner(studio, tmp_path, monkeypatch, shots, status, kind, cmd, want):
    """다시 만들기: 다봐요는 작업 id·고친 shots·새 id 만 계약 실행기에 넘긴다(원본 경로는 넘기지 않음)."""
    base, live_dir = studio
    _rerun_job(live_dir, status=status, kind=kind)
    argv_file = tmp_path / "argv.json"
    fake = tmp_path / "fake_runner.py"
    fake.write_text("import json,sys; json.dump(sys.argv[1:], open(%r,'w')); print(json.dumps({'ok': True}))" % str(argv_file))
    if cmd:
        monkeypatch.setenv("DABWAYO_LIVE_RERUN_CMD", json.dumps([__import__("sys").executable, str(fake), "run"]))
    else:
        monkeypatch.delenv("DABWAYO_LIVE_RERUN_CMD", raising=False)
    req = urllib.request.Request(base + "/api/live/abc123/rerun", data=json.dumps({"shots": shots}).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            st, body = r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        st, body = e.code, json.loads(e.read())
    assert st == want, body
    if want != 202:
        return
    new = body["job_id"]
    assert body["href"] == "/live/" + new and body["out_duration"] == 6.5
    for _ in range(100):
        rs = json.loads(_get(base + "/api/live/rerun/" + new)[2])
        if rs["state"] == "exited":
            break
        time.sleep(0.05)
    assert rs["state"] == "exited" and rs["rc"] == 0 and "error" not in rs
    argv = json.loads(argv_file.read_text())
    assert argv == ["run", "edit.autocut", "--from-job", "abc123", "--shots", "0.000-3.500,6.000-9.000", "--job-id", new,
                    "--requester", "dabwayo-studio"]
    assert "/x/src.mp4" not in " ".join(argv)
    assert _get(base + "/api/live/rerun/ffffff")[0] == 404


_PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="


@pytest.mark.parametrize("path,body,headers,fail,want,ctype,args,absent", [
    ("/contract/v1/audio/speech", {"input": "안녕", "voice": "v1", "response_format": "mp3", "model": "x"}, {}, False,
     200, "audio/mpeg", ["speech.tts", "--input=안녕", "--voice=v1"], ["--model"]),             # OpenAI 호환 — model 은 안 넘김
    ("/contract/synthesize", {"text": "안녕", "voice": "ko-KR-SunHiNeural"}, {}, False,
     200, "audio/mpeg", ["speech.tts", "--input=안녕"], ["--voice"]),                               # 옛 계약 — 기본 mp3, edge 목소리 이름은 버림
    ("/contract/synthesize", {"text": "안녕", "voice": "sohee", "format": "wav"}, {}, False,
     200, "audio/wav", ["speech.tts", "--input=안녕", "--voice=sohee"], []),                         # 엔진 목소리는 넘기고 형식은 요청대로
    ("/contract/synthesize", {"text": "안녕", "voice": "소희", "format": "wav"}, {}, False,
     200, "audio/wav", ["speech.tts", "--input=안녕", "--voice=소희"], []),                           # 한글 화자도 응답 머리가 안 깨짐
    ("/contract/generate", {"prompt": "boat", "mode": "i2v", "image_b64": _PNG, "num_frames": 49, "width": 512.0}, {}, False,
     200, "video/mp4", ["gen.video", "--input=boat", "--width=512", "--frames=49"], []),
    ("/contract/v1/audio/speech", {"input": "--engine=paid-x"}, {}, False,
     200, "audio/wav", ["speech.tts", "--input=--engine=paid-x"], ["--engine"]),                       # 글이 옵션이 되지 않음
    ("/contract/generate", {"prompt": "boat"}, {"X-Forwarded-For": "100.1.2.3"}, False, 403, None, None, None),   # tailscale 앞단 거친 요청
    ("/contract/v1/audio/speech", {"input": " "}, {}, False, 400, None, None, None),
    ("/contract/generate", {"prompt": "boat", "num_frames": True}, {}, False, 400, None, None, None),
    ("/contract/v1/audio/speech", {"input": "a"}, {}, True, 502, None, None, None),                        # 모든 엔진 실패
    ("/contract/v1/audio/speech", {"input": "a"}, {"Content-Type": "text/plain"}, False, 415, None, None, None),  # 브라우저 단순 요청 막음
    ("/contract/generate", {"prompt": "boat"}, {"Origin": "https://evil.example"}, False, 403, None, None, None),  # 다른 사이트의 JSON fetch
    ("/contract/generate", {"prompt": "boat"}, {"Sec-Fetch-Site": "same-origin"}, False, 403, None, None, None),   # Origin 없는 브라우저 요청
])
def test_contract_shim_routes(studio, tmp_path, monkeypatch, path, body, headers, fail, want, ctype, args, absent):
    """옛 provider 두 개 대신: 다봐요 MCP 의 원격 TTS·영상 주소가 계약 실행기로 이어진다(항목 1260 S3)."""
    base, live_dir = studio
    argv_file = tmp_path / "argv.json"
    fake = tmp_path / "fake_runner.py"
    fake.write_text(
        "import json,os,sys\na=sys.argv[1:]; json.dump(a, open(%r,'w'))\n"
        "if %r: print(json.dumps({'ok': False, 'error': 'boom'})); sys.exit(1)\n"
        "out=[x for x in a if x.startswith('--out=')][0][6:]; os.makedirs(os.path.dirname(out), exist_ok=True); open(out,'wb').write(b'BYTES')\n"
        "if out.endswith('.wav'):\n import wave\n w=wave.open(out,'wb'); w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(b'\\x00\\x01'*1600); w.close()\n"
        "v=[x[8:] for x in a if x.startswith('--voice=')]\n"
        "print(json.dumps({'ok': True, 'out': out, 'engine': 'eng', 'voice': v[0] if v else ''}))\n" % (str(argv_file), fail))
    monkeypatch.setenv("DABWAYO_LIVE_RERUN_CMD", json.dumps([__import__("sys").executable, str(fake), "run"]))
    monkeypatch.setenv("DABWAYO_OUTPUT", str(tmp_path / "out"))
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
        return
    assert h["Content-Type"] == ctype
    out_arg = [x for x in json.loads(argv_file.read_text()) if x.startswith("--out=")][0]
    if ctype.startswith("audio/"):                                      # 엔진에는 늘 wav, mp3 는 shim 이 바꿈(wav 만 내는 폴백도 경로에 남게)
        assert out_arg.endswith("speech.wav")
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
    argv = json.loads(argv_file.read_text())
    assert argv[:len(args) + 1] == ["run"] + args and not [x for x in argv for a in absent if x.split("=")[0] == a]
    assert argv[-4:-1] == ["--job-id", argv[-3], "--requester"] and argv[-1] == "dabwayo-mcp"
    out = [x for x in argv if x.startswith("--out=")][0][6:]
    assert out.startswith(str(live_dir / argv[-3]) + os.sep)                                 # 결과는 그 작업의 /live 폴더 안
    if "image_b64" in body:
        img = [x for x in argv if x.startswith("--image=")][0][8:]
        assert open(img, "rb").read()[:4] == b"\x89PNG" and img.startswith(str(tmp_path / "out" / "contract_inputs"))
    st, _, hb = _get(base + "/contract/health")
    assert st == 200 and json.loads(hb)["ok"] is True
    opt = urllib.request.Request(base + path, method="OPTIONS", headers={"Origin": "https://evil.example"})
    with pytest.raises(urllib.error.HTTPError, match="403"):
        urllib.request.urlopen(opt, timeout=5)                                                   # 사전 확인 통과 안 함
