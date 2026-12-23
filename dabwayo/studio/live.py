"""Live job progress for Studio (/live) — 진행 이벤트 계약을 읽어 실시간으로 그린다.

작업 하나 = 폴더 하나  {DABWAYO_LIVE_DIR}/<job_id>/
  events.jsonl  한 줄 = 이벤트 하나(seq 증가) — /api/live/<job>/events 가 SSE 로 흘린다
  job.json      지금 상태 스냅숏(목록용)
  frames/       미리보기 프레임
  cancel.req    「취소」가 만드는 파일 — 작업을 돌리는 쪽이 단계 사이에 확인한다
이벤트 type ∈ queued·stage·progress·frame·log·shots·done·error·cancelled
(필드 seq·at·job_id·kind·engine·stage·pct·eta_s·frame·msg·shots·out).
쓰는 쪽은 엔진과 무관하다(AIStack host/lib/media_progress.py 가 기준 구현) — 어떤 엔진이든 같은 화면.

값은 환경변수(런처가 설정): DABWAYO_LIVE_DIR(없으면 기능 꺼짐), DABWAYO_LIVE_POLL_S(0.5),
DABWAYO_LIVE_STALE_S(900, 이만큼 갱신 없으면 stale 로 흐름을 닫음), DABWAYO_LIVE_MAX_S(3600),
DABWAYO_LIVE_PING_S(15, 연결 확인용 event: ping 간격 — 화면은 45초 넘게 없으면 다시 붙으므로 45 미만으로),
DABWAYO_LIVE_RERUN_CMD(JSON argv, 없으면 「다시 만들기」 꺼짐 — 아래 rerun).
경계: 읽기 + cancel.req 한 파일 쓰기. 「다시 만들기」는 작업을 직접 돌리지 않고, 런처가 준 계약 실행기 명령에
작업 id·고친 shots·새 id 만 넘긴다(원본 경로는 실행기가 끝난 작업의 보고서에서 찾는다 — 다봐요는 경로를 모른다).
"""
from __future__ import annotations

import json
import math
import os
import re
import secrets
import subprocess
import threading
import time

JOB_RX = re.compile(r"^[0-9a-f]{6,32}$")
REL_RX = re.compile(r"^(frames/)?[A-Za-z0-9_.-]{1,120}$")
MIME = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp",
        ".mp4": "video/mp4", ".webm": "video/webm", ".wav": "audio/wav", ".mp3": "audio/mpeg",
        ".flac": "audio/flac", ".json": "application/json",
        ".srt": "text/plain; charset=utf-8", ".vtt": "text/vtt; charset=utf-8"}   # 자막 작업(caption.asr) 결과 — 받기 링크
TERMINAL = ("done", "error", "cancelled")


def _env(name, default):
    return float(os.environ.get(name) or default)


def live_root():
    return os.environ.get("DABWAYO_LIVE_DIR") or None


def job_dir(job):
    root = live_root()
    if not root or not JOB_RX.match(job or ""):
        return None
    d = os.path.join(root, job)
    return d if os.path.isdir(d) and not os.path.islink(d) else None


