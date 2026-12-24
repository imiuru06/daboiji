"""AIStack 미디어 API 클라이언트 — 다봐요가 AIStack 과 이야기하는 유일한 길(HTTP, 항목 1260 후속·분리).

옛 방식(작업 폴더를 직접 읽기 + 계약 실행기를 subprocess 로 부르기)을 대신한다. 표준 라이브러리만.
값은 환경변수 — 런처가 준다:
  DABWAYO_MEDIA_API         주소 하나(예: http://127.0.0.1:18790). 없으면 기능 꺼짐(화면은 뜨고 작업 요청만 501)
  DABWAYO_MEDIA_TOKEN_FILE  호출자 토큰 파일 경로(값은 이 모듈이 요청마다 읽고 어디에도 남기지 않는다)
  DABWAYO_MEDIA_CALLER      호출자 이름(기본 dabwayo) — X-Media-Caller
API 가 꺼져 있거나 막혀 있으면 MediaError(status 502/503 …)로 알린다 — 부르는 쪽이 화면용 분명한 오류로 바꾼다.
계약(엔드포인트 명세)은 docs/media-api.md.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request


class MediaError(Exception):
    def __init__(self, status, msg, payload=None):
        Exception.__init__(self, msg)
        self.status, self.msg, self.payload = status, msg, payload or {}


def base():
    v = (os.environ.get("DABWAYO_MEDIA_API") or "").strip().rstrip("/")
    return v or None


def enabled():
    return base() is not None


def _headers(extra=None):
    h = {"X-Media-Caller": os.environ.get("DABWAYO_MEDIA_CALLER") or "dabwayo"}
    tf = os.environ.get("DABWAYO_MEDIA_TOKEN_FILE")
    if tf:
        try:
            with open(os.path.expanduser(tf), encoding="utf-8") as f:
                tok = f.read().strip()
            if tok:
                h["Authorization"] = "Bearer " + tok
        except OSError:
            pass                           # 토큰이 없으면 API 가 401 로 알린다
    h.update(extra or {})
    return h


def open_url(method, path, body=None, headers=None, timeout=15):
    """열린 응답(HTTPResponse)을 돌려준다 — 호출자가 닫는다. 연결 실패는 MediaError(502), 4xx·5xx 는 그 상태로."""
    b = base()
    if not b:
        raise MediaError(501, "미디어 API 꺼짐(DABWAYO_MEDIA_API 없음)")
    data = None
    hdrs = _headers(headers)
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(b + path, data=data, headers=hdrs, method=method)
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        raw = e.read() or b""
        try:
            payload = json.loads(raw.decode("utf-8"))
        except ValueError:
            payload = {}
        msg = payload.get("error") if isinstance(payload, dict) else None
        e.close()
        raise MediaError(e.code, msg or ("미디어 API 응답 %d" % e.code), payload if isinstance(payload, dict) else {})
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise MediaError(502, "미디어 API에 연결할 수 없음(%s)" % type(getattr(e, "reason", e)).__name__)


def call_json(method, path, body=None, timeout=15):
    r = open_url(method, path, body, timeout=timeout)
    try:
        raw = r.read()
    finally:
        r.close()
    try:
        v = json.loads(raw.decode("utf-8"))
    except ValueError:
        raise MediaError(502, "미디어 API 응답이 JSON 이 아님")
    return v


def submit(kind, params, job_id=None, project_id=None, requester=None):
    body = {"kind": kind, "params": params}
    if requester:
        body["requester"] = requester      # 장부·화면의 「요청자」(예: dabwayo-studio = 사람 수정) — 호출자 이름과 별개
    if job_id:
        body["job_id"] = job_id
    if project_id:
        body["project_id"] = project_id
    return call_json("POST", "/v1/jobs", body)


def job(job_id):
    return call_json("GET", "/v1/jobs/" + job_id)


def jobs(limit=40):
    return call_json("GET", "/v1/jobs?limit=%d" % limit)


def cancel(job_id, force=False):
    return call_json("POST", "/v1/jobs/%s/cancel%s" % (job_id, "?force=1" if force else ""))


def read_file(job_id, rel, timeout=120):
    """작업 폴더 안 파일 전체 바이트(결과·보고서)."""
    from urllib.parse import quote
    r = open_url("GET", "/v1/jobs/%s/files/%s" % (job_id, quote(rel, safe="/")), timeout=timeout)
    try:
        return r.read()
    finally:
        r.close()


def download(job_id, rel, dest, timeout=300):
    """결과 파일을 dest 로 내려받는다(.part 에 쓰고 옮김 — 반쪽 파일을 남기지 않음)."""
    from urllib.parse import quote
    r = open_url("GET", "/v1/jobs/%s/files/%s" % (job_id, quote(rel, safe="/")), timeout=timeout)
    tmp = "%s.%d.part" % (dest, os.getpid() ^ id(r))
    try:
        with open(tmp, "wb") as f:
            while True:
                buf = r.read(262144)
                if not buf:
                    break
                f.write(buf)
        os.replace(tmp, dest)
    except BaseException:
        try:
            os.replace(tmp, tmp + ".failed")      # 반쪽 파일은 숨긴 이름으로 비킴(지우지 않음)
        except OSError:
            pass
        raise
    finally:
        r.close()
    return dest
