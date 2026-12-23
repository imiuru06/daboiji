"""목록 커서 계약 + 요약 색인(항목 1260 IA-1).

모든 목록 API 가 같은 모양을 쓴다:

    GET /api/<list>?limit=30&cursor=<opaque>&sort=-updated&q=<text>&<filter>=<v>
    200 {"items": [...], "next_cursor": "<opaque>"|null, "total": <int>, "sort": "-updated", "limit": 30}

- limit 기본 30, 최대 100(넘으면 100), 1 미만·숫자 아님은 400.
- sort 는 목록이 허용한 것만(그 밖은 400). -created 는 기록 자체에 만든 시각이 있는
  목록(assets)만 — 저장이 os.replace 라 파일 birthtime 은 「마지막 저장」이어서 쓰지 않는다. 커서는 (정렬 값, id) 키셋이라 사이에
  항목이 더해지거나 지워져도 중복·누락이 없다. 클라이언트는 커서를 해석하지 않는다.
- 커서의 sort 가 요청 sort 와 다르면 400(다른 정렬의 커서를 섞지 않는다).
- q 는 이름·id 부분 일치(대소문자 무시). 필터는 목록마다 허용 키만.

요약 색인: 디렉터리의 *.json 을 stat 해서 (mtime_ns, size) 가 같으면 메모리의
요약을 다시 쓰고, 바뀐 파일만 다시 읽는다. MCP 프로세스가 같은 저장소에 쓰더라도
stat 으로 매번 확인하므로 낡은 값이 나가지 않는다. 지워진 파일은 목록에서 빠진다.
"""
from __future__ import annotations

import base64
import math
import json
import os
import threading
import time
from datetime import datetime
from typing import Callable, Dict, Iterable, List, Optional

LIMIT_DEFAULT = 30
LIMIT_MAX = 100
SORTS = ("-updated", "name", "-created")
SORT_DEFAULT = "-updated"

_LOCK = threading.Lock()
_CACHE: Dict[str, tuple] = {}          # path -> (mtime_ns, size, summary)


def iso(ts: Optional[float]) -> Optional[str]:
    if ts is None:
        return None
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(ts))


def summaries(dirpath: str, summarize: Callable[[str, dict, os.stat_result], Optional[dict]],
              skip: Callable[[str], bool] = lambda name: False) -> List[dict]:
    """dirpath 의 *.json 요약 목록. summarize(id, record, stat) → dict(필수 키 id·name·updated·created) 또는 None."""
    try:
        names = os.listdir(dirpath)
    except OSError:
        return []
    out, seen = [], set()
    for fn in names:
        if not fn.endswith(".json") or fn.startswith(".") or skip(fn):
            continue
        p = os.path.join(dirpath, fn)
        seen.add(p)
        try:
            st = os.stat(p)
        except OSError:                      # 목록과 stat 사이에 사라짐
            continue
        with _LOCK:
            hit = _CACHE.get(p)
        if hit and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:
            if hit[2] is not None:
                out.append(hit[2])
            continue
        try:
            with open(p, encoding="utf-8") as f:
                rec = json.load(f)
            summ = summarize(fn[:-5], rec, st) if isinstance(rec, dict) else None
        except Exception:                     # noqa: BLE001 — 한 파일이 목록 전체를 깨지 않게(옛 경로와 같음)
            summ = None                       # 깨진 파일은 목록에서 빼되, 고쳐지면 다시 읽음
        with _LOCK:
            _CACHE[p] = (st.st_mtime_ns, st.st_size, summ)
        if summ is not None:
            out.append(summ)
    prefix = os.path.join(dirpath, "")
    with _LOCK:                               # 지워진 파일의 요약은 버린다
        for k in [k for k in _CACHE if k.startswith(prefix) and k not in seen
                  and os.sep not in k[len(prefix):]]:
            del _CACHE[k]
    return out


