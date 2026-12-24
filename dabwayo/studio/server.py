"""Dabwayo Studio server.

A small, dependency-free HTTP server that serves the Studio web UI and a REST
API. The API is a thin wrapper over the *same* functions the MCP server
exposes (``dabwayo.mcp_server``), and both share the on-disk project store
(``dabwayo.service.STORE``). So a human in the browser and an agent such as
Claude Code (over MCP) edit the same projects and see each other's changes.

Run:  python -m dabwayo.studio.server   [--port 8080]
Point Claude Code's MCP server at the same DABWAYO_STORE to collaborate.
"""
from __future__ import annotations

import base64
import json
import os
import re
import threading
import traceback
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .. import capabilities as engine_capabilities
from .. import mcp_server as M
from ..service import OUTPUT_DIR, STORE
from . import contract_shim, guide, listing, live

HERE = os.path.dirname(os.path.abspath(__file__))

# Per-project undo stack of prior spec states (capped). Studio-only, in-memory.
_UNDO: dict = {}
_UNDO_MAX = 25


def _snapshot(pid: str) -> None:
    if pid in STORE:
        stack = _UNDO.setdefault(pid, [])
        stack.append(json.dumps(STORE[pid]))
        del stack[:-_UNDO_MAX]


def _undo(pid: str) -> bool:
    stack = _UNDO.get(pid)
    if not stack:
        return False
    STORE[pid] = json.loads(stack.pop())
    return True


_FILE_TYPES = {".mp4": "video/mp4", ".mov": "video/quicktime", ".webm": "video/webm",
               ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp",
               ".gif": "image/gif", ".wav": "audio/wav", ".mp3": "audio/mpeg", ".m4a": "audio/mp4",
               ".flac": "audio/flac", ".json": "application/json", ".srt": "text/plain; charset=utf-8"}

# (method, regex) -> handler(handler, match, body) returning (status, obj_or_bytes, ctype)
ROUTES = []


def route(method, pattern):
    rx = re.compile("^" + pattern + "$")

    def deco(fn):
        ROUTES.append((method, rx, fn))
        return fn
    return deco


def _qs(h) -> dict:
    return parse_qs(urlparse(h.path).query) if h is not None else {}


# -- 목록 커서 계약(listing.py) — limit·cursor 를 줄 때만, 안 주면 옛 모양 ----------
def _project_summary(pid, spec, st):
    w, hh = spec.get("width"), spec.get("height")
    return {"id": pid, "name": spec.get("name", pid), "resolution": [w, hh],
            "aspect": listing.aspect_of(w, hh), "fps": spec.get("fps"),
            "tracks": len(spec.get("tracks", [])), **listing.stamps(st)}


def _asset_summary(aid, a, st):
    return {"id": a.get("id", aid), "name": os.path.basename(a.get("path") or "") or aid,
            "kind": a.get("kind"), "role": a.get("role"),
            "duration": (a.get("media") or {}).get("duration"),
            "parent": (a.get("source") or {}).get("parent"),
            "provider": (a.get("source") or {}).get("provider"),
            "projects": a.get("projects", []),
            # 바이트는 어디 있든 id 로(옛 /files/ 는 output 폴더만이라 참조 이미지가 404)
            "file": ("/api/assets/%s/file" % a.get("id", aid)) if a.get("path") else None,
            **listing.stamps(st, a.get("created"))}


def _ref_summary(eid, r, st):
    first = (r.get("base_refs") or [None])[0] or next(
        (a for v in r.get("variants", []) for a in (v.get("refs") or [])), None)
    return {"id": r.get("id", eid), "name": r.get("name"), "description": r.get("description", ""),
            "variants": len(r.get("variants", [])), "base_refs": len(r.get("base_refs", [])),
            "thumb": ("/api/assets/%s/file" % first) if first else None,
            **listing.stamps(st)}


def _sb_summary(sid, r, st):
    return {"id": r.get("id", sid), "name": r.get("name"), "scenes": len(r.get("scenes", [])),
            "shots": sum(len(sc.get("shots", [])) for sc in r.get("scenes", [])),
            **listing.stamps(st)}


def _latest_project():
    items = listing.summaries(STORE.root, _project_summary, skip=lambda fn: fn.startswith("_"))
    return max(items, key=lambda it: (it["_u"], it["id"]))["id"] if items else None


def _with_thumbs(items):
    """목록 썸네일 = 편집기·상세가 만든 첫 장면 미리보기(output/_preview_<pid>.png)가 있으면 그것."""
    for it in items:
        name = "_preview_%s.png" % it["id"]
        it["thumb"] = "/files/" + name if os.path.isfile(os.path.join(OUTPUT_DIR, name)) else None
    return items


