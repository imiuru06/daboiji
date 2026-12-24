"""시험이 실제 저장소(.vf_projects·output)에 쓰지 않게 — 항목 1260.

dabwayo.service 는 import 때 DABWAYO_STORE·DABWAYO_OUTPUT(없으면 cwd/.vf_projects)를 정한다.
다봐요 체크아웃을 cwd 로 시험을 돌리면 test_storyboards 등이 라이브 저장소에 프로젝트를 남겼다
(2026-12-23 23:5x 「reuse」 등 34개). 그래서 어떤 시험 모듈보다 먼저 임시 폴더를 가리킨다.
"""
import os
import tempfile

_ROOT = tempfile.mkdtemp(prefix="dabwayo-test-")
os.environ["DABWAYO_STORE"] = os.path.join(_ROOT, "store")
os.environ["DABWAYO_OUTPUT"] = os.path.join(_ROOT, "output")
os.makedirs(os.environ["DABWAYO_OUTPUT"], exist_ok=True)


# ── AIStack 미디어 API 를 흉내 내는 가짜(시험 공용) — 다봐요는 AIStack 코드를 모른다(독립 저장소), 계약은 docs/media-api.md ──
import json  # noqa: E402
import threading  # noqa: E402

import pytest  # noqa: E402

TOKEN = "tok-for-tests"