def read_job(d):
    try:
        with open(os.path.join(d, "job.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def list_jobs(limit=40):
    root = live_root()
    if not root:
        return {"enabled": False, "jobs": []}
    try:
        names = [n for n in os.listdir(root) if JOB_RX.match(n)]
    except OSError:
        names = []
    jobs = []
    for n in names:
        d = os.path.join(root, n)
        if os.path.islink(d) or not os.path.isdir(d):
            continue
        try:
            mt = os.path.getmtime(d)
        except OSError:          # 목록 사이에 폴더가 사라짐
            continue
        jobs.append((mt, d))
    jobs.sort(key=lambda x: x[0], reverse=True)
    out = []
    for mt, d in jobs[:limit]:   # job.json 은 보여줄 것만 읽는다
        j = read_job(d)
        if j:
            out.append(j)
    return {"enabled": True, "jobs": out}


def resolve_file(job, rel):
    """작업 폴더 안 허용 확장자 파일만. 아니면 None."""
    d = job_dir(job)
    ext = os.path.splitext(rel or "")[1].lower()
    if not d or not REL_RX.match(rel or "") or ".." in rel or ext not in MIME:
        return None, None
    fp = os.path.join(d, rel)
    real, root = os.path.realpath(fp), os.path.realpath(d)
    if os.path.islink(fp) or not real.startswith(root + os.sep) or not os.path.isfile(real):
        return None, None
    return real, MIME[ext]


def cancel(job):
    d = job_dir(job)
    if not d:
        return 404, {"error": "unknown job"}
    if read_job(d).get("status") in TERMINAL:
        return 409, {"ok": False, "error": "already finished"}
    with open(os.path.join(d, "cancel.req"), "w", encoding="utf-8") as f:
        f.write(time.strftime("%Y-%m-%dT%H:%M:%S") + " studio\n")
    return 200, {"ok": True}


def sse_chunks(d, after=0, should_stop=None):
    """events.jsonl 꼬리 → SSE 조각(bytes). 끝 이벤트에서 끝내고, 갱신이 STALE_S 동안 없으면 stale 하나 보내고 끝.
    쓰는 중인 마지막 줄(멀티바이트 중간 포함)은 다음 차례에 읽는다."""
    path = os.path.join(d, "events.jsonl")
    poll, stale, max_s = _env("DABWAYO_LIVE_POLL_S", 0.5), _env("DABWAYO_LIVE_STALE_S", 900), _env("DABWAYO_LIVE_MAX_S", 3600)
    ping_s = _env("DABWAYO_LIVE_PING_S", 15)
    t0 = last_ping = time.time()
    pos = 0
    yield b"retry: 2000\n\n"
    while time.time() - t0 < max_s:
        if should_stop and should_stop():
            return
        try:
            with open(path, "rb") as f:
                f.seek(pos)
                chunk = f.read()
        except OSError:
            chunk = b""
        cut = chunk.rfind(b"\n") + 1
        pos += cut
        for raw in chunk[:cut].splitlines():
            try:
                ev = json.loads(raw.decode("utf-8"))
            except ValueError:
                continue
            seq = int(ev.get("seq") or 0)
            if seq <= after:
                continue
            after = seq
            yield ("id: %d\ndata: %s\n\n" % (seq, json.dumps(ev, ensure_ascii=False))).encode("utf-8")
            if ev.get("type") in TERMINAL:
                return
        try:
            idle = time.time() - os.path.getmtime(path)
        except OSError:
            idle = time.time() - t0
        if idle > stale:
            yield ("data: %s\n\n" % json.dumps({"type": "stale", "msg": "%d초 동안 갱신 없음" % idle},
                                               ensure_ascii=False)).encode("utf-8")
            return
        if time.time() - last_ping >= ping_s:
            last_ping = time.time()
            yield b"event: ping\ndata: {}\n\n"   # 이름 붙은 이벤트 — 화면은 이걸로 연결이 살아 있는지 안다(주석 줄은 화면에 안 보임)
        time.sleep(poll)


# ── 사람 개입: 고친 shots 로 다시 만들기 ─────────────────────────────
RERUN_KINDS = ("edit.autocut",)
RERUN_MAX_SHOTS = 500
RERUN_MAX_RUNNING = 2
_reruns = {}                 # 새 job_id → {"state": starting|exited, "rc", "out"} — 작업 폴더가 생기기 전 화면이 묻는다
_rerun_lock = threading.Lock()


def rerun_cmd():
    try:
        cmd = json.loads(os.environ.get("DABWAYO_LIVE_RERUN_CMD") or "null")
    except ValueError:
        return None
    return cmd if isinstance(cmd, list) and cmd and all(isinstance(x, str) for x in cmd) else None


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


def _src_duration(d):
    for n in sorted(os.listdir(d)):
        if n.endswith(".report.json"):
            try:
                with open(os.path.join(d, n), encoding="utf-8") as f:
                    v = json.load(f).get("duration_src")
                return float(v) if v else None
            except (OSError, ValueError, TypeError):
                return None
    return None


def rerun(job, body):
    """끝난 작업의 shots 를 사람이 고쳐 같은 계약으로 새 작업을 띄운다. 돌려줌 (status, payload)."""
    d = job_dir(job)
    if not d:
        return 404, {"error": "unknown job"}
    cmd = rerun_cmd()
    if not cmd:
        return 501, {"error": "다시 만들기 꺼짐(DABWAYO_LIVE_RERUN_CMD 없음)"}
    j = read_job(d)
    if j.get("kind") not in RERUN_KINDS or j.get("status") != "done":
        return 409, {"error": "끝난 %s 작업만 다시 만들 수 있음" % "·".join(RERUN_KINDS)}
    try:
        shots = clean_shots((body or {}).get("shots"), _src_duration(d))
    except ValueError as e:
        return 400, {"error": str(e)}
    with _rerun_lock:
        if len(_reruns) > 200:   # 끝난 기록은 오래된 것부터 버림(화면은 작업 폴더가 생기면 더 묻지 않음)
            for k in [k for k, r in _reruns.items() if r["state"] == "exited"][:100]:
                del _reruns[k]
        if sum(1 for r in _reruns.values() if r["state"] == "starting") >= RERUN_MAX_RUNNING:
            return 429, {"error": "다시 만들기가 이미 %d개 도는 중" % RERUN_MAX_RUNNING}
        new = secrets.token_hex(6)
        _reruns[new] = {"state": "starting", "rc": None, "out": "", "from": job}
    argv = cmd + [j["kind"], "--from-job", job, "--shots", ",".join("%.3f-%.3f" % (s, e) for s, e in shots),
                  "--job-id", new, "--requester", "dabwayo-studio"]
    try:
        p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             start_new_session=True)
    except OSError as e:
        with _rerun_lock:
            _reruns[new].update(state="exited", rc=-1, out=str(e)[:300])
        return 500, {"error": "실행기를 못 띄움: %s" % e}

    def _wait():
        out = p.communicate()[0] or b""
        with _rerun_lock:
            _reruns[new].update(state="exited", rc=p.returncode, out=out[-2000:].decode("utf-8", "replace"))
    threading.Thread(target=_wait, daemon=True).start()
    return 202, {"ok": True, "job_id": new, "href": "/live/" + new, "shots": len(shots),
                 "out_duration": round(sum(e - s for s, e in shots), 3)}


def rerun_status(new):
    with _rerun_lock:
        r = dict(_reruns.get(new) or {})
    if not r:
        return 404, {"error": "unknown rerun"}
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