def _match_project(it, f):
    return all(it.get(k) == v for k, v in f.items())


def _match_asset(it, f):
    for k, v in f.items():
        if k == "project":
            if v not in (it.get("projects") or []):
                return False
        elif it.get(k) != v:
            return False
    return True


@route("GET", r"/api/capabilities")
def _caps(h, m, body):
    return 200, engine_capabilities(), None


# -- Operator dashboard: actions, activity timeline, prompt cookbook --------
@route("GET", r"/api/dashboard")
def _dashboard(h, m, body):
    return 200, guide.dashboard_data(), None


@route("GET", r"/api/activity")
def _activity_get(h, m, body):
    return 200, {"activity": guide.read_activity()}, None


@route("POST", r"/api/activity")
def _activity_post(h, m, body):
    return 200, guide.append_activity(body), None


# -- Live jobs (/live): 진행 이벤트 계약을 읽는 실시간 화면 — live.py ---------------
@route("GET", r"/api/live/jobs")
def _live_jobs(h, m, body):
    return 200, live.list_jobs(), None


@route("GET", r"/api/live/([0-9a-f]{6,32})")
def _live_job(h, m, body):
    d = live.job_dir(m.group(1))
    if not d:
        return 404, {"error": "unknown job"}, None
    return 200, live.read_job(d), None


@route("GET", r"/api/live/rerun/([0-9a-f]{6,32})")
def _live_rerun_status(h, m, body):
    status, payload = live.rerun_status(m.group(1))
    return status, payload, None


@route("POST", r"/api/live/([0-9a-f]{6,32})/rerun")
def _live_rerun(h, m, body):
    status, payload = live.rerun(m.group(1), body)
    return status, payload, None


def _contract(h, fn, *a):
    why = contract_shim.local_only(h) or contract_shim.json_only(h)
    if why:
        return (415 if why == contract_shim.NOT_JSON else 403), {"error": why}, None
    status, payload, ctype, hdrs = fn(*a)
    return (status, payload, ctype, hdrs) if hdrs else (status, payload, ctype)


@route("GET", r"/contract/health")
def _contract_health(h, m, body):
    why = contract_shim.local_only(h)
    if why:
        return 403, {"error": why}, None
    return 200, {"ok": bool(live.rerun_cmd() and live.live_root()), "backend": "aistack-media-contract",
                 "kinds": ["speech.tts", "gen.video"]}, None


@route("POST", r"/contract/v1/audio/speech")
def _contract_speech(h, m, body):
    return _contract(h, contract_shim.speech, body)


@route("POST", r"/contract/synthesize")
def _contract_synthesize(h, m, body):
    return _contract(h, contract_shim.speech, body, True)


@route("POST", r"/contract/generate")
def _contract_generate(h, m, body):
    return _contract(h, contract_shim.generate, body)


@route("POST", r"/api/live/([0-9a-f]{6,32})/asset")
def _live_asset(h, m, body):
    """끝난 진행 작업의 결과를 자산으로(항목 1260 IA-4 ⑤). 몸통은 보지 않는다 — job.json 과 작업 폴더 안 파일만 믿는다."""
    job = m.group(1)
    d = live.job_dir(job)
    if not d:
        return 404, {"error": "unknown job"}, None
    j = live.read_job(d)
    if j.get("status") != "done" or not j.get("out"):
        return 409, {"error": "결과가 있는 끝난 작업만"}, None
    fp, ctype = live.resolve_file(job, j["out"])
    if not fp:
        return 404, {"error": "결과 파일이 작업 폴더 안에 없음"}, None
    kind = (ctype or "").split("/")[0]
    if kind not in ("video", "image", "audio"):
        return 409, {"error": "등록할 수 없는 결과 종류"}, None
    pid = j.get("project_id")
    pid = pid if isinstance(pid, str) and re.fullmatch(r"[0-9a-f]{6,32}", pid) else None
    rec = _upsert_asset(fp, kind, "edited" if str(j.get("kind", "")).startswith("edit.") else "other",
                        {"action": j.get("kind"), "job_id": job, "project_id": pid, "provider": j.get("engine")}, pid)
    return 200, {"ok": True, "asset": rec["id"], "href": "/a/" + rec["id"]}, None


@route("POST", r"/api/live/([0-9a-f]{6,32})/cancel")
def _live_cancel(h, m, body):
    status, payload = live.cancel(m.group(1))
    return status, payload, None


