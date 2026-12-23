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
DABWAYO_LIVE_STALE_S(900, 이만큼 갱신 없으면 stale 로 흐름을 닫음), DABWAYO_LIVE_MAX_S(3600).
경계: 읽기 + cancel.req 한 파일 쓰기만. 작업을 새로 실행하지 않는다.
"""
from __future__ import annotations

import json
import os
import re
import time

JOB_RX = re.compile(r"^[0-9a-f]{6,32}$")
REL_RX = re.compile(r"^(frames/)?[A-Za-z0-9_.-]{1,120}$")
MIME = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp",
        ".mp4": "video/mp4", ".webm": "video/webm", ".wav": "audio/wav", ".mp3": "audio/mpeg",
        ".flac": "audio/flac", ".json": "application/json"}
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
        if time.time() - last_ping >= 15:
            last_ping = time.time()
            yield b": keepalive\n\n"
        time.sleep(poll)