class FakeMediaApi:
    """AIStack 미디어 API(host/lib/media_api.py)의 계약만 흉내 내는 가짜 서버 — 작업 폴더 하나(live_dir)를 읽어 같은 모양으로 답한다.
    다봐요 시험은 AIStack 코드를 모른다(독립 저장소) — 명세는 docs/media-api.md."""

    def __init__(self, live_dir):
        self.live_dir, self.submits, self.seen, self.mode = live_dir, [], [], "done"
        self.failed = {}                       # 폴더 전에 끝난 작업 id → 오류
        outer = self
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import re as _re

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, st, obj):
                b = json.dumps(obj, ensure_ascii=False).encode()
                self.send_response(st)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def _route(self):
                path = self.path.split("?")[0]
                q = dict(x.split("=") for x in self.path.split("?")[1].split("&")) if "?" in self.path else {}
                if path == "/v1/health":
                    return self._json(200, {"ok": True})
                outer.seen.append((self.command, path, self.headers.get("X-Media-Caller"), self.headers.get("Authorization") == "Bearer " + TOKEN,
                                   self.headers.get("Range"), self.headers.get("Last-Event-ID")))
                if self.headers.get("X-Media-Caller") != "dabwayo" or self.headers.get("Authorization") != "Bearer " + TOKEN:
                    return self._json(401, {"error": "호출자 토큰이 필요"})
                if path == "/v1/jobs" and self.command == "GET":
                    ds = sorted((d for d in live_dir.iterdir() if d.is_dir()), key=lambda d: d.stat().st_mtime, reverse=True)
                    return self._json(200, {"enabled": True, "jobs": [json.loads((d / "job.json").read_text()) for d in ds[:int(q.get("limit", 40))]]})
                if path == "/v1/jobs" and self.command == "POST":
                    body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                    outer.submits.append(body)
                    return self._json(*outer.on_submit(body))
                m = _re.match(r"^/v1/jobs/([0-9a-f]{6,32})(?:/(events|cancel|files/(.+)))?$", path)
                if not m:
                    return self._json(404, {"error": "no route"})
                job, sub, rel = m.group(1), m.group(2), m.group(3)
                d = live_dir / job
                if sub is None:
                    if not d.is_dir():
                        if job in outer.failed:
                            return self._json(200, {"job_id": job, "status": "failed", "error": outer.failed[job], "exit": {"state": "exited", "rc": 2}})
                        return self._json(200, {"job_id": job, "status": "accepted"}) if job in outer.accepted() else self._json(404, {"error": "unknown job"})
                    j = json.loads((d / "job.json").read_text())
                    j["files"] = sorted(n.name for n in d.iterdir() if n.is_file())
                    ex = d / ".exit.json"
                    if ex.exists():
                        j["exit"] = json.loads(ex.read_text())
                    return self._json(200, j)
                if not d.is_dir():
                    return self._json(404, {"error": "unknown job"})
                if sub == "cancel":
                    if json.loads((d / "job.json").read_text()).get("status") in ("done", "error", "cancelled"):
                        return self._json(409, {"error": "already finished"})
                    (d / "cancel.req").write_text("x")
                    return self._json(200, {"ok": True})
                if sub == "events":
                    after = int(self.headers.get("Last-Event-ID") or q.get("after", 0))
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(b"retry: 2000\n\n")
                    for line in (d / "events.jsonl").read_text(encoding="utf-8").splitlines():
                        ev = json.loads(line)
                        if ev["seq"] > after:
                            self.wfile.write(("id: %d\ndata: %s\n\n" % (ev["seq"], line)).encode())
                    self.wfile.write(b"event: ping\ndata: {}\n\n")
                    return
                fp = d / rel
                if not fp.is_file() or ".." in rel:
                    return self._json(404, {"error": "not found"})
                data = fp.read_bytes()
                mt = _re.match(r"bytes=(\d*)-(\d*)$", self.headers.get("Range") or "")
                st, hdr = 200, {}
                if mt and (mt.group(1) or mt.group(2)):
                    a, z = (int(mt.group(1)), int(mt.group(2) or len(data) - 1)) if mt.group(1) else (max(0, len(data) - int(mt.group(2))), len(data) - 1)
                    if a >= len(data):
                        self.send_response(416)
                        self.send_header("Content-Range", "bytes */%d" % len(data))
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    st, hdr, data = 206, {"Content-Range": "bytes %d-%d/%d" % (a, z, len(fp.read_bytes()))}, data[a:z + 1]
                ct = {".mp4": "video/mp4", ".jpg": "image/jpeg", ".srt": "text/plain; charset=utf-8", ".wav": "audio/wav", ".json": "application/json"}.get(fp.suffix)
                if not ct:
                    return self._json(404, {"error": "not found"})
                self.send_response(st)
                self.send_header("Content-Type", ct)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(len(data)))
                for k, v in hdr.items():
                    self.send_header(k, v)
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(data)

            do_GET = do_POST = do_HEAD = _route
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = "http://127.0.0.1:%d" % self.srv.server_address[1]
        self._accepted = set()

    def accepted(self):
        return self._accepted

    def on_submit(self, body):
        """mode: done = 폴더·결과를 만들고 끝남 · fail = 모든 엔진 실패 · accept = 접수만 · pre_fail = 폴더 전에 실행기가 죽음."""
        job = body.get("job_id") or "a1a1a1a1a1a1"
        if self.mode == "accept":
            self._accepted.add(job)
        elif self.mode == "pre_fail":
            self.failed[job] = "이미 있는 job_id"
        else:
            d = self.live_dir / job
            d.mkdir()
            kind = body["kind"]
            out = "result.mp4" if kind == "gen.video" else "result.wav" if kind == "speech.tts" else "autocut.mp4"
            ok = self.mode == "done"
            if ok:
                if out.endswith(".wav"):
                    import wave
                    w = wave.open(str(d / out), "wb")
                    w.setnchannels(1), w.setsampwidth(2), w.setframerate(16000), w.writeframes(b"\x00\x01" * 1600)
                    w.close()
                else:
                    (d / out).write_bytes(b"BYTES")
            (d / "events.jsonl").write_text(json.dumps({"seq": 1, "type": "queued"}) + "\n")
            (d / "job.json").write_text(json.dumps({"job_id": job, "kind": kind, "status": "done" if ok else "error", "out": out if ok else None,
                                                     "engine": "eng", "error": None if ok else "boom"}))
            ex = json.dumps({"state": "exited", "rc": 0 if ok else 1,
                             "result": {"ok": ok, "engine": "eng", "voice": (body["params"].get("voice") or ""),
                                        "error": None if ok else "boom"}})
            # 실제 서버 순서: job.json(done)이 먼저, 종료 기록(.exit.json)은 실행기가 끝난 뒤라 조금 늦다
            threading.Timer(0.15, lambda: (d / ".exit.json").write_text(ex)).start()
        return 202, {"ok": True, "job_id": job, "status": "accepted"}


@pytest.fixture
def media_api(tmp_path, monkeypatch):
    live_dir = tmp_path / "live"
    live_dir.mkdir()
    tok = tmp_path / "caller.token"
    tok.write_text(TOKEN + "\n")
    fake = FakeMediaApi(live_dir)
    monkeypatch.setenv("DABWAYO_MEDIA_API", fake.url)
    monkeypatch.setenv("DABWAYO_MEDIA_TOKEN_FILE", str(tok))
    monkeypatch.setenv("DABWAYO_MEDIA_POLL_S", "0.02")
    yield fake
    fake.srv.shutdown()