# -- Asset registry / store manifest (see STORE.md) -------------------------
@route("GET", r"/api/index")
def _store_index(h, m, body):
    from .. import assets
    return 200, assets.build_index(), None


@route("GET", r"/api/assets")
def _assets_list(h, m, body):
    from .. import assets
    qs = _qs(h)
    if listing.wants_page(qs):
        p = listing.parse(qs, ("kind", "role", "project"), sorts=listing.SORTS)
        items = listing.summaries(assets.assets_dir(), _asset_summary)
        return 200, listing.page(items, p, _match_asset), None
    return 200, {"assets": assets.list_assets()}, None


@route("GET", r"/api/assets/(ast_[0-9a-f]+)")
def _asset_get(h, m, body):
    from .. import assets
    rec = assets.get(m.group(1))
    return 200, {**rec, "lineage": [a["id"] for a in assets.lineage(m.group(1))]}, None


# -- Timestamped review comments (shared viewer <-> agent) ------------------
@route("GET", r"/api/assets/(ast_[0-9a-f]+)/comments")
def _comments_get(h, m, body):
    from .. import comments
    return 200, {"comments": comments.list_comments(m.group(1))}, None


@route("POST", r"/api/assets/(ast_[0-9a-f]+)/comments")
def _comments_post(h, m, body):
    from .. import comments
    rec = comments.add_comment(m.group(1), body.get("t", 0),
                               body.get("text", ""), body.get("author", ""))
    return 200, {"ok": True, "comment": rec}, None


# -- Creative reference bibles (character / environment) + storyboard --------
@route("GET", r"/api/references/(character|environment|prop)")
def _refs_list(h, m, body):
    qs = _qs(h)
    if listing.wants_page(qs):
        from .. import reference as _ref
        p = listing.parse(qs)
        items = listing.summaries(_ref._dir(m.group(1)), _ref_summary)
        return 200, listing.page(items, p), None
    return 200, M.list_references(m.group(1)), None


@route("POST", r"/api/references/(character|environment|prop)")
def _refs_create(h, m, body):
    return 200, M.create_reference(m.group(1), body.get("name", "Untitled"),
                                   body.get("description", "")), None


@route("GET", r"/api/references/(character|environment|prop)/([A-Za-z0-9_]+)")
def _refs_get(h, m, body):
    return 200, M.get_reference(m.group(1), m.group(2)), None


@route("POST", r"/api/references/(character|environment|prop)/([A-Za-z0-9_]+)/variant")
def _refs_add_variant(h, m, body):
    return 200, M.add_reference_variant(
        m.group(1), m.group(2), body.get("label", "variant"),
        prompt_fragment=body.get("prompt_fragment", ""),
        attributes=body.get("attributes"), refs=body.get("refs")), None


@route("GET", r"/api/projects/([0-9a-f]+)/storyboard")
def _sb_list(h, m, body):
    return 200, M.list_shots(m.group(1)), None


@route("POST", r"/api/projects/([0-9a-f]+)/storyboard")
def _sb_add(h, m, body):
    _snapshot(m.group(1))
    return 200, M.add_shot(m.group(1), prompt=body.get("prompt", ""),
                           duration=body.get("duration", 4),
                           mode=body.get("mode", "t2v"),
                           caption=body.get("caption", "")), None


@route("GET", r"/api/projects/([0-9a-f]+)/storyboard/([A-Za-z0-9_]+)/resolve")
def _sb_resolve(h, m, body):
    return 200, M.resolve_shot(m.group(1), m.group(2)), None


@route("POST", r"/api/references/(character|environment|prop)/([A-Za-z0-9_]+)/attach")
def _refs_attach(h, m, body):
    return 200, M.attach_reference_asset(m.group(1), m.group(2), body["asset_id"],
                                         variant_id=body.get("variant_id")), None


@route("DELETE", r"/api/references/(character|environment|prop)/([A-Za-z0-9_]+)")
def _refs_delete(h, m, body):
    return 200, M.remove_reference(m.group(1), m.group(2)), None


@route("POST", r"/api/references/(character|environment|prop)/([A-Za-z0-9_]+)/detach")
def _refs_detach(h, m, body):
    return 200, M.detach_reference_asset(m.group(1), m.group(2), body["asset_id"],
                                         variant_id=body.get("variant_id")), None


@route("DELETE", r"/api/references/(character|environment|prop)/([A-Za-z0-9_]+)/variant/([A-Za-z0-9_]+)")
def _refs_del_variant(h, m, body):
    return 200, M.remove_reference_variant(m.group(1), m.group(2), m.group(3)), None


