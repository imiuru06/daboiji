"""Live job progress for Studio (/live) — AIStack 미디어 API(HTTP)로 진행 이벤트·결과를 읽어 실시간으로 그린다.

예전엔 작업 폴더({DABWAYO_LIVE_DIR}/<job>/)를 직접 읽고 계약 실행기를 subprocess 로 불렀다. 지금은 AIStack 과의 연결이
HTTP 하나다(media_client.py — 값 DABWAYO_MEDIA_API·DABWAYO_MEDIA_TOKEN_FILE·DABWAYO_MEDIA_CALLER, 명세 docs/media-api.md):
  GET  /v1/jobs · /v1/jobs/<id>            목록·상태(job.json + files[])
  GET  /v1/jobs/<id>/events                SSE — 이 서버가 그대로 이어 준다(Last-Event-ID 포함)
  GET  /v1/jobs/<id>/files/<rel>           결과·프레임·보고서 — Range 를 그대로 전달
  POST /v1/jobs · /v1/jobs/<id>/cancel     작업 제출·취소
이벤트 type ∈ queued·stage·progress·frame·log·shots·done·error·cancelled (+ timeline·waveform·ai_step 등 화면 어휘).
브라우저 주소(/api/live/*·/live-files/*)는 그대로다 — 토큰은 이 서버 안에서만 쓰고 화면으로 나가지 않는다.
API 가 꺼져 있으면 화면은 그대로 뜨고(목록은 오류 한 줄), 작업을 요청하는 곳(다시 만들기·계약 shim)만 분명한 오류를 돌려준다.
경계: 「다시 만들기」는 작업을 직접 돌리지 않고 API 에 종류·작업 id·고친 shots·새 id 만 넘긴다(원본 경로는 실행기가
끝난 작업의 보고서에서 찾는다 — 다봐요는 경로를 모른다).
"""
from __future__ import annotations

import json
import math
import re
import secrets
import threading
import time

from . import media_client
from .media_client import MediaError

JOB_RX = re.compile(r"^[0-9a-f]{6,32}$")
TERMINAL = ("done", "error", "cancelled")
FILE_HEADERS = ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges")


def enabled():
    return media_client.enabled()


def _err(e):
    """MediaError → (화면에 줄 상태, 분명한 오류). 연결 실패·꺼짐은 그대로 502·501, 모르는 작업은 404."""
    status = e.status if e.status in (400, 404, 409, 413, 416, 429, 501, 503) else 502
    return status, {"error": e.msg}


def list_jobs(limit=40):
    if not enabled():
        return {"enabled": False, "jobs": []}
    try:
        d = media_client.jobs(limit)
    except MediaError as e:
        return {"enabled": True, "jobs": [], "error": e.msg}
    return {"enabled": True, "jobs": d.get("jobs") or []}


def get_job(job):
    """작업 상태 (status, payload). 모르는 작업 404, API 꺼짐 501·502."""
    if not JOB_RX.match(job or ""):
        return 404, {"error": "unknown job"}
    try:
        j = media_client.job(job)
    except MediaError as e:
        return _err(e)
    if j.get("status") in ("accepted", "failed") and "kind" not in j:
        return 404, {"error": "unknown job"}     # 제출만 되고 작업 폴더가 아직 없음(또는 폴더 전에 실행기가 끝남) — 화면은 rerun 상태를 묻는다
    return 200, j


def cancel(job):
    if not JOB_RX.match(job or ""):
        return 404, {"error": "unknown job"}
    try:
        return 200, media_client.cancel(job)
    except MediaError as e:
        return _err(e)


def relay(handler, path, fwd=()):
    """API 응답을 브라우저로 그대로 이어 준다(파일 Range·SSE). 돌려줌 True=보냄. 못 열면 오류 응답을 내고 True.
    fwd = 브라우저 요청에서 API 로 넘길 머리 이름(Range·Last-Event-ID)."""
    hdrs = {k: handler.headers.get(k) for k in fwd if handler.headers.get(k)}
    try:
        r = media_client.open_url("GET" if handler.command != "HEAD" else "HEAD", path, headers=hdrs, timeout=60)
    except MediaError as e:
        status, payload = _err(e)
        handler._send(404 if status == 404 else status, payload)
        return True
    try:
        handler.send_response(r.status)
        for k in FILE_HEADERS + ("Cache-Control", "X-Accel-Buffering"):
            if r.headers.get(k):
                handler.send_header(k, r.headers[k])
        handler.send_header("X-Content-Type-Options", "nosniff")   # 자막 등 글 파일을 브라우저가 HTML 로 짐작하지 않게
        handler.end_headers()
        if handler.command == "HEAD":
            return True
        while True:
            chunk = r.read1(65536) if hasattr(r, "read1") else r.read(65536)
            if not chunk:
                break
            handler.wfile.write(chunk)
            handler.wfile.flush()
    except (BrokenPipeError, ConnectionResetError, OSError):
        pass                                   # 탭을 닫음·API 가 끊음 — 화면은 Last-Event-ID 로 다시 붙는다
    finally:
        r.close()
        handler.close_connection = True
    return True


