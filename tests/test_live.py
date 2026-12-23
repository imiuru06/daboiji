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
        assert st == 200 and b"EventSource" in body and b"/ui.js" in body
    assert _get(base + "/ui.js")[0] == 200 and _get(base + "/theme.css")[0] == 200


def test_sse_streams_until_done_and_resumes(studio):
    base, live_dir = studio
    _job(live_dir, "abc123", EVENTS)
    st, h, body = _get(base + "/api/live/abc123/events")
    assert st == 200 and h["Content-Type"].startswith("text/event-stream")
    text = body.decode("utf-8")
    assert [int(x[4:]) for x in text.splitlines() if x.startswith("id: ")] == [1, 2, 3, 4] and "한글 메시지" in text
    again = _get(base + "/api/live/abc123/events", {"Last-Event-ID": "2"})[2].decode()
    assert [int(x[4:]) for x in again.splitlines() if x.startswith("id: ")] == [3, 4]


def test_sse_follows_appends_and_waits_for_half_line(studio):
    """쓰는 쪽이 줄을 반쯤 쓴 순간에도 깨진 이벤트를 내보내지 않고, 줄이 끝나면 이어서 보낸다."""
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
    theme = open(os.path.join(here, "theme.css"), encoding="utf-8").read()
    defined = set(re.findall(r"(--[\w-]+)\s*:", theme))
    for name in ("live.html", "ui.js"):
        src = open(os.path.join(here, name), encoding="utf-8").read()
        assert not re.findall(r"#[0-9a-fA-F]{3,6}\b(?![\w-])", re.sub(r"&#\d+;|'#'|\"#\"|'&#'", "", src)), name
        missing = set(re.findall(r"var\((--[\w-]+)", src)) - defined
        assert not missing, (name, missing)
