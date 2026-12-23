"""시험이 실제 저장소(.vf_projects·output)에 쓰지 않게 — 항목 1260.

dabwayo.service 는 import 때 DABWAYO_STORE·DABWAYO_OUTPUT(없으면 cwd/.vf_projects)를 정한다.
다봐요 체크아웃을 cwd 로 시험을 돌리면 test_storyboards 등이 라이브 저장소에 프로젝트를 남겼다
(2026-12-23 23:5x 「reuse」 등 34개). 그래서 어떤 시험 모듈보다 먼저 임시 폴더를 가리킨다.
"""
import os
import tempfile

_ROOT = tempfile.mkdtemp(prefix="dabwayo-test-")
os.environ["DABWAYO_STORE"] = os.path.join(_ROOT, "store")
os.environ["DABWAYO_OUTPUT"] = os.path.join(_ROOT, "output")
os.makedirs(os.environ["DABWAYO_OUTPUT"], exist_ok=True)