def _parse_time(v) -> Optional[float]:
    """기록 속 시각(숫자 epoch 또는 'YYYY-MM-DD HH:MM:SS'·ISO 8601) → epoch, 못 읽으면 None."""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        f = float(v)
        return f if math.isfinite(f) and 0 <= f < 4102444800 else None   # 2100년 넘으면 깨진 값
    if isinstance(v, str) and v:
        try:
            return datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def stamps(st: os.stat_result, created=None) -> dict:
    """updated = 파일 mtime. created = 기록 자체의 만든 시각(없으면 null — 파일 시각으로 꾸미지 않는다)."""
    c = _parse_time(created)
    return {"updated": iso(st.st_mtime), "created": iso(c), "_u": st.st_mtime, "_c": c}


def _key(sort: str, it: dict):
    if sort == "name":
        return [str(it.get("name") or "").casefold(), str(it["id"])]
    field = "_u" if sort == "-updated" else "_c"
    return [float(it.get(field) or 0.0), str(it["id"])]


def _enc(sort: str, key) -> str:
    raw = json.dumps({"s": sort, "k": key}, ensure_ascii=False, separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii").rstrip("=")


def _dec(cursor: str, sort: str):
    try:
        pad = "=" * (-len(cursor) % 4)
        d = json.loads(base64.urlsafe_b64decode(cursor + pad).decode("utf-8"))
        key = d["k"]
        ok = isinstance(key, list) and len(key) == 2
    except Exception:                         # noqa: BLE001
        raise ValueError("invalid cursor")
    if not ok:
        raise ValueError("invalid cursor")
    if d.get("s") != sort:
        raise ValueError("cursor was made for sort %r, not %r" % (d.get("s"), sort))
    return key


def parse(qs: dict, filters: Iterable[str] = (), sorts: Iterable[str] = ("-updated", "name")) -> dict:
    """parse_qs 결과 → 검증된 매개변수. 잘못되면 ValueError(→ 400)."""
    one = lambda k, dflt=None: (qs.get(k) or [dflt])[0]   # noqa: E731
    raw = one("limit", str(LIMIT_DEFAULT))
    try:
        limit = int(raw)
    except (TypeError, ValueError):
        raise ValueError("limit must be an integer")
    if limit < 1:
        raise ValueError("limit must be >= 1")
    sort = one("sort", SORT_DEFAULT)
    sorts = tuple(sorts)
    if sort not in sorts:
        raise ValueError("sort must be one of %s for this list" % ", ".join(sorts))
    flt = {k: one(k) for k in filters if one(k) not in (None, "")}
    return {"limit": min(limit, LIMIT_MAX), "sort": sort, "cursor": one("cursor") or None,
            "q": (one("q") or "").strip(), "filters": flt}


def wants_page(qs: dict) -> bool:
    """limit·cursor 를 준 요청만 새 계약 — 안 주면 옛 응답 모양 그대로(MCP·n8n·대시보드 소비자 보호)."""
    return "limit" in qs or "cursor" in qs


def page(items: List[dict], p: dict,
         match: Optional[Callable[[dict, Dict[str, str]], bool]] = None) -> dict:
    q = p["q"].casefold()
    if q:
        items = [it for it in items
                 if q in str(it.get("name") or "").casefold() or q in str(it["id"]).casefold()]
    if p["filters"]:
        if match is None:
            raise ValueError("this list has no filters")
        items = [it for it in items if match(it, p["filters"])]
    total = len(items)
    sort = p["sort"]
    desc = sort.startswith("-")
    items = sorted(items, key=lambda it: _key(sort, it), reverse=desc)
    if p["cursor"]:
        ck = _dec(p["cursor"], sort)
        items = [it for it in items if (_key(sort, it) < ck if desc else _key(sort, it) > ck)]
    chunk = items[:p["limit"]]
    nxt = _enc(sort, _key(sort, chunk[-1])) if len(items) > p["limit"] else None
    return {"items": [{k: v for k, v in it.items() if not k.startswith("_")} for it in chunk],
            "next_cursor": nxt, "total": total, "sort": sort, "limit": p["limit"]}


def aspect_of(w, h) -> Optional[str]:
    try:
        r = float(w) / float(h)
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    if abs(r - 1) < 0.05:
        return "1:1"
    return "16:9" if r > 1 else "9:16"      # 가로·세로 묶음(정확한 비율 아님)