@route("POST", r"/api/references/(character|environment|prop)/([A-Za-z0-9_]+)/sheet")
def _ref_sheet(h, m, body):
    if m.group(1) == "character":
        return 200, M.generate_character_sheet(m.group(2), angles=body.get("views"),
                                               provider=body.get("provider")), None
    return 200, M.generate_environment_sheet(m.group(2), views=body.get("views"),
                                             provider=body.get("provider")), None


@route("POST", r"/api/projects/([0-9a-f]+)/storyboard/([A-Za-z0-9_]+)/bind")
def _sb_bind(h, m, body):
    _snapshot(m.group(1))
    return 200, M.bind_shot(m.group(1), m.group(2),
                            character_id=body.get("character_id"),
                            character_variants=body.get("character_variants"),
                            environment_id=body.get("environment_id"),
                            environment_variant=body.get("environment_variant"),
                            camera=body.get("camera")), None


# -- First-class storyboard library (ADR-0002) ------------------------------
@route("GET", r"/api/storyboards")
def _sbs_list(h, m, body):
    qs = _qs(h)
    if listing.wants_page(qs):
        from .. import storyboards as _sb
        p = listing.parse(qs)
        items = listing.summaries(_sb._dir(), _sb_summary)
        return 200, listing.page(items, p), None
    return 200, M.list_storyboards(), None


@route("POST", r"/api/storyboards")
def _sbs_create(h, m, body):
    return 200, M.create_storyboard(body.get("name", "Untitled"),
                                    body.get("description", ""),
                                    body.get("width", 1080), body.get("height", 1920),
                                    body.get("fps", 24.0)), None


@route("GET", r"/api/storyboards/(sb_[0-9a-f]+)")
def _sbs_get(h, m, body):
    return 200, M.get_storyboard(m.group(1)), None


@route("POST", r"/api/storyboards/(sb_[0-9a-f]+)/scene")
def _sbs_scene(h, m, body):
    return 200, M.add_scene(m.group(1), body.get("name", "")), None


@route("POST", r"/api/storyboards/(sb_[0-9a-f]+)/shot")
def _sbs_shot(h, m, body):
    return 200, M.add_storyboard_shot(
        m.group(1), body["scene_id"], prompt=body.get("prompt", ""),
        duration=body.get("duration", 4), mode=body.get("mode", "t2v"),
        caption=body.get("caption", ""), cast=body.get("cast"),
        environment=body.get("environment"), props=body.get("props"),
        camera=body.get("camera")), None


@route("GET", r"/api/storyboards/(sb_[0-9a-f]+)/cast")
def _sbs_cast(h, m, body):
    return 200, M.storyboard_cast(m.group(1)), None


@route("GET", r"/api/storyboards/(sb_[0-9a-f]+)/shot/(shot_[0-9a-f]+)/resolve")
def _sbs_resolve(h, m, body):
    return 200, M.resolve_storyboard_shot(m.group(1), m.group(2)), None


@route("POST", r"/api/storyboards/(sb_[0-9a-f]+)/assemble")
def _sbs_assemble(h, m, body):
    return 200, M.assemble_storyboard_project(m.group(1), project_id=body.get("project_id")), None


@route("GET", r"/api/assets/(ast_[0-9a-f]+)/file")
def _asset_file(h, m, body):
    """Serve an asset's bytes by id (backend-aware) so the UI can show thumbnails
    regardless of where the file lives."""
    from ..storage import localize_asset
    fp = localize_asset(m.group(1))
    if not os.path.isfile(fp):
        return 404, {"error": "no bytes"}, None
    # Range·HEAD(iOS 영상) — 핸들러가 직접 보내고 None 을 돌려준다
    h._send_file_ranged(fp, _FILE_TYPES.get(os.path.splitext(fp)[1].lower(), "application/octet-stream"))
    return None


