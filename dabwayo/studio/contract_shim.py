"""계약 shim — 다봐요 MCP 의 옛 원격 provider 주소를 AIStack 기능 계약(speech.tts·gen.video)으로 잇는다(항목 1260 S3).

옛 서비스 두 개(dabwayo-provider :18770 SDXL 하드코딩, dabwayo-tts-provider :18772 edge_tts)를 대신한다.
다봐요 MCP 런처의 DABWAYO_TTS_URL·DABWAYO_VIDEOGEN_URL 을 http://127.0.0.1:18781/contract 로 두면:
  POST /contract/v1/audio/speech  OpenAI 호환 {input, voice?, response_format?(wav·mp3·flac), instructions?, speed?}
                                  → 소리 바이트. model 은 받지만 쓰지 않는다(엔진·모델은 AIStack 설정 값).
  POST /contract/synthesize       옛 RemoteTTSProvider 계약 {text, voice?, format?(mp3 기본·wav·flac)} → 소리 바이트(옛 provider 처럼 기본 mp3).
                                  voice 는 엔진에 넘기되, 퇴역한 edge_tts 목소리 이름(ko-KR-SunHiNeural 꼴)은 버리고 엔진 기본 목소리로.
  응답 머리 X-Engine·X-Voice = 실행기 결과의 실제 엔진·화자(퍼센트 인코딩, X-Voice 빈 값 = 화자를 안 받는 엔진·기본) — 받는 쪽이 출처에 요청값 대신 이것을 적는다.
  POST /contract/generate         옛 RemoteHTTPProvider 계약 {prompt, mode, image_b64?, width, height, seed, num_frames, fps} → mp4 바이트(gen.video).
  GET  /contract/health           {"ok": true, ...}
실행은 AIStack 미디어 API(HTTP, media_client.py — DABWAYO_MEDIA_API)에 종류·값·새 작업 id 만 제출하고, 끝날 때까지 상태를 물어
결과 바이트를 받아 돌려준다. 작업은 AIStack 의 진행 기록에 남아 /live 에서 진행·미리보기가 보인다 — 다봐요 쪽엔 임시 파일이 없다.
i2v 첫 그림은 base64 로 API 에 실어 보낸다(API 가 자기 입력 폴더에 둠).
경계: 로컬 호출만 받는다 — 앞단 프록시(tailscale serve)를 거친 요청(X-Forwarded-For·Tailscale-* 머리)은 403.
브라우저에서 온 요청도 403 — 이 맥의 아무 웹 페이지가 작업을 몰래 띄우지 못하게. 브라우저는 POST·교차 출처 요청에 Origin 이나
Sec-Fetch-* 머리를 붙이고(다봐요 MCP·shorts 의 파이썬 클라이언트는 안 붙임), /contract/ 의 사전 확인(OPTIONS)도 403 이다.
POST 는 Content-Type: application/json 만(415).
시간 초과면 작업 폴더에 취소(cancel.req)를 먼저 남겨 실행기가 엔진(ComfyUI 등)을 스스로 멈추게 하고, 그래도 안 끝나면 끊는다.
엔진에는 늘 wav 를 받고 mp3·flac 은 shim 이 ffmpeg(번들)로 바꾼다 — 그래서 wav 만 내는 폴백 엔진도 경로에 남는다
(voice-lab 서버는 ffmpeg 가 PATH 에 없으면 mp3·flac 을 빈 응답으로 낸다, 12-24 실측).
"""
from __future__ import annotations

import base64
import json
import os
import re
import secrets
import subprocess
import tempfile
import threading
import time
from urllib.parse import quote

from .. import caller_ctx
from . import media_client
from .media_client import MediaError

MAX_RUNNING = 2
TIMEOUT = {"speech.tts": 600, "gen.video": 2400}
EDGE_VOICE = re.compile(r"^[a-z]{2,3}-[A-Z]{2}-\w+Neural$")     # 퇴역한 edge_tts 목소리 이름 꼴
AUDIO_CT = {"wav": "audio/wav", "mp3": "audio/mpeg", "flac": "audio/flac"}
NOT_JSON = "계약 POST 는 Content-Type: application/json 만"
CANCEL_GRACE = 30
SETTLE_S = 40            # done 뒤 실행기 종료 기록을 기다리는 최대 초(결과 자산 등록 POST 30초 + 여유)
POLL_S = 0.5            # 제출한 작업 상태를 묻는 간격(시험은 환경변수 DABWAYO_MEDIA_POLL_S 로 줄임)
_lock = threading.Lock()
_running = 0


