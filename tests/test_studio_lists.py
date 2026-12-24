"""Studio 목록 커서 계약·요약 색인(IA-1) + 보드 prop·/files Range·HEAD·favicon(IA-0) — 항목 1260."""
import json
import os
import threading
import time
import urllib.error
import urllib.request

import pytest


@pytest.fixture
def studio(tmp_path, monkeypatch):
    from dabwayo.service import STORE
    from dabwayo.studio import server
    store, out = tmp_path / "store", tmp_path / "out"
    store.mkdir(), out.mkdir()
    monkeypatch.setattr(STORE, "root", str(store))
    monkeypatch.setattr(server, "OUTPUT_DIR", str(out))
    from http.server import ThreadingHTTPServer
    srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield "http://127.0.0.1:%d" % srv.server_address[1], store, out
    srv.shutdown()


def _req(url, method="GET", headers=None):
    req = urllib.request.Request(url, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


def _j(url):
    st, _, body = _req(url)
    return st, json.loads(body or b"{}")


def _projects(store, n, t0=1_700_000_000):
    for i in range(n):
        w, h = ((1080, 1920), (1920, 1080), (1000, 1000))[i % 3]
        p = store / ("%012x.json" % (0xabc000 + i))
        p.write_text(json.dumps({"name": "p%02d" % i, "width": w, "height": h, "fps": 30, "tracks": []}))
        os.utime(p, (t0 + i, t0 + i))        # 만든 순서 = 수정 순서(p00 가장 오래됨)
    (store / "_activity.json").write_text("[]")   # 밑줄 파일은 프로젝트가 아님


def _walk(url_first):
    """커서를 끝까지 따라가며 모든 항목 id 를 모은다."""
    ids, url, pages = [], url_first, 0
    while True:
        st, d = _j(url)
        assert st == 200, d
        ids += [it["id"] for it in d["items"]]
        pages += 1
        if not d["next_cursor"]:
            return ids, pages, d
        sep = "&" if "?" in url_first else "?"
        url = url_first + sep + "cursor=" + d["next_cursor"]


# ---- IA-0 -----------------------------------------------------------------
@pytest.mark.parametrize("kind", ["character", "environment", "prop"])
def test_reference_kinds_list_200(studio, kind):
    base, _, _ = studio
    st, d = _j(base + "/api/references/" + kind)
    assert st == 200 and d["ok"] and d["references"] == []
    req = urllib.request.Request(base + "/api/references/" + kind, method="POST",
                                 data=json.dumps({"name": "x"}).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        assert r.status == 200
    st, d = _j(base + "/api/references/" + kind)
    assert st == 200 and d["count"] == 1


@pytest.mark.parametrize("rng,code,clen,crange", [
    (None, 200, 1000, None),
    ("bytes=0-99", 206, 100, "bytes 0-99/1000"),
    ("bytes=900-", 206, 100, "bytes 900-999/1000"),
    ("bytes=-10", 206, 10, "bytes 990-999/1000"),
    ("bytes=5000-", 416, None, "bytes */1000"),
])
def test_files_range(studio, rng, code, clen, crange):
    base, _, out = studio
    (out / "clip.mp4").write_bytes(bytes(range(250)) * 4)
    st, h, body = _req(base + "/files/clip.mp4", headers={"Range": rng} if rng else {})
    assert st == code
    if clen is not None:
        assert len(body) == clen and h["Content-Type"] == "video/mp4" and h["Accept-Ranges"] == "bytes"
    if crange:
        assert h["Content-Range"] == crange


@pytest.mark.parametrize("path,code,ctype", [
    ("/files/clip.mp4", 200, "video/mp4"),
    ("/files/still.png", 200, "image/png"),
    ("/files/missing.mp4", 404, None),
    ("/files/../../etc/passwd", 404, None),
])
def test_files_head_and_guard(studio, path, code, ctype):
    base, _, out = studio
    (out / "clip.mp4").write_bytes(b"x" * 1000)
    (out / "still.png").write_bytes(b"\x89PNG" + b"x" * 20)
    st, h, body = _req(base + path, method="HEAD")
    assert st == code and body == b""
    if ctype:
        assert h["Content-Type"] == ctype and int(h["Content-Length"]) > 0


def test_favicon_no_404(studio):
    base, _, _ = studio
    assert _req(base + "/favicon.ico")[0] == 204


# ---- IA-1 -----------------------------------------------------------------
def test_old_shapes_unchanged_without_limit(studio):
    base, store, _ = studio
    _projects(store, 3)
    st, d = _j(base + "/api/projects")
    assert st == 200 and set(d) == {"projects"} and len(d["projects"]) == 3
    assert set(d["projects"][0]) == {"id", "name", "resolution"}
    assert set(_j(base + "/api/assets")[1]) == {"assets"}
    assert set(_j(base + "/api/storyboards")[1]) >= {"ok", "count", "storyboards"}
    assert set(_j(base + "/api/references/character")[1]) >= {"ok", "count", "references"}


@pytest.mark.parametrize("sort,first", [("-updated", "p69"), ("name", "p00")])
def test_projects_cursor_walk_complete(studio, sort, first):
    base, store, _ = studio
    _projects(store, 70)
    ids, pages, last = _walk(base + "/api/projects?limit=30&sort=" + sort)
    assert pages == 3 and len(ids) == 70 and len(set(ids)) == 70
    st, d = _j(base + "/api/projects?limit=30&sort=" + sort)
    assert d["total"] == 70 and d["sort"] == sort and d["limit"] == 30
    assert set(d["items"][0]) >= {"id", "name", "resolution", "aspect", "fps", "tracks", "updated", "created"}
    assert not any(k.startswith("_") for k in d["items"][0])
    assert d["items"][0]["name"] == first
    assert d["items"][0]["created"] is None      # 프로젝트 기록엔 만든 시각이 없다 — 파일 시각으로 꾸미지 않음


def test_cursor_stable_when_items_added_and_removed_between_pages(studio):
    base, store, _ = studio
    _projects(store, 10)
    st, d1 = _j(base + "/api/projects?limit=4")
    seen = [it["id"] for it in d1["items"]]            # p09..p06
    newer = store / "ffffffffffff.json"                # 새 항목(가장 최근) — 다음 쪽에 섞이면 안 됨
    newer.write_text(json.dumps({"name": "new", "width": 1, "height": 1}))
    os.utime(newer, (1_800_000_000,) * 2)
    os.remove(store / ("%012x.json" % (0xabc000 + 5)))  # 아직 안 본 p05 를 지움
    ids, url = [], base + "/api/projects?limit=4&cursor=" + d1["next_cursor"]
    while url:
        st, d = _j(url)
        ids += [it["id"] for it in d["items"]]
        url = base + "/api/projects?limit=4&cursor=" + d["next_cursor"] if d["next_cursor"] else None
    names = {i: json.loads((store / (i + ".json")).read_text())["name"] for i in seen + ids}
    assert [names[i] for i in seen + ids] == ["p09", "p08", "p07", "p06", "p04", "p03", "p02", "p01", "p00"]


@pytest.mark.parametrize("query,code", [
    ("limit=0", 400), ("limit=abc", 400), ("limit=-3", 400),
    ("limit=30&sort=bogus", 400), ("cursor=@@@", 400),
    ("limit=500", 200), ("limit=1", 200),
    ("limit=5&sort=-created", 400),           # 프로젝트는 만든 시각이 없어 -created 를 안 받는다
])
def test_param_validation(studio, query, code):
    base, store, _ = studio
    _projects(store, 3)
    st, d = _j(base + "/api/projects?" + query)
    assert st == code, d
    if query == "limit=500":
        assert d["limit"] == 100


def test_cursor_from_other_sort_rejected(studio):
    base, store, _ = studio
    _projects(store, 5)
    cur = _j(base + "/api/projects?limit=2&sort=name")[1]["next_cursor"]
    st, d = _j(base + "/api/projects?limit=2&sort=-updated&cursor=" + cur)
    assert st == 400 and "sort" in d["error"]


@pytest.mark.parametrize("query,expect", [
    ("q=P0", 10), ("q=p69", 1), ("q=zzz", 0),
    ("aspect=9:16", 24), ("aspect=16:9", 23), ("aspect=1:1", 23),
    ("aspect=9:16&q=p6", 4),
])
def test_projects_search_and_filter(studio, query, expect):
    base, store, _ = studio
    _projects(store, 70)
    st, d = _j(base + "/api/projects?limit=100&" + query)
    assert st == 200 and d["total"] == expect == len(d["items"])


def test_assets_filters_and_index_cache(studio):
    base, store, _ = studio
    from dabwayo import assets
    adir = assets.assets_dir()
    for i in range(12):
        rec = {"id": "ast_%04x" % i, "kind": "video" if i % 3 == 0 else "image",
               "role": "raw" if i % 2 else "reference", "path": "/x/f%d.mp4" % i,
               "projects": ["aaa"] if i < 5 else [], "created": "2026"}
        with open(os.path.join(adir, rec["id"] + ".json"), "w") as f:
            json.dump(rec, f)
    for q, n in (("kind=video", 4), ("kind=image&role=raw", 4), ("project=aaa", 5), ("kind=audio", 0)):
        st, d = _j(base + "/api/assets?limit=50&" + q)
        assert st == 200 and d["total"] == n, (q, d)
    st, d = _j(base + "/api/assets?limit=5")
    assert d["items"][0]["file"] == "/api/assets/%s/file" % d["items"][0]["id"] and d["next_cursor"]
    # 바뀐 파일만 다시 읽는다 — 내용을 바꾸면(크기·mtime 변화) 새 값이 나간다
    p = os.path.join(adir, "ast_0000.json")
    rec = json.load(open(p)); rec["role"] = "edited-role"
    time.sleep(0.01)
    with open(p, "w") as f:
        json.dump(rec, f)
    st, d = _j(base + "/api/assets?limit=50&role=edited-role")
    assert d["total"] == 1
    # 지워진 파일은 빠진다
    os.remove(p)
    assert _j(base + "/api/assets?limit=50")[1]["total"] == 11


def test_filter_not_allowed_is_ignored_on_unfiltered_lists(studio):
    base, _, _ = studio
    st, d = _j(base + "/api/storyboards?limit=10&kind=video")   # 허용 키가 아니면 무시
    assert st == 200 and d["items"] == [] and d["next_cursor"] is None and d["total"] == 0


def test_storyboards_and_prop_refs_paged(studio):
    base, _, _ = studio
    for i in range(3):
        req = urllib.request.Request(base + "/api/storyboards", method="POST",
                                     data=json.dumps({"name": "sb%d" % i}).encode())
        urllib.request.urlopen(req, timeout=10).read()
        req = urllib.request.Request(base + "/api/references/prop", method="POST",
                                     data=json.dumps({"name": "prop%d" % i}).encode())
        urllib.request.urlopen(req, timeout=10).read()
    ids, pages, _ = _walk(base + "/api/storyboards?limit=2&sort=name")
    assert pages == 2 and len(ids) == 3
    st, d = _j(base + "/api/references/prop?limit=10&sort=name")
    assert [it["name"] for it in d["items"]] == ["prop0", "prop1", "prop2"]
    assert set(d["items"][0]) >= {"id", "name", "variants", "base_refs", "updated"}


@pytest.mark.parametrize("bad", ['{"name": "a", "tracks": null}', "null", "[]", "{broken", '"str"'])
def test_one_bad_file_does_not_break_paged_list(studio, bad):
    base, store, _ = studio
    _projects(store, 3)
    (store / "badbadbadbad.json").write_text(bad)
    st, d = _j(base + "/api/projects?limit=10")
    assert st == 200 and d["total"] == 3   # 깨진·모양 다른 파일은 빠지고 나머지 셋은 그대로
    assert {it["name"] for it in d["items"]} >= {"p00", "p01", "p02"}


def test_assets_created_sort_uses_record_not_file_time(studio):
    base, _, _ = studio
    from dabwayo import assets
    adir = assets.assets_dir()
    for i, created in enumerate(["2026-01-01 00:00:00", "2026-03-01 00:00:00", "2026-02-01 00:00:00"]):
        with open(os.path.join(adir, "ast_%04x.json" % i), "w") as f:
            json.dump({"id": "ast_%04x" % i, "kind": "image", "role": "r", "created": created}, f)
    # 가장 오래된 것을 나중에 다시 저장(os.replace 처럼 새 파일) — -created 순서는 그대로여야 한다
    p = os.path.join(adir, "ast_0000.json")
    rec = json.load(open(p)); rec["role"] = "edited"
    tmp = p + ".tmp"
    with open(tmp, "w") as f:
        json.dump(rec, f)
    os.replace(tmp, p)
    st, d = _j(base + "/api/assets?limit=10&sort=-created")
    assert st == 200 and [it["id"] for it in d["items"]] == ["ast_0001", "ast_0002", "ast_0000"]
    assert d["items"][0]["created"].startswith("2026-03-01")
    st, d = _j(base + "/api/assets?limit=10&sort=-updated")
    assert d["items"][0]["id"] == "ast_0000"


@pytest.mark.parametrize("path", ["/api/projects", "/api/projects?limit=5", "/api/storyboards", "/live"])
def test_head_mirrors_get_without_body(studio, path):
    base, store, _ = studio
    _projects(store, 2)
    gst, gh, gbody = _req(base + path)
    hst, hh, hbody = _req(base + path, method="HEAD")
    assert hst == gst == 200 and hbody == b"" and int(hh["Content-Length"]) == len(gbody)


@pytest.mark.parametrize("created", [float("nan"), 1e30, -5, "not a date", None])
def test_corrupt_created_keeps_asset_listed(studio, created):
    base, _, _ = studio
    from dabwayo import assets
    with open(os.path.join(assets.assets_dir(), "ast_00aa.json"), "w") as f:
        f.write(json.dumps({"id": "ast_00aa", "kind": "image", "role": "r", "created": created}))
    st, d = _j(base + "/api/assets?limit=10&sort=-created")
    assert st == 200 and d["total"] == 1 and d["items"][0]["created"] is None


# ---- IA-2: 입구·주소(항목 1260) ------------------------------------------------
def _noredirect(url):
    class NoRedir(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None
    op = urllib.request.build_opener(NoRedir)
    try:
        with op.open(url, timeout=10) as r:
            return r.status, dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers)


@pytest.mark.parametrize("path,marker", [
    ("/", b'data-tab="home"'),
    ("/projects", b'data-tab="projects"'),
    ("/p/abc000/", b'data-tab="projects"'),
    ("/p/abc000/edit", b"/studio.js"),
])
def test_ia2_pages(studio, path, marker):
    base, store, _ = studio
    _projects(store, 1)
    path = path.replace("abc000", "%012x" % 0xabc000)
    st, h, body = _req(base + path)
    assert st == 200 and marker in body and h["Content-Type"].startswith("text/html")
    if path != "/p/%012x/edit" % 0xabc000:
        assert b"/shell.js" in body and b"/app.css" in body


@pytest.mark.parametrize("n,path,to", [
    (3, "/index.html", "/p/%012x/edit" % (0xabc000 + 2)),   # 옛 편집기 입구 = 가장 최근 수정 프로젝트
    (0, "/index.html", "/projects"),
    (3, "/p/ffffffffffff/edit", "/projects"),                 # 없는 프로젝트의 편집기
])
def test_ia2_redirects(studio, n, path, to):
    base, store, _ = studio
    _projects(store, n)
    st, h = _noredirect(base + path)
    assert st == 302 and h["Location"] == to


def test_ia2_project_list_has_thumb(studio):
    base, store, out = studio
    _projects(store, 2)
    (out / ("_preview_%012x.png" % 0xabc000)).write_bytes(b"\x89PNG")
    d = _j(base + "/api/projects?limit=10&sort=name")[1]
    assert d["items"][0]["thumb"] == "/files/_preview_%012x.png" % 0xabc000 and d["items"][1]["thumb"] is None


@pytest.mark.parametrize("name", ["app.css", "shell.js", "home.html", "projects.html"])
def test_ia2_files_follow_tokens_and_unslop(name):
    import re
    src = open(os.path.join(os.path.dirname(__file__), "..", "dabwayo", "studio", name), encoding="utf-8").read()
    assert not re.search(r"(?<![&\w])#[0-9a-fA-F]{3,8}\b", src), "색은 theme.css 토큰만"
    assert not re.search(r"font-weight\s*:\s*[6-9]00", src) and "uppercase" not in src
    assert not re.search(r"animation\s*:", src), "IA 화면은 반복·장식 움직임 없음"


@pytest.mark.parametrize("rng,code,n", [(None, 200, 1000), ("bytes=10-19", 206, 10)])
def test_asset_file_by_id_ranged(studio, tmp_path, rng, code, n):
    base, _, _ = studio
    from dabwayo import assets
    f = tmp_path / "elsewhere.mp4"           # output 폴더 밖 — 옛 /files/ 로는 404 이던 자리
    f.write_bytes(b"v" * 1000)
    rec = assets.register(str(f), kind="video", role="raw", probe=False)
    st, h, body = _req(base + "/api/assets/%s/file" % rec["id"], headers={"Range": rng} if rng else {})
    assert st == code and len(body) == n and h["Content-Type"] == "video/mp4"


def test_ia2b_live_uses_single_shell(studio):
    """/live 도 같은 셸(shell.js → ui.js 호환층) — 탭 4개, 옛 5탭 TABS 없음."""
    base, _, _ = studio
    body = _req(base + "/live")[2]
    assert body.index(b"/shell.js") < body.index(b"/ui.js") and b"/app.css" in body
    ui = _req(base + "/ui.js")[2]
    assert b"APP" in ui and b"TABS" not in ui
    shell = _req(base + "/shell.js")[2].decode()
    for label in ("홈", "프로젝트", "작업", "라이브러리"):
        assert '"%s"' % label in shell


# ---- IA-3: 라이브러리·/system·옛 주소 301(항목 1260) -------------------------------
@pytest.mark.parametrize("path,page", [
    ("/library", b'id="seg"'), ("/library/characters", b'id="seg"'), ("/library/props", b'id="seg"'),
    ("/library/storyboards", b'id="seg"'), ("/a/ast_00ab", b'id="seg"'),
    ("/library/characters/char_1a2b", b"DEEP_KIND"), ("/library/props/prop_9", b"DEEP_KIND"), ("/p/abc123/sheets", b"DEEP_KIND"),
    ("/library/storyboards/sb_12ab", b"/library/storyboards/"), ("/system", "엔진·도구".encode()),
    ("/system/", "엔진·도구".encode()), ("/library/sheets", b"DEEP_KIND"),
])
def test_ia3_pages(studio, path, page):
    base, _, _ = studio
    st, h, body = _req(base + path)
    assert st == 200 and h["Content-Type"].startswith("text/html") and b"/shell.js" in body and page in body


@pytest.mark.parametrize("path,to", [
    ("/gallery", "/library"), ("/gallery.html", "/library"), ("/dashboard", "/system"),
    ("/board", "/library/storyboards"), ("/sheets", "/library/characters"),
    ("/sheets?project=abc123", "/p/abc123/sheets?project=abc123"),
    ("/sheets?project=../x", "/library/characters?project=../x"),
])
def test_ia3_old_addresses_301(studio, path, to):
    base, _, _ = studio
    st, h = _noredirect(base + path)
    assert st == 301 and h["Location"] == to


def test_ia3_reference_thumb(studio):
    base, store, _ = studio
    from dabwayo import reference as R
    a = R.create("character", "with-ref", "")
    R.attach_ref("character", a["id"], "ast_00aa")
    R.create("character", "no-ref", "")
    items = {it["name"]: it for it in _j(base + "/api/references/character?limit=10")[1]["items"]}
    assert items["with-ref"]["thumb"] == "/api/assets/ast_00aa/file" and items["no-ref"]["thumb"] is None


@pytest.mark.parametrize("name", ["library.html", "dashboard.html", "sheets.html", "board.html"])
def test_ia3_pages_use_tokens(name):
    import re
    src = open(os.path.join(os.path.dirname(__file__), "..", "dabwayo", "studio", name), encoding="utf-8").read()
    assert not re.search(r"(?<![&\w])#[0-9a-fA-F]{3,8}\b", src)
    assert "/shell.js" in src and "themeBtn" not in src


def test_ia3_review_fixes_static():
    """IA-3 검토: 지운 #projHint 참조 없음, 칸 클릭이 section 을 미리 바꾸지 않음, 굵기 ≤500."""
    import re as _re
    d = os.path.join(os.path.dirname(__file__), "..", "dabwayo", "studio")
    rd = lambda n: open(os.path.join(d, n), encoding="utf-8").read()
    assert "projHint" not in rd("sheets.html")
    assert "section = a.dataset.s" not in rd("library.html")
    # IA-5: 날 JSON·id 입력은 접힌 「고급」 칸 안에만, 겉에는 고르는 칸
    sh = rd("sheets.html")
    assert "attrs json" not in sh and "prompt fragment" not in sh and "🗑" not in sh
    assert "openPicker" in sh and "data-attr" in sh and sh.index('id="attachAid"') > sh.index('class="adv"')
    for n in ("sheets.html", "board.html", "library.html", "dashboard.html"):
        assert not _re.search(r"font-weight:\s*[6-9]\d\d", rd(n)), n
    # IA-6: 공용 .btn 은 채움 없음(테두리), /p 작업 칸은 사람 말, 편집기 결과물 고르기는 id 가 아닌 이름·썸네일
    th = rd("theme.css"); btn = th[th.index(".btn{"):th.index("}", th.index(".btn{"))]
    assert "background:transparent" in btn and "var(--accent-fg)" not in btn
    assert 'A.say("action", j.kind)' in rd("projects.html") and 'A.say("status", j.status)' in rd("projects.html")
    ix, sj = rd("index.html"), rd("studio.js")
    assert '<select id="mediaSel">' not in ix and 'id="mediaPick"' in ix and "a.id.slice(0,12)" not in sj and "mediaName(a)" in sj


def test_ia4_render_registers_one_project_asset(tmp_path):
    """IA-4: 완성 렌더는 프로젝트에 이어진 자산 하나 — 다시 렌더해도 같은 자산을 갱신한다."""
    from dabwayo.studio import server as S
    f = tmp_path / "abc123.mp4"
    f.write_bytes(b"\x00" * 16)
    a = S._register_render("abc123", str(f))
    b = S._register_render("abc123", str(f))
    assert a["id"] == b["id"] and b["role"] == "render"
    assert b["projects"] == ["abc123"] and b["source"]["project_id"] == "abc123"
    # 동시 첫 렌더 두 번도 자산 하나(스레드 서버, 찾기→쓰기 잠금)
    import threading as _t
    g = tmp_path / "def456.mp4"
    g.write_bytes(b"\x00" * 16)
    ts = [_t.Thread(target=S._register_render, args=("def456", str(g))) for _ in range(4)]
    [t.start() for t in ts]; [t.join() for t in ts]
    from dabwayo import assets as _A
    assert sum(1 for r in _A.list_assets() if r.get("path") == str(g)) == 1


def test_ia3b_editor_loads_tokens_not_theme():
    """IA-3b: 편집기는 tokens.css+editor.css 만(theme.css 의 공용 .btn·.tl-* 가 새지 않게), studio.css 없음."""
    d = os.path.join(os.path.dirname(__file__), "..", "dabwayo", "studio")
    html = open(os.path.join(d, "index.html"), encoding="utf-8").read()
    assert "/tokens.css" in html and "/editor.css" in html
    assert "/theme.css" not in html and "/studio.css" not in html
    assert open(os.path.join(d, "theme.css"), encoding="utf-8").read().startswith('@import url("/tokens.css");')
    import re
    css = open(os.path.join(d, "editor.css"), encoding="utf-8").read()
    assert not re.search(r"(?<![&\w])#[0-9a-fA-F]{3,8}\b|rgba\(|uppercase|@keyframes|font-weight:\s*[6-9]00", css)
    # 편집기가 쓰는 var(--x) 는 모두 tokens.css 에 있어야 한다(theme.css 를 싣지 않으므로)
    defined = set(re.findall(r"(--[\w-]+)\s*:", open(os.path.join(d, "tokens.css"), encoding="utf-8").read()))
    for n in ("editor.css", "studio.js", "index.html"):
        src = open(os.path.join(d, n), encoding="utf-8").read()
        used = set(re.findall(r"var\((--[\w-]+)", src)) | set(re.findall(r"_mix\('(--[\w-]+)'", src))
        assert used <= defined, (n, sorted(used - defined))
    # IA-5: 편집기는 이모지·기호 아이콘 없이 글자 버튼 한 벌(▶ ⏸ ↻ ✎ 🗑 🎬 🖼 ＋ ⚙ 💡 등), 토글 스위치 없음
    glyphs = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\u23E9-\u23FA\u21B6\u21BB\u25B6\u25AD\uFF0B\u29C9]")
    for n in ("index.html", "studio.js"):
        hit = glyphs.search(open(os.path.join(d, n), encoding="utf-8").read())
        assert not hit, (n, hit.group(0))
    assert ".switch" not in css and 'class="switch"' not in html


@pytest.mark.parametrize("job,state,want", [
    ("e2e0a1", {"status": "done", "out": "autocut.mp4", "kind": "edit.autocut", "project_id": "3b249ec076b9", "engine": "ffmpeg"}, 200),
    ("e2e0a2", {"status": "running", "out": None, "kind": "edit.autocut"}, 409),           # 끝나지 않음
    ("e2e0a3", {"status": "done", "out": "../../etc/passwd", "kind": "edit.autocut"}, 404),  # 폴더 밖 경로
    ("e2e0a4", {"status": "done", "out": "events.json", "kind": "edit.autocut"}, 404),       # 결과 파일이 없음
    ("ffff99", None, 404),                                                                 # 없는 작업
])
def test_ia4_live_result_becomes_asset(media_api, tmp_path, monkeypatch, job, state, want):
    """IA-4 ⑤: 끝난 진행 작업 결과 → source.job_id·project_id 를 단 자산, 같은 작업을 두 번 보내도 하나.
    결과는 작업 폴더를 읽지 않고 미디어 API 에서 내려받는다."""
    import re as _re
    from dabwayo.studio import server as S
    from dabwayo import assets as _A
    if state is not None:
        (tmp_path / "live" / job).mkdir()
        (tmp_path / "live" / job / "job.json").write_text(json.dumps(dict(state, job_id=job)), encoding="utf-8")
        (tmp_path / "live" / job / "autocut.mp4").write_bytes(b"\x00" * 16)
    m = _re.match(r"/api/live/([0-9a-f]{6,32})/asset", "/api/live/%s/asset" % job)
    st, body, _ = S._live_asset(None, m, {"path": "/etc/passwd"})
    assert st == want, body
    if want == 200:
        rec = _A.get(body["asset"])
        assert rec["source"]["job_id"] == job and rec["source"]["project_id"] == "3b249ec076b9"
        assert rec["projects"] == ["3b249ec076b9"] and rec["role"] == "edited" and rec["kind"] == "video"
        assert S._live_asset(None, m, {})[1]["asset"] == body["asset"]