@route("POST", r"/api/upload")
def _upload(h, m, body):
    """Durable publish: an off-box agent uploads a media file (base64) which is
    saved to OUTPUT_DIR and registered as an asset (with provenance). This is
    how work survives an ephemeral Claude Code sandbox — it lands on the VM."""
    from .. import assets
    key = os.environ.get("DABWAYO_STUDIO_KEY", "")
    if key:                                     # optional bearer auth
        auth = h.headers.get("Authorization", "")
        if auth != f"Bearer {key}":
            return 401, {"error": "unauthorized"}, None
    if not body.get("b64"):
        return 400, {"error": "missing b64 payload"}, None
    try:
        data = base64.b64decode(body["b64"])
    except Exception:  # noqa: BLE001
        return 400, {"error": "invalid base64"}, None
    raw = os.path.basename(body.get("filename") or "upload.bin")
    safe = f"{uuid.uuid4().hex[:8]}_{raw}"
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    dest = os.path.join(OUTPUT_DIR, safe)
    with open(dest, "wb") as f:
        f.write(data)
    src = {"action": body.get("action", "upload"),
           "provider": body.get("provider", ""), "prompt": body.get("prompt", "")}
    if body.get("parent"):
        src["parent"] = body["parent"]
    rec = assets.register(dest, kind=body.get("kind", "video"),
                          role=body.get("role", "upload"), source=src,
                          projects=[body["project"]] if body.get("project") else [],
                          tags=body.get("tags") or [])
    guide.append_activity({"action": "publish", "summary": f"VM에 업로드: {raw}",
                           "inputs": [body.get("parent") or raw],
                           "outputs": [rec["id"]], "notes": f"{len(data)} bytes"})
    return 200, {"ok": True, "asset": rec, "url": "/files/" + safe,
                 "watch": "/watch/" + rec["id"], "bytes": len(data)}, None


@route("GET", r"/api/projects")
def _list(h, m, body):
    qs = _qs(h)
    if listing.wants_page(qs):
        p = listing.parse(qs, ("aspect",))
        items = listing.summaries(STORE.root, _project_summary, skip=lambda fn: fn.startswith("_"))
        out = listing.page(items, p, _match_project)
        _with_thumbs(out["items"])
        return 200, out, None
    out = []
    for pid in STORE.ids():
        if pid.startswith("_"):
            continue
        try:
            spec = STORE[pid]
            out.append({"id": pid, "name": spec.get("name", pid),
                        "resolution": [spec.get("width"), spec.get("height")]})
        except Exception:
            pass
    return 200, {"projects": out}, None


@route("POST", r"/api/projects")
def _create(h, m, body):
    r = M.create_project(width=body.get("width", 1280), height=body.get("height", 720),
                         fps=body.get("fps", 24), background=body.get("background", "#0b0e16"),
                         name=body.get("name", "untitled"), duration=body.get("duration"))
    return 200, r, None


@route("GET", r"/api/projects/([0-9a-f]+)")
def _get(h, m, body):
    return 200, M.get_project(m.group(1)), None


@route("PUT", r"/api/projects/([0-9a-f]+)")
def _put(h, m, body):
    _snapshot(m.group(1))
    return 200, M.update_project(m.group(1), body["spec"]), None


@route("POST", r"/api/projects/([0-9a-f]+)/rename")
def _rename_project(h, m, body):
    pid = m.group(1)
    spec = STORE[pid]
    spec["name"] = (body.get("name") or spec.get("name") or "untitled").strip()
    STORE[pid] = spec
    return 200, {"ok": True, "name": spec["name"]}, None


@route("POST", r"/api/projects/([0-9a-f]+)/duplicate")
def _duplicate_project(h, m, body):
    spec = json.loads(json.dumps(STORE[m.group(1)]))   # deep copy
    spec["name"] = (spec.get("name") or "untitled") + " 사본"
    new_pid = uuid.uuid4().hex[:12]
    STORE[new_pid] = spec
    return 200, {"ok": True, "project_id": new_pid, "spec": spec}, None


@route("DELETE", r"/api/projects/([0-9a-f]+)")
def _delete_project(h, m, body):
    pid = m.group(1)
    STORE.delete(pid)
    _UNDO.pop(pid, None)
    return 200, {"ok": True}, None


@route("POST", r"/api/projects/([0-9a-f]+)/undo")
def _undo_route(h, m, body):
    ok = _undo(m.group(1))
    return 200, {"ok": ok, "remaining": len(_UNDO.get(m.group(1), []))}, None


@route("GET", r"/api/projects/([0-9a-f]+)/clips")
def _clips(h, m, body):
    return 200, M.list_clips(m.group(1)), None


@route("POST", r"/api/projects/([0-9a-f]+)/text")
def _text(h, m, body):
    _snapshot(m.group(1))
    return 200, M.add_text(m.group(1), **body), None


@route("POST", r"/api/projects/([0-9a-f]+)/background")
def _bg(h, m, body):
    _snapshot(m.group(1))
    return 200, M.add_background(m.group(1), **body), None


@route("POST", r"/api/projects/([0-9a-f]+)/callout")
def _callout(h, m, body):
    _snapshot(m.group(1))
    return 200, M.add_callout(m.group(1), **body), None


@route("POST", r"/api/projects/([0-9a-f]+)/media")
def _media(h, m, body):
    _snapshot(m.group(1))
    return 200, M.add_media(m.group(1), **body), None