def stream_events(handler, job):
    from urllib.parse import parse_qs, urlparse
    path = "/v1/jobs/%s/events" % job
    after = (parse_qs(urlparse(handler.path).query).get("after") or [""])[0]
    if after.isdigit():
        path += "?after=" + after
    return relay(handler, path, fwd=("Last-Event-ID",))


def stream_file(handler, job, rel):
    from urllib.parse import quote
    return relay(handler, "/v1/jobs/%s/files/%s" % (job, quote(rel, safe="/")), fwd=("Range",))


# ── 사람 개입: 고친 shots 로 다시 만들기 ─────────────────────────────
RERUN_KINDS = ("edit.autocut",)
RERUN_MAX_SHOTS = 500
RERUN_MAX_RUNNING = 2
RERUN_SLOT_TTL_S = 120       # API 가 그 작업을 모른다(404)면 이 시간 뒤 슬롯을 푼다(맡기다 실패한 흔적)
RERUN_SLOT_MAX_S = 3600      # API 가 안 닿아 상태를 모를 때 슬롯을 붙잡아 두는 상한
_reruns = {}                 # 새 job_id → {"state": starting|exited, "rc", "out"} — 작업 폴더가 생기기 전 화면이 묻는다
_rerun_lock = threading.Lock()


def clean_shots(shots, limit=None):
    """[[s,e],…] → 정렬·맞닿은 구간 이음. 겹침·음수·빈 구간·너무 많음은 ValueError."""
    if not isinstance(shots, list) or not 0 < len(shots) <= RERUN_MAX_SHOTS:
        raise ValueError("shots 는 1~%d개 [s,e] 목록" % RERUN_MAX_SHOTS)
    out = []
    for p in sorted(shots, key=lambda x: x[0] if isinstance(x, (list, tuple)) and x else 0):
        if not (isinstance(p, (list, tuple)) and len(p) == 2 and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in p)):
            raise ValueError("shots 항목은 [s,e] 숫자 둘")
        s, e = round(float(p[0]), 3), round(float(p[1]), 3)
        if not (math.isfinite(s) and math.isfinite(e)) or s < 0 or e - s < 0.05 or (limit and e > limit + 0.05):
            raise ValueError("구간이 잘못됨: %s–%s" % (s, e))
        if out and s < out[-1][1] - 1e-3:
            raise ValueError("구간이 겹침: %s–%s" % (s, e))
        if out and s <= out[-1][1] + 1e-3:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return out


def _src_duration(j):
    """끝난 작업 상태의 files 에서 *.report.json 의 duration_src. 없으면 None."""
    for n in sorted(j.get("files") or []):
        if n.endswith(".report.json"):
            try:
                v = json.loads(media_client.read_file(j["job_id"], n, timeout=15).decode("utf-8")).get("duration_src")
                return float(v) if v else None
            except (MediaError, ValueError, TypeError):
                return None
    return None


