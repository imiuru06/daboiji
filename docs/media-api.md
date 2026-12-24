# AIStack 미디어 API — 다봐요가 쓰는 계약 (항목 1260 후속, 2026-12-24)

다봐요는 AIStack 코드·폴더를 import 하거나 읽지 않고 **이 HTTP API 만** 쓴다. 서버는 AIStack `host/lib/media_api.py`(루프백 `127.0.0.1:18790`, launchd `com.aistack.media-api`).
다봐요 설정 값은 환경변수(런처가 줌): `DABWAYO_MEDIA_API`(주소 하나) · `DABWAYO_MEDIA_TOKEN_FILE`(호출자 토큰 파일 경로) · `DABWAYO_MEDIA_CALLER`(호출자 이름, 기본 `dabwayo`).
주소가 없으면 기능 꺼짐(화면은 뜸, 작업 요청만 501). API 가 안 닿으면 목록은 오류 한 줄, 작업 요청은 502 「미디어 API에 연결할 수 없음」.

## 인증
`Authorization: Bearer <값>` + `X-Media-Caller: <이름>` — 값은 AIStack 쪽 `~/.config/aistack/media-api-callers/<이름>.token`. 토큰은 다봐요 서버 안에서만 쓰고 브라우저로 나가지 않는다. `/v1/health` 만 인증 없음.

## 엔드포인트
| 메서드·경로 | 뜻 |
|---|---|
| `GET /v1/health` | `{ok, kinds[]}` |
| `GET /v1/kinds[?kind=K]` | 기능 종류·라우트·엔진(describe) |
| `POST /v1/jobs` | `{kind, params{}, job_id?, project_id?}` → `202 {job_id, status:"accepted", links}` |
| `GET /v1/jobs[?limit=N]` | `{enabled, jobs:[job.json…]}` |
| `GET /v1/jobs/<id>` | job.json + `files[]` + `exit{state,rc,result,error}`. 폴더 전엔 `{status:"accepted"}`, 폴더 전에 실행기가 죽으면 `{status:"failed",error,exit}` |
| `GET /v1/jobs/<id>/events` | SSE. `Last-Event-ID`(또는 `?after=N`) 이어받기, 끝 이벤트에서 닫힘, 15초마다 `event: ping` |
| `GET /v1/jobs/<id>/files/<상대경로>` | 작업 폴더 안 결과·프레임(`frames/x.jpg`)·보고서. `Range`·`HEAD` 지원, 허용 확장자만 |
| `GET /v1/jobs/<id>/result` | 끝난 작업의 결과 파일(`job.out`) |
| `POST /v1/jobs/<id>/cancel` | `{ok:true}` / 404 / 409(이미 끝남 또는 시작 전) |

params 이름: `input language voice instructions engine profile response_format speed approval_id source shots from_job project_id width height seed steps frames fps negative image image_b64`. `out` 은 받지 않는다(결과는 늘 작업 폴더 안).

## 다봐요 쪽 사용처
- `/live`·`/api/live/*`·`/live-files/*` — 브라우저 주소는 그대로, 서버가 API 로 이어 줌(`studio/live.py`)
- 다시 만들기(KEEP/DROP) — `POST /v1/jobs {kind:"edit.autocut", params:{from_job, shots:"s-e,…"}, job_id:<새 id>}`
- 계약 shim(`/contract/*`, MCP 의 원격 TTS·영상 주소) — 제출 → 상태 폴링 → 결과 바이트
- 자산 등록(`POST /api/live/<job>/asset`, AIStack 이 done 때 부름) — 결과를 API 에서 내려받아 `DABWAYO_OUTPUT/live_assets/<job>/` 에 둠

시험은 `tests/conftest.py` 의 가짜 API(`media_api` 픽스처)로 이 계약만 확인한다.
