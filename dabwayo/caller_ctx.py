"""MCP 호출자 이름 전달 — 지금 도구를 부른 에이전트가 누구인지를 원격 TTS·영상 호출에 실어 보낸다(항목 1339).

다봐요는 AIStack 코드를 읽지 않는다. 이 모듈은 이름 하나를 담는 contextvar 와 머리 한 줄만 둔다:
  - 값을 넣는 쪽(MCP 를 띄우는 래퍼 — 도구 호출 직전에 CALLER.set(<소비자 경로가 가리키는 에이전트 id>))
  - 쓰는 쪽(원격 TTS·영상 클라이언트 — headers() 를 요청 머리에 얹음)
  - 받는 쪽(studio 계약 shim — 머리 X-Dabwayo-Caller 를 요청자로 미디어 API 에 넘김, 없거나 모양이 틀리면 기본 dabwayo-mcp)
이름 모양은 미디어 API 의 호출자 이름 규칙(소문자·숫자·-_ 2~41자)과 같다. 인자·결과·비밀은 다루지 않는다.
"""
from __future__ import annotations

import contextvars
import re
from typing import Optional

HEADER = "X-Dabwayo-Caller"
DEFAULT = "dabwayo-mcp"
_RX = re.compile(r"[a-z0-9][a-z0-9_-]{1,40}")

CALLER: contextvars.ContextVar = contextvars.ContextVar("dabwayo_caller", default=None)


def valid(name) -> bool:
    return isinstance(name, str) and bool(_RX.fullmatch(name))


def clean(name) -> Optional[str]:
    """모양이 맞으면 그 이름, 아니면 None(기본값으로 떨어지게)."""
    return name if valid(name) else None


def headers() -> dict:
    """원격 호출 머리에 얹을 {머리: 이름} — 이름이 없거나 틀리면 빈 dict."""
    n = clean(CALLER.get())
    return {HEADER: n} if n else {}