def rerun(job, body):
    """끝난 작업의 shots 를 사람이 고쳐 같은 계약으로 새 작업을 띄운다(API 제출). 돌려줌 (status, payload)."""
    if not JOB_RX.match(job or ""):
        return 404, {"error": "unknown job"}
    if not enabled():
        return 501, {"error": "다시 만들기 꺼짐(DABWAYO_MEDIA_API 없음)"}
    st, j = get_job(job)
    if st != 200:
        return st, j
    if j.get("kind") not in RERUN_KINDS or j.get("status") != "done":
        return 409, {"error": "끝난 %s 작업만 다시 만들 수 있음" % "·".join(RERUN_KINDS)}
    try:
        shots = clean_shots((body or {}).get("shots"), _src_duration(j))
    except ValueError as e:
        return 400, {"error": str(e)}
    _refresh_slots()
    with _rerun_lock:
        if len(_reruns) > 200:   # 끝난 기록·오래 묵은 starting 기록은 오래된 것부터 버림(화면은 작업 폴더가 생기면 더 묻지 않음)
            now = time.time()
            for k in [k for k, r in _reruns.items() if r["state"] == "exited" or now - r.get("at", now) >= RERUN_SLOT_MAX_S][:100]:
                del _reruns[k]
        if sum(1 for r in _reruns.values() if r.get("slot")) >= RERUN_MAX_RUNNING:
            return 429, {"error": "다시 만들기가 이미 %d개 도는 중" % RERUN_MAX_RUNNING}
        new = secrets.token_hex(6)
        _reruns[new] = {"state": "starting", "rc": None, "out": "", "from": job, "at": time.time(), "slot": True}
    try:
        media_client.submit(j["kind"], {"from_job": job, "shots": ",".join("%.3f-%.3f" % (s, e) for s, e in shots)},
                            job_id=new, requester="dabwayo-studio")
    except MediaError as e:
        with _rerun_lock:
            _reruns[new].update(state="exited", rc=-1, out=e.msg[:300], slot=False)
        status, payload = _err(e)
        return status, {"error": "실행기에 못 맡김: %s" % e.msg}
    with _rerun_lock:
        _reruns[new].update(state="starting", submitted=True)      # 폴더가 생기거나 실패할 때까지 starting — 동시 상한이 옛날처럼 걸림
    return 202, {"ok": True, "job_id": new, "href": "/live/" + new, "shots": len(shots),
                 "out_duration": round(sum(e - s for s, e in shots), 3)}


def _refresh_slots():
    """슬롯(slot)은 화면이 폴링하는지와 무관하게 API 가 그 작업을 끝났다고 할 때까지 잡는다(옛 동작: 실행기 프로세스가 끝날 때까지).
    API 가 모르는 작업(404)은 TTL, 안 닿으면(그 밖 오류) 상한 시간까지 붙잡는다."""
    with _rerun_lock:
        todo = [(k, r.get("at", 0)) for k, r in _reruns.items() if r.get("slot")]
    now = time.time()
    for k, at in todo:
        try:
            j = media_client.job(k)
        except MediaError as e:
            if e.status == 404 and now - at >= RERUN_SLOT_TTL_S:
                free = True
            elif e.status != 404 and now - at >= RERUN_SLOT_MAX_S:
                free = True
            else:
                free = False
        else:
            # API 가 「아직 running」만 답해도(실행기가 API 재시작 뒤 끝 이벤트 없이 죽은 고아 작업) 상한 시간 뒤엔 푼다
            free = (j.get("status") in TERMINAL or j.get("status") == "failed" or (j.get("exit") or {}).get("state") == "exited"
                    or now - at >= RERUN_SLOT_MAX_S)
        if free:
            with _rerun_lock:
                if k in _reruns:
                    _reruns[k]["slot"] = False


def rerun_status(new):
    """새 작업이 폴더를 만들기 전 화면이 묻는다 — API 의 상태(accepted·failed)를 예전 모양(starting·exited)으로."""
    with _rerun_lock:
        r = dict(_reruns.get(new) or {})
    if not r:
        return 404, {"error": "unknown rerun"}
    if r["state"] in ("submitted", "starting"):
        try:
            j = media_client.job(new)
        except MediaError as e:
            if e.status == 404:
                j = {"status": "accepted"}
            else:
                return 200, {"state": "starting", "rc": None, "from": r.get("from")}   # API 가 잠깐 안 닿아도 화면은 계속 기다린다
        if j.get("status") == "failed" or (j.get("exit") or {}).get("rc") not in (None, 0):
            ex = j.get("exit") or {}
            r.update(state="exited", rc=ex.get("rc", -1), out=str(j.get("error") or ex.get("error") or ""))
        elif j.get("status") in ("accepted",):
            r["state"] = "starting"
        else:
            r.update(state="exited", rc=0)       # 폴더가 생겼으면 화면은 /live/<id> 로 넘어간다
        with _rerun_lock:                        # 끝난 것은 표에도 반영 — 동시 상한·정리가 맞게
            if new in _reruns and r["state"] == "exited":
                _reruns[new].update(state="exited", rc=r.get("rc"), out=r.get("out", ""))
    if r["state"] == "exited" and r["rc"] not in (0, None):
        last = (r["out"].strip().splitlines() or [""])[-1]
        try:
            d = json.loads(last)
            last = (d.get("error") if isinstance(d, dict) else None) or last
        except ValueError:
            pass
        r["error"] = re.sub(r"/[^\s:,)]+/([^/\s:,)]+)", r"…/\1", str(last))[:300]   # 화면엔 경로 대신 파일 이름만
    r.pop("out", None)
    return 200, r
