"""/live 재발 시험(브라우저) — 작업 도중 studio 가 재시작돼도 화면이 끝까지 따라가는가.

12-24 원인: studio 재시작 중 EventSource 가 다시 붙으면 앞단 프록시(tailscale serve)가 502 를 주고,
EventSource 는 200 이 아닌 답이면 영영 닫힌다 → 화면이 render 도중 멈춤(오류 표시 없음).
이 시험은 같은 모양을 만든다: 백엔드가 죽어 있으면 502 를 주는 작은 프록시 뒤에 studio 를 두고,
이벤트를 흘리는 도중 studio 를 죽였다 다시 띄운 뒤, 휴대폰 흉내 Chrome(tests/browser/cdp_scenario.mjs)이 「완료」까지 가는지 본다.

사용: python3 tests/browser/live_restart_check.py --python <다봐요 venv python> [--code <다봐요 소스 뿌리>]
  rc 0 = 완료까지 따라감, rc 1 = 멈춤. pytest 묶음 밖(Chrome·node 필요) — /live 흐름 코드를 고칠 때 돌린다.
"""
import argparse
import http.client
import http.server
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def proxy(listen, backend):
    """tailscale serve 처럼: 백엔드가 안 받으면 502, 받으면 흘려보냄(SSE 도 조각마다)."""
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            try:
                c = http.client.HTTPConnection("127.0.0.1", backend, timeout=60)
                c.request("GET", self.path, headers={k: v for k, v in self.headers.items() if k.lower() != "host"})
                r = c.getresponse()
            except OSError:
                self.send_response(502)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(r.status)
            for k, v in r.getheaders():
                if k.lower() not in ("transfer-encoding", "connection", "content-length"):
                    self.send_header(k, v)
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                while True:
                    b = r.read1(65536)
                    if not b:
                        break
                    self.wfile.write(b)
                    self.wfile.flush()
            except OSError:
                pass

        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", listen), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--python", required=True)
    ap.add_argument("--code", default=os.path.normpath(os.path.join(HERE, "..", "..")))
    ap.add_argument("--timeout", type=float, default=40)
    a = ap.parse_args()
    tmp = tempfile.mkdtemp(prefix="dbw-live-restart-")
    live, job = os.path.join(tmp, "live"), "feed01"
    d = os.path.join(live, job)
    os.makedirs(d)
    back, front = free_port(), free_port()
    env = dict(os.environ, PYTHONPATH=a.code, DABWAYO_LIVE_DIR=live, DABWAYO_LIVE_POLL_S="0.1", DABWAYO_LIVE_PING_S="2",
               DABWAYO_STORE=os.path.join(tmp, "store"), DABWAYO_OUTPUT=os.path.join(tmp, "out"))
    start = lambda: subprocess.Popen([a.python, "-m", "dabwayo.studio.server", "--port", str(back), "--host", "127.0.0.1"],  # noqa: E731
                                     cwd=a.code, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    studio = start()
    proxy(front, back)
    ready = lambda: subprocess.run(["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", "http://127.0.0.1:%d/live" % back],  # noqa: E731
                                   capture_output=True, text=True).stdout == "200"
    for _ in range(100):
        if ready():
            break
        time.sleep(0.1)
    n = 40
    evs = [{"type": "queued"}, {"type": "stage", "stage": "render"}, {"type": "timeline", "duration": 80.0, "out_duration": 2.0 * n}]
    evs += [{"type": "clip_placed", "i": i, "src_s": 2.0 * i, "src_e": 2.0 * i + 2, "out_at": 2.0 * i, "dur": 2.0, "out_pos_s": 2.0 * i + 2,
             "pct": 100.0 * (i + 1) / n} for i in range(n)]
    evs += [{"type": "done", "msg": "끝"}]
    with open(os.path.join(d, "job.json"), "w") as f:
        json.dump({"job_id": job, "kind": "edit.autocut", "status": "running", "pct": 0}, f)

    def feed():
        time.sleep(2.5)                                  # 화면이 먼저 붙게
        for k, ev in enumerate(evs, 1):
            ev = dict(ev, seq=k, at=time.strftime("%Y-%m-%dT%H:%M:%S+09:00"), job_id=job, kind="edit.autocut")
            with open(os.path.join(d, "events.jsonl"), "a", encoding="utf-8") as f:
                f.write(json.dumps(ev, ensure_ascii=False) + "\n")
            time.sleep(0.25)
        with open(os.path.join(d, "job.json"), "w") as f:
            json.dump({"job_id": job, "kind": "edit.autocut", "status": "done", "pct": 100}, f)

    def restart():
        nonlocal studio
        time.sleep(6)                                    # render 도중
        studio.kill()
        studio.wait()
        time.sleep(3)                                    # 그동안 프록시는 502
        studio = start()
    threading.Thread(target=feed, daemon=True).start()
    threading.Thread(target=restart, daemon=True).start()
    scen = os.path.join(tmp, "scen.json")
    with open(scen, "w") as f:
        json.dump({"every_ms": 5000, "height": 844, "steps": [
            {"goto": "http://127.0.0.1:%d/live/%s" % (front, job)}, {"wait": 500},
            {"until": {"js": "document.getElementById('status').textContent==='완료'", "timeout": a.timeout * 1000}},
            {"eval": "JSON.stringify({st:document.getElementById('status').textContent,n:document.getElementById('tlNote').textContent,"
                     "log:document.getElementById('log').textContent.slice(-300)})"}]}, f)
    out = subprocess.run(["node", os.path.join(HERE, "cdp_scenario.mjs"), scen, os.path.join(tmp, "shots")],
                         capture_output=True, text=True, timeout=a.timeout + 60).stdout
    studio.kill()
    line = [x for x in out.splitlines() if x.startswith("eval ")][-1]
    try:
        res = json.loads(json.loads(line[5:]))
    except (ValueError, TypeError):
        res = {"st": "?", "n": "", "raw": out[-400:]}
    ok = res["st"] == "완료" and res["n"].startswith("%d " % n)
    print(json.dumps(dict(res, ok=ok), ensure_ascii=False))
    shutil.move(tmp, tmp + ("-ok" if ok else "-stuck"))   # 지우지 않음(증거 — 캡처·이벤트)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