@route("POST", r"/api/projects/([0-9a-f]+)/effect")
def _effect(h, m, body):
    _snapshot(m.group(1))
    return 200, M.add_effect(m.group(1), effect=body["effect"],
                             track=body.get("track"), clip_index=body.get("clip_index")), None


@route("POST", r"/api/projects/([0-9a-f]+)/camera")
def _camera(h, m, body):
    _snapshot(m.group(1))
    return 200, M.set_camera(m.group(1), **body), None


@route("PATCH", r"/api/projects/([0-9a-f]+)/clips/([^/]+)/(-?\d+)")
def _update_clip(h, m, body):
    _snapshot(m.group(1))
    return 200, M.update_clip(m.group(1), m.group(2), int(m.group(3)), body["patch"]), None


@route("DELETE", r"/api/projects/([0-9a-f]+)/clips/([^/]+)/(-?\d+)")
def _remove_clip(h, m, body):
    _snapshot(m.group(1))
    return 200, M.remove_clip(m.group(1), m.group(2), int(m.group(3))), None


@route("GET", r"/api/projects/([0-9a-f]+)/preview")
def _preview(h, m, body):
    q = parse_qs(urlparse(h.path).query)
    t = float(q.get("t", [0])[0])
    out = os.path.join(OUTPUT_DIR, f"_preview_{m.group(1)}.png")
    M.preview_frame(m.group(1), time=t, out_path=out)
    with open(out, "rb") as f:
        return 200, f.read(), "image/png"


@route("GET", r"/api/projects/([0-9a-f]+)/filmstrip")
def _filmstrip(h, m, body):
    """Prebuilt evenly-spaced frames so the web can scrub instantly from cache
    instead of rendering one frame per pointer move."""
    q = parse_qs(urlparse(h.path).query)
    count = int(q.get("count", [12])[0])
    r = M.filmstrip(m.group(1), count=count)
    r["frames"] = [{"t": f["t"], "url": "/files/" + os.path.basename(f["path"])}
                   for f in r["frames"]]
    return 200, r, None


@route("GET", r"/api/chat/status")
def _chat_status(h, m, body):
    from . import chat
    return 200, chat.status(), None


@route("POST", r"/api/projects/([0-9a-f]+)/chat")
def _chat(h, m, body):
    from . import chat
    st = chat.status()
    if not st.get("available"):
        return 200, {"available": False, "reply":
                     "AI 채팅을 켜려면 LLM 프로바이더를 설정하세요. " + st.get("hint", "")}, None
    pid = m.group(1)
    _snapshot(pid)                       # enable undo of the agent's edits
    result = chat.run_chat(pid, body["message"])
    result["available"] = True
    return 200, result, None


@route("POST", r"/api/projects/([0-9a-f]+)/render")
def _render(h, m, body):
    r = M.render_project(m.group(1), crf=body.get("crf", 20), preset=body.get("preset", "veryfast"))
    r["url"] = "/files/" + os.path.basename(r["path"])
    try:                                    # 항목 1260 IA-4: 완성본은 프로젝트에 이어진 결과(자산)로 남긴다
        r["asset"] = _register_render(m.group(1), r["path"])["id"]
    except Exception:                       # noqa: BLE001 — 등록 실패가 렌더 응답을 막지 않는다
        traceback.print_exc()
    return 200, r, None


_RENDER_REG_LOCK = threading.Lock()


def _upsert_asset(path, kind, role, source, pid):
    """같은 파일은 같은 자산으로 갱신(중복 없음). 서버는 스레드로 요청을 받으므로 찾기→쓰기는 잠금 안,
    프로브(디코드가 길다)는 잠금 밖."""
    from .. import assets
    media = assets.probe_media(path)
    with _RENDER_REG_LOCK:
        rec = assets.find_by_path(path)
        if rec is None:
            rec = assets.register(path, kind=kind, role=role, probe=False,
                                  source={k: v for k, v in source.items() if v is not None},
                                  projects=[pid] if pid else [])
        rec["media"] = media
        src = rec.setdefault("source", {})
        for k, v in source.items():
            if v is not None:
                src.setdefault(k, v)
        if pid and pid not in rec.setdefault("projects", []):
            rec["projects"].append(pid)
        return assets._write(rec)


def _register_render(pid, path):
    """편집기 완성 렌더 → 프로젝트에 이어진 자산. 구간 미리보기는 등록하지 않는다."""
    return _upsert_asset(path, "video", "render", {"action": "render", "project_id": pid}, pid)