def local_only(h):
    """앞단 프록시를 거친 요청이면 사유, 아니면 None."""
    hdrs = {k.lower() for k in h.headers.keys()} if h is not None else set()
    if "x-forwarded-for" in hdrs or any(k.startswith("tailscale-") for k in hdrs):
        return "계약 shim 은 이 맥 안에서만 부른다"
    if "origin" in hdrs or any(k.startswith("sec-fetch-") for k in hdrs):
        return "계약 shim 은 브라우저에서 부르지 않는다"
    return None


def json_only(h):
    """POST 인데 JSON 이 아니면 NOT_JSON."""
    if h is None or getattr(h, "command", "POST") != "POST":
        return None
    ct = (h.headers.get("Content-Type") or "").split(";")[0].strip().lower()
    return None if ct == "application/json" else NOT_JSON


def _num(body, key, lo, hi):
    v = body.get(key)
    if v is None or v == "":
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
        raise ValueError("%s 는 %s~%s 숫자" % (key, lo, hi))
    return v


def _to_format(data, fmt):
    """wav 바이트 → mp3·flac 바이트(다봐요 최종 편집 층의 ffmpeg — 번들 imageio-ffmpeg). 실패면 RuntimeError."""
    from ..render.encoder import ffmpeg_exe
    codec = ["-c:a", "libmp3lame", "-q:a", "2"] if fmt == "mp3" else ["-c:a", "flac"]
    with tempfile.TemporaryDirectory(prefix="dabwayo-shim-") as d:
        src, dst = os.path.join(d, "in.wav"), os.path.join(d, "out." + fmt)
        with open(src, "wb") as f:
            f.write(data)
        p = subprocess.run([ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y", "-i", src] + codec + ["-f", fmt, dst],
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
        if p.returncode != 0 or not os.path.getsize(dst):
            raise RuntimeError("ffmpeg 형식 변환 실패: %s" % (p.stderr or "")[-200:])
        with open(dst, "rb") as f:
            return f.read()


def api_reachable():
    """미디어 API 가 켜져 있고 닿는가(건강 확인) — /contract/health 용."""
    if not media_client.enabled():
        return False
    try:
        return bool(media_client.call_json("GET", "/v1/health", timeout=2).get("ok"))
    except MediaError:
        return False


def _wait(job, timeout):
    """작업이 끝날 때까지 상태를 묻는다. 돌려줌 (상태 dict | None=시간 초과)."""
    poll = float(os.environ.get("DABWAYO_MEDIA_POLL_S") or POLL_S)
    end = time.time() + timeout
    while time.time() < end:
        try:
            j = media_client.job(job)
        except MediaError as e:
            if e.status == 404 or e.status >= 500:
                j = {}              # API 재시작·일시 불통(502·503)은 마감까지 다시 묻는다 — 바로 그만두면 실행기는 도는데 자리만 풀려 같은 작업이 겹친다
            else:
                raise
        if j.get("status") in ("done", "error", "cancelled", "failed"):
            return j
        time.sleep(poll)
    return None


def _settle(job, res):
    """done 이 보여도 실행기 종료 기록(exit.result — 엔진·화자)은 조금 늦게 생긴다(결과 자산 등록이 끝나야 실행기가 끝남) — 잠시 더 기다린다."""
    poll = float(os.environ.get("DABWAYO_MEDIA_POLL_S") or POLL_S)
    end = time.time() + SETTLE_S
    while (res.get("exit") or {}).get("state") != "exited" and time.time() < end:
        time.sleep(poll)
        try:
            res = media_client.job(job)
        except MediaError:
            break
    return res


def _run(kind, args, out_name=None, convert_to=None, caller=None):
    """AIStack 미디어 API 로 계약 작업을 제출해 (status, payload, ctype, 응답 머리 dict|None). 결과는 API 가 내준 바이트."""
    global _running
    if not media_client.enabled():
        return 501, {"error": "미디어 API 꺼짐(DABWAYO_MEDIA_API 필요)"}, None, None
    with _lock:
        if _running >= MAX_RUNNING:
            return 429, {"error": "계약 작업이 이미 %d개 도는 중" % MAX_RUNNING}, None, None
        _running += 1
    job = args.pop("_job", None) or secrets.token_hex(6)
    params = {k: v for k, v in args.items() if v is not None}
    if kind == "speech.tts":
        params["response_format"] = "wav"      # 엔진에는 늘 wav — mp3·flac 은 여기서 ffmpeg 로 바꾼다
    try:
        try:
            media_client.submit(kind, params, job_id=job, requester=caller_ctx.clean(caller) or caller_ctx.DEFAULT)
            res = _wait(job, TIMEOUT[kind])
            if res is None:
                try:
                    media_client.cancel(job)            # 실행기가 단계 사이에 보고 엔진 쪽 작업까지 멈춘다
                except MediaError:
                    pass
                res = _wait(job, CANCEL_GRACE)
                if res is None:                          # 단계 사이에 취소를 못 봤다 — 실행기 프로세스를 끝낸다(옛 p.kill() 과 같음)
                    try:
                        media_client.cancel(job, force=True)
                    except MediaError:
                        pass
                return 504, {"error": "계약 실행 시간 초과", "job_id": job}, None, None
            res = _settle(job, res)
            if res.get("status") != "done":
                ex = (res.get("exit") or {}).get("result") or {}
                return 502, {"error": res.get("error") or ex.get("error") or "모든 엔진 실패",
                             "attempts": ex.get("attempts"), "job_id": job}, None, None
            rel = os.path.basename(str(res.get("out") or ""))
            if not rel:
                return 502, {"error": "결과가 작업 폴더에 없음", "job_id": job}, None, None
            data = media_client.read_file(job, rel)
            ex = (res.get("exit") or {}).get("result") or {}
            engine, voice = ex.get("engine") or res.get("engine"), ex.get("voice")
        except MediaError as e:
            return (e.status if e.status in (400, 429, 501, 503) else 502), {"error": e.msg, "job_id": job}, None, None
    finally:
        with _lock:
            _running -= 1
    ctype = AUDIO_CT.get(convert_to or "wav") if kind == "speech.tts" else "video/mp4"
    if convert_to and kind == "speech.tts":
        try:
            data = _to_format(data, convert_to)
        except (RuntimeError, OSError, subprocess.SubprocessError) as e:
            return 502, {"error": str(e)[:300], "job_id": job}, None, None
    # 머리 값은 실행기가 알려 준 실제 값(화자 안 받는 엔진이면 "") — ASCII 로 퍼센트 인코딩(한글·줄바꿈이 응답을 깨지 않게)
    return 200, data, ctype, {"X-Engine": quote(str(engine or ""), safe=""), "X-Voice": quote(str(voice or ""), safe="")}


def speech(body, legacy=False, caller=None):
    """OpenAI 호환(또는 옛 /synthesize) → speech.tts."""
    text = (body.get("text") if legacy else body.get("input")) or ""
    if not isinstance(text, str) or not text.strip():
        return 400, {"error": "input(합성할 글)이 비어 있음"}, None, None
    fmt = str((body.get("format") or "mp3") if legacy else (body.get("response_format") or "wav")).lower()
    if fmt not in AUDIO_CT:
        return 400, {"error": "response_format(옛 계약은 format) 은 wav·mp3·flac"}, None, None
    args = {"input": text.strip()[:5000]}
    if legacy:
        v = body.get("voice")
        if v is not None and not isinstance(v, str):
            return 400, {"error": "voice 는 글"}, None, None
        args["voice"] = None if (not v or EDGE_VOICE.match(v)) else v[:500]
    else:
        for k in ("voice", "instructions"):
            v = body.get(k)
            if v is not None and not isinstance(v, str):
                return 400, {"error": "%s 는 글" % k}, None, None
            args[k] = (v or None) and v[:500]
        try:
            args["speed"] = _num(body, "speed", 0.25, 4.0)
        except ValueError as e:
            return 400, {"error": str(e)}, None, None
    # 엔진에는 늘 wav — 모든 엔진(wav 만 내는 폴백 포함)이 경로에 남고, mp3·flac 은 여기서 ffmpeg 로 바꾼다
    return _run("speech.tts", args, convert_to=None if fmt == "wav" else fmt, caller=caller)


def generate(body, caller=None):
    """옛 /generate 계약 → gen.video(첫 그림이 있으면 i2v)."""
    prompt = body.get("prompt") or ""
    if not isinstance(prompt, str) or not prompt.strip():
        return 400, {"error": "prompt 가 비어 있음"}, None, None
    try:
        args = {"input": prompt.strip()[:4000],
                "width": _num(body, "width", 64, 4096), "height": _num(body, "height", 64, 4096),
                "seed": _num(body, "seed", 0, 2 ** 63 - 1), "frames": _num(body, "num_frames", 9, 1000),
                "fps": _num(body, "fps", 1, 60)}
    except ValueError as e:
        return 400, {"error": str(e)}, None, None
    for k in ("width", "height", "seed", "frames", "fps"):
        if args[k] is not None:
            args[k] = int(round(args[k]))
    job = secrets.token_hex(6)
    if body.get("image_b64"):
        try:
            data = base64.b64decode(body["image_b64"], validate=True)
        except (ValueError, TypeError):
            return 400, {"error": "image_b64 가 base64 가 아님"}, None, None
        if not (data[:8] == b"\x89PNG\r\n\x1a\n" or data[:3] == b"\xff\xd8\xff"):
            return 400, {"error": "image_b64 는 png·jpg"}, None, None
        args["image_b64"] = body["image_b64"]       # API 가 자기 입력 폴더에 파일로 둔다
    args["_job"] = job
    return _run("gen.video", args, caller=caller)