@route("POST", r"/api/projects/([0-9a-f]+)/render_range")
def _render_range(h, m, body):
    r = M.render_range(m.group(1), body["start"], body["end"])
    r["url"] = "/files/" + os.path.basename(r["path"])
    return 200, r, None


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, status, payload, ctype=None, headers=None):
        if isinstance(payload, (dict, list)):
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            ctype = "application/json; charset=utf-8"
        elif isinstance(payload, bytes):
            data = payload
            ctype = ctype or "application/octet-stream"
        else:
            data = str(payload).encode("utf-8")
            ctype = ctype or "text/plain; charset=utf-8"
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET,POST,PUT,PATCH,DELETE")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _page(self, name):
        with open(os.path.join(HERE, name), "rb") as f:
            return self._send(200, f.read(), "text/html; charset=utf-8")

    def _redirect(self, to, status=301):
        q = urlparse(self.path).query
        if q and "?" not in to:
            to += "?" + q                              # 옛 주소의 질의(?project= 등)는 그대로 넘긴다
        self.send_response(status)
        self.send_header("Location", to)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_OPTIONS(self):
        if urlparse(self.path).path.startswith("/contract/"):     # 계약 shim 은 브라우저 사전 확인을 통과시키지 않는다
            self.send_response(403)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self._send(204, b"")

    def _serve_static(self):
        path = urlparse(self.path).path
        # 항목 1260 IA-2: 입구 = 홈, 편집기는 프로젝트 안(/p/<pid>/edit)
        if path == "/":
            return self._page("home.html")
        if path in ("/index.html", "/edit"):      # 옛 편집기 입구 — 가장 최근 프로젝트의 편집기로
            pid = _latest_project()
            return self._redirect("/p/%s/edit" % pid if pid else "/projects", 302)
        if path == "/projects" or re.match(r"^/p/[0-9a-f]+/?$", path):
            return self._page("projects.html")
        mp = re.match(r"^/p/([0-9a-f]+)/edit/?$", path)
        if mp:
            if mp.group(1) not in STORE:
                return self._redirect("/projects", 302)
            return self._page("index.html")
        # 항목 1260 IA-3: 라이브러리(갤러리·시트·보드 흡수)·/system, 옛 주소는 301
        if path in ("/library", "/library/") or re.match(r"^/library/(characters|environments|props|storyboards)/?$", path) \
                or re.match(r"^/a/ast_[0-9a-f]+/?$", path):
            return self._page("library.html")
        if re.match(r"^/library/(characters|environments|props)/[A-Za-z0-9_]+/?$", path) or re.match(r"^/p/[0-9a-f]+/sheets/?$", path) \
                or path in ("/library/sheets", "/library/sheets/"):
            return self._page("sheets.html")
        if re.match(r"^/library/storyboards/sb_[0-9a-f]+/?$", path):
            return self._page("board.html")
        if path in ("/system", "/system/"):
            return self._page("dashboard.html")
        if path in ("/dashboard", "/dashboard.html"):
            return self._redirect("/system")
        if path in ("/gallery", "/gallery.html"):
            return self._redirect("/library")
        if path in ("/board", "/board.html"):
            return self._redirect("/library/storyboards")
        if path in ("/sheets", "/sheets.html"):
            proj = (parse_qs(urlparse(self.path).query).get("project") or [""])[0]
            if re.fullmatch(r"[0-9a-f]+", proj or ""):
                return self._redirect("/p/%s/sheets" % proj)
            return self._redirect("/library/characters")
        if path == "/watch" or path.startswith("/watch/"):
            # read-only public player; the page resolves the asset id (path tail
            # or ?v=) client-side against /api/assets + /files.
            with open(os.path.join(HERE, "viewer.html"), "rb") as f:
                return self._send(200, f.read(), "text/html; charset=utf-8")
        if path == "/live" or re.match(r"^/live/[0-9a-f]{6,32}$", path):
            with open(os.path.join(HERE, "live.html"), "rb") as f:
                return self._send(200, f.read(), "text/html; charset=utf-8")
        mf = re.match(r"^/live-files/([0-9a-f]{6,32})/(.+)$", path)
        if mf:
            fp, ctype = live.resolve_file(mf.group(1), mf.group(2))
            if fp:
                return self._send_file_ranged(fp, ctype)
            return self._send(404, {"error": "not found"})
        if path == "/favicon.ico":                 # 브라우저 자동 요청 — 404 로그 대신 빈 응답
            return self._send(204, b"", "image/x-icon")
        if path.startswith("/files/"):
            name = os.path.basename(path[len("/files/"):])
            fp = os.path.join(OUTPUT_DIR, name)
            if name and os.path.isfile(fp):
                # Range·HEAD — iOS Safari 는 영상 재생에 Range 를 요구한다(/live-files 와 같은 처리)
                return self._send_file_ranged(fp, _FILE_TYPES.get(os.path.splitext(name)[1].lower(),
                                                                   "application/octet-stream"))
        if path.endswith((".css", ".js")):       # static UI assets next to the HTML
            fp = os.path.join(HERE, os.path.basename(path))
            if os.path.isfile(fp):
                ctype = "text/css" if path.endswith(".css") else "application/javascript"
                with open(fp, "rb") as f:
                    return self._send(200, f.read(), ctype + "; charset=utf-8")
        return self._send(404, {"error": "not found"})

    def _send_file_ranged(self, fp, ctype):
        """Range(bytes=a-b) 지원 — iOS Safari 는 영상 재생에 Range 를 요구한다."""
        size = os.path.getsize(fp)
        rng = re.match(r"bytes=(\d*)-(\d*)$", self.headers.get("Range") or "")
        start, end = 0, size - 1
        if rng and rng.group(1) and rng.group(2) and int(rng.group(2)) < int(rng.group(1)):
            rng = None                            # 거꾸로 된 범위는 무시하고 통째(RFC 9110)
        if rng and (rng.group(1) or rng.group(2)):
            if rng.group(1):
                start = int(rng.group(1))
                end = min(int(rng.group(2)), size - 1) if rng.group(2) else size - 1
            else:
                start = max(0, size - int(rng.group(2)))
            if start > end or start >= size:
                self.send_response(416)
                self.send_header("Content-Range", "bytes */%d" % size)
                self.end_headers()
                return
            self.send_response(206)
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
        else:
            self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("X-Content-Type-Options", "nosniff")   # 자막 등 글 파일을 브라우저가 HTML 로 짐작하지 않게
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        self.end_headers()
        if self.command == "HEAD":
            return
        try:
            with open(fp, "rb") as f:
                f.seek(start)
                left = end - start + 1
                while left > 0:
                    buf = f.read(min(262144, left))
                    if not buf:
                        break
                    self.wfile.write(buf)
                    left -= len(buf)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _stream_live(self, job):
        d = live.job_dir(job)
        if not d:
            return self._send(404, {"error": "unknown job"})
        try:
            after = int(self.headers.get("Last-Event-ID") or parse_qs(urlparse(self.path).query).get("after", ["0"])[0])
        except ValueError:
            after = 0
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        try:
            for chunk in live.sse_chunks(d, after):
                self.wfile.write(chunk)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass  # 탭을 닫음 — 흐름 끝
        self.close_connection = True

    def _dispatch(self):
        path = urlparse(self.path).path
        ms = re.match(r"^/api/live/([0-9a-f]{6,32})/events$", path)
        if ms and self.command == "GET":
            return self._stream_live(ms.group(1))
        if not path.startswith(("/api/", "/contract/")):
            return self._serve_static()
        body = {}
        length = int(self.headers.get("Content-Length", 0) or 0)
        if length:
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except json.JSONDecodeError:
                return self._send(400, {"error": "invalid JSON"})
        want = "GET" if self.command == "HEAD" else self.command   # HEAD = GET 머리만(_send 가 본문 생략)
        for method, rx, fn in ROUTES:
            if method != want:
                continue
            mt = rx.match(path)
            if mt:
                try:
                    res = fn(self, mt, body)
                    if res is None:                 # 핸들러가 이미 보냄(파일 Range)
                        return None
                    return self._send(*res)          # (status, payload, ctype[, 추가 응답 머리])
                except (KeyError, FileNotFoundError) as e:
                    return self._send(404, {"error": f"not found: {e}"})
                except ValueError as e:
                    # benign "unknown project_id" etc. — clean 404, no log spam
                    if "Unknown project_id" in str(e):
                        return self._send(404, {"error": str(e)})
                    traceback.print_exc()
                    return self._send(400, {"error": str(e)})
                except Exception as e:  # noqa: BLE001
                    traceback.print_exc()
                    return self._send(400, {"error": str(e)})
        return self._send(404, {"error": f"no route for {self.command} {path}"})

    do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = _dispatch


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=int(os.environ.get("DABWAYO_PORT", 8080)))
    ap.add_argument("--host", default="0.0.0.0")
    args = ap.parse_args()
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"Dabwayo Studio on http://{args.host}:{args.port}")
    print(f"  store : {STORE.root}")
    print(f"  output: {OUTPUT_DIR}")
    srv.serve_forever()


if __name__ == "__main__":
    main()
