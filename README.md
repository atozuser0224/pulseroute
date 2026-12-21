# PulseRoute (하루 · Haru)

> 알림 기반 실시간 동적 시간표·동선 퍼스널 에이전트

PulseRoute(제품명 **하루**)는 KakaoTalk·Samsung Messages 알림을 읽어 약속의 변경·새 약속을 감지하고, 이동 시간과 기존 일정에 미치는 영향을 계산한 뒤 **필요한 순간에만** 일정 패치를 제안하거나 안전하고 되돌릴 수 있는 변경을 자동 반영하는 개인 일정·동선 에이전트입니다. 현재 위치와 ETA로 일정 준수 여부를 결정론적으로 점검해 지각 위험 시 SOFT 일정은 자동으로 미루고 HARD 일정은 시각을 유지한 채 지연 경고와 최적 동선을 제시합니다. **판단은 OpenGateway Decisions API(`sionic-ai/jev-omni`)가 `noul`/`choice`/`score` 확률·선택·점수로 답하고, 코드는 날짜·장소 추출, 경로 산술, 임계값, HARD 일정 보호 같은 안전 불변식을 담당합니다.** 채팅 LLM은 최종 문장과 도구 호출을 만들고, 판단 모델이 꺼져 있거나 호출에 실패하면 기존 결정론 폴백으로 동작합니다.

해커톤 프로토타입으로 시작했지만 인증·멀티유저, 플러그인 카탈로그, Android 알림 수집기, 이벤트 훅 자동화, 회귀 테스트까지 붙여 둔 저장소입니다. 제품·기술 방향은 [docs/DIRECTION.md](docs/DIRECTION.md)에 따로 정리해 뒀습니다.

---

## 1. 프로젝트 개요

사용자는 하루에도 여러 번 "7시 약속 장소가 바뀌었다", "단톡방에서 만나자는 얘기가 나왔다"는 알림을 받습니다. 기존 캘린더는 이 변화를 스스로 해석하지 못하고, 범용 챗봇은 매번 사용자가 상황을 설명해야 합니다. PulseRoute는 알림 스트림을 입력으로 받아 다음을 수행합니다.

1. 알림이 실제로 사용자의 일정을 바꾸는지 판단합니다.
2. 바뀐다면 대중교통·택시 경로와 후속 일정 충돌을 결정론적으로 계산합니다.
3. 일정 변경안과 답장 초안을 함께 제시하고, 사용자의 승인·거절을 이력으로 반영합니다.
4. 이동 블록·유연 일정·고신뢰 새 약속·완료 처리와 지각 시 SOFT 일정 시각 조정처럼 안전하고 되돌릴 수 있는 변경은 기본 자동 반영하고, 중요 일정 변경·취소는 승인 후 반영합니다.

### 핵심 원칙

| 원칙 | 의미 | 구현 근거 |
|---|---|---|
| **기본은 침묵 (Silence by Default)** | 확신이 없거나 사용자와 무관한 대화에는 개입하지 않습니다. | `SILENT`·`NO_CHANGE`·`HOLD` 결정으로 조용히 기록하고, 사용자에게 알림을 띄우지 않습니다. |
| **시간·경로 계산은 코드로 (Deterministic Math)** | 시간·거리·재배치·준수 판단을 LLM에 맡기지 않습니다. | `backend/routing.py`·`backend/scheduler.py`·`backend/adherence.py`가 이동 시간, 일정 diff, ETA 기반 지각/미참석 판정과 지각 경고를 계산하고, 에이전트는 도구 호출 결과만 사용합니다. |
| **중요한 변경은 확인 후 반영 (Human-in-the-Loop)** | 일정은 시스템이 임의로 확정하지 않습니다. | `ACTION_PROPOSED`는 승인 대기 상태로 저장되고, 승인·거절 이력이 `action_history`에 남아 다음 제안에 반영됩니다. 자동 반영은 `backend/policy.py`가 허용한 안전·가역 범주만 통과하며, 모든 자동 반영은 `AUTO_APPLIED` 알림으로 되돌리기를 제공하고 중요 일정(HARD)·장소 변경·취소는 승인 대기로 남깁니다. |

---

## 2. 로컬 실행 방법

### 준비물

- Python 3.11
- [uv](https://docs.astral.sh/uv/) (권장) 또는 `pip`
- Git

API 키 없이도 실행됩니다. 기본값 `ROUTING_MODE=auto`는 NCP 키가 있으면 네이버 지도/경로를, 없으면 키 없는 OSRM·OpenStreetMap 지도/경로를 사용합니다. `DEEPSEEK_API_KEY`(또는 `OPEN_GATEWAY_API_KEY`)가 없으면 같은 도구를 실행하는 로컬 폴백 에이전트로 동작합니다. `ROUTING_MODE=mock`으로 고정하면 5개 시나리오를 완전 오프라인으로 재현할 수 있습니다.

### Windows PowerShell

```powershell
uv venv --python 3.11 .venv
.\.venv\Scripts\Activate.ps1
uv pip install -r requirements.txt
Copy-Item .env.example .env
uvicorn backend.main:app --host 0.0.0.0 --port 8000
```

PowerShell 실행 정책 때문에 활성화가 막히면 현재 세션에만 허용한 뒤 다시 실행합니다.

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
```

### Linux / macOS

```bash
uv venv --python 3.11 .venv
source .venv/bin/activate
uv pip install -r requirements.txt
cp .env.example .env
uvicorn backend.main:app --host 0.0.0.0 --port 8000
```

`uv`를 사용하지 않는 경우 가상환경을 만든 뒤 `python -m pip install -r requirements.txt`로 설치해도 동일합니다.

### 확인

- 웹 UI 및 API: <http://localhost:8000>
- 헬스 체크: <http://localhost:8000/api/health> → `{"ok": true}`
- SQLite DB: 프로젝트 루트의 `pulseroute.db` (첫 실행 시 `data/` 시드로 초기화). 로그인 사용자 데이터는 `users/<uid>/pulseroute.db`에 분리 저장됩니다.
- 실행 추적: `traces/*.json`

5개 시나리오를 한 번에 검증합니다.

```bash
python scripts/run_scenarios.py
```

### 테스트

```powershell
uv pip install -r requirements-dev.txt
.\.venv\Scripts\python -m pytest -q
```

Linux/macOS에서는 `source .venv/bin/activate` 후 `python -m pytest -q`를 실행합니다. `pytest.ini`가 `tests/`를 대상으로 하며, `tests/conftest.py`는 임시 디렉터리에서 `AGENT_MODE=mock`, `ROUTING_MODE=mock`, `AUTOMATION_ENABLED=false`로 백엔드를 격리합니다. 현재 기준선은 **223 passed, 0 failed**입니다(2026-12-22, `.venv/Scripts/python -m pytest -q`). 테스트는 28개 파일로 구성되며 `test_agent_core.py`·`test_platform_features.py`·`test_ops_hardening.py`·`test_chat_evidence.py`·`test_places.py`·`test_decision_model.py` 등에서 에이전트 코어·관측·운영 보완(로그 마스킹·회전, 침묵 결정 정리, 비동기 통화 전사, 알림 노이즈/판단 모델 필터, 채팅 근거/생각 저장, 네이버 지도 실제 장소 검증, OpenGateway Decisions 판단 모델 연동)을 검증합니다.

### 주요 환경 변수

`.env.example`을 복사해 사용합니다. `.env`는 `.gitignore`에 포함되어 있으므로 실제 API 키를 커밋하지 마세요. 키가 없거나 플레이스홀더 값이면 로컬 안전 폴백으로 동작합니다.

| 변수 | 기본값 | 설명 |
|---|---|---|
| `DEEPSEEK_API_KEY` / `OPEN_GATEWAY_API_KEY` | 없음 | LLM 키. OpenGateway 키가 있으면 우선 사용 |
| `DECISION_MODEL` | `sionic-ai/jev-omni` | OpenGateway `/v1/decisions` 판단 모델(한국어 강함·텍스트/이미지/영상, 확률/선택/점수 반환). `sionic-ai/decider-4b`는 최저가 텍스트 전용 대안 |
| `DECISION_API_KEY` / `DECISION_BASE_URL` | OpenGateway 키·`https://apis.opengateway.ai/v1` | 판단 모델 키·주소. OpenGateway 기반 `DEEPSEEK_API_KEY`가 있으면 재사용 |
| `DECISION_TIMEOUT_SECONDS` / `DECISION_FALLBACK_MODEL` | `4` / `openai/gpt-6-luna` | 판단 호출 타임아웃, 장애 시 폴백 판단 모델(다른 제공자) |
| `AGENT_MODE` | `auto` | `auto` \| `live` \| `mock` (`mock`이면 판단 모델도 비활성) |
| `ROUTING_MODE` | `auto` | `auto` \| `naver` \| `osrm` \| `mock` |
| `NCP_CLIENT_ID` / `NCP_CLIENT_SECRET` | 없음 | 네이버 지도·경로 사용 시 |
| `AUTOMATION_ENABLED` / `AUTOMATION_INTERVAL_SECONDS` | `true` / `15` | 24/7 이벤트 훅 데몬 |
| `EMBEDDED_DAEMON` / `AUTOMATION_LEASE_TTL_SECONDS` | `true` / `45` | API 프로세스 내장 데몬 여부(끄면 `python -m backend.worker` 별도 실행), DB 리더 리스 TTL |
| `HOOK_MAX_ATTEMPTS` / `HOOK_RETRY_BASE_SECONDS` | `3` / `15` | 훅 실패 시 지수 백오프 재시도 횟수·기본 지연 |
| `INTERVENTION_IGNORE_AFTER_HOURS` / `INTERVENTION_REJECT_COOLDOWN_HOURS` / `INTERVENTION_IGNORE_COOLDOWN_HOURS` | `12` / `1` / `12` | 무응답 제안 `IGNORED` 만료, 동일 제안 재제안 억제 쿨다운 |
| `EXTERNAL_SIGNALS_INTERVAL_MINUTES` | `30` | 날씨·교통 외부 신호 점검 스로틀(분) |
| `PUSH_WEBHOOK_URL` | 없음 | 푸시 토큰으로 알림을 전달할 HTTP 릴레이(예: FCM fan-out 서비스). 비우면 기존 폴링만 사용 |
| `DB_PATH` | `pulseroute.db` | 게스트/인증 기준 SQLite 경로 |
| `AUTH_REQUIRED` | `false` | `true`면 `/api/*` 인증 필수(공개 경로 제외). 아래 5장 참고 |
| `CORS_ORIGINS` | 빈 값 | 쉼표 구분 허용 origin. 빈 값은 교차 출처 차단, `*`는 자격 증명 없이 전체 허용 |
| `HOOK_SHARED_SECRET` | 빈 값 | 설정 시 `POST /api/hooks/trigger`가 `X-Hook-Secret` 헤더를 요구 |
| `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` | 없음 | Google 로그인(OAuth) 활성화 시 |
| `LANGSMITH_API_KEY` | 없음 | 있으면 `traces/*.json` 외 원격 추적 업로드 |

`auto_apply`(안전한 변경 자동 반영)는 환경 변수가 아니라 사용자별 자동화 설정이며 **기본값은 켜짐(true)**입니다. 다만 실제 자동 반영은 `backend/policy.py`가 허용한 안전 범주(TRAVEL 전용 변경, `time.event_ended` 완료 처리, `location.updated`/`time.departure_window`의 SOFT 일정 시작·종료·상태 변경, `time.adherence_check`의 SOFT 일정 시작·종료·상태 변경, `notification.received`의 신뢰도 0.9 이상 SOFT 새 약속 추가)로 제한되고, HARD 약속·장소·날짜 변경과 취소·삭제는 코드 불변식으로 항상 승인 대기로 남습니다. `time.event_ended`에서 현재 위치가 신선하고 약속 장소에서 멀면 임의 완료 처리하지 않고 `HOLD`로 참석 여부를 묻습니다.

---

## 3. API 요약

모든 상태 변경은 FastAPI(`backend/main.py`)에서 처리되며, 서버는 `GET /`로 `frontend/index.html`을 제공합니다. 인증이 켜진 경우 `Authorization: Bearer <token>`을 사용합니다(자세한 공개 경로는 5장).

| 영역 | Method | Path | 용도 |
|---|---|---|---|
| 상태/스트림 | `GET` | `/api/health` | 헬스 체크(인증 불필요) |
| | `GET` | `/api/state` | 현재 사용자 전체 상태 |
| | `GET` | `/api/events` | SSE로 일정·제안·승인·채팅 상태 즉시 동기화 |
| | `POST` | `/api/reset` | 시드 초기화(`empty: true`면 빈 상태) |
| 일정 | `POST` | `/api/schedule` | 일정 추가 (`title`, `date`, `start_time`, `end_time`, `location_name`, `flexibility`, 선택 `lat`/`lng`, `related_room`) |
| | `PATCH` / `DELETE` | `/api/schedule/{id}` | 일정 부분 수정 / 삭제 |
| | `POST` | `/api/schedule/{id}/toggle_complete` | 완료 상태 토글 |
| | `POST` | `/api/schedule/timebox` | 빈 시간에 SOFT 할 일 자동 배치 |
| | `POST` | `/api/schedule/recurring` | 주간 반복 일정 일괄 등록 |
| | `POST` | `/api/schedule/late-rescue` | 지각 위험 시 대중교통·택시 비교 및 양해 톡 |
| | `GET` | `/api/adherence` | 활성 비-TRAVEL 블록별 ETA 기반 준수 판정. 응답 `{ok, items, generated_at}`, 각 항목 `{block_id, title, status, phase, at_destination, location_fresh, distance_m, origin_label, destination, eta, eta_minutes, delay_minutes, minutes_until_start, plan, needs_action, can_auto_shift, will_miss, suggested_start, suggested_end, message}`. 인증 규칙은 `/api/state`와 동일 |
| 장소/경로 | `GET` | `/api/places?q=` | **네이버 지도 실제 장소 검색 전용**. NAVER API HUB 지역 검색(`/search/v1/local`)을 먼저 시도하고, 구독/권한이 없으면 NAVER Map 모바일 검색 결과로 폴백합니다. 실패·모의 모드에서는 빈 목록만 반환하며 로컬 가상 거점이나 OSM 결과는 노출하지 않습니다. 현재 위치/활성 캠퍼스 기준으로 같은 브랜드의 지역 지점을 우선 정렬합니다. 각 항목은 `{id, name, address, roadAddress, jibunAddress, category, lat, lng, source:"naver", naver_map_url}`입니다. |
| | `POST` | `/api/location` | Android GPS 좌표 저장 (`lat`, `lng`, `accuracy`, 선택 `label`). 위치 레코드에 지리적 라벨 앵커(`label_lat`, `label_lng`, `label_at`)를 함께 저장합니다. 명시적 비일반 클라이언트 라벨이 있으면 현재 좌표/시각으로 앵커를 잡고, 아니면 이전 비일반 라벨을 앵커 거리 < 150m·라벨 경과 < 600초일 때 재사용합니다(네이버 역지오코딩 생략). 첫 수신·앵커에서 ≥150m 이동·600초 경과·이전 라벨이 일반값이면 역지오코딩 후 앵커를 갱신하며, 앵커 필드가 없는 레거시 레코드는 이전 비일반 라벨에 한해 이전 좌표/`updated_at`으로 폴백합니다. `moved`는 첫 수신·앵커에서 ≥150m·해석 라벨 변경·명시 라벨 변경 시 true이며, 응답은 `{user_location, state, moved}`, `location.updated` 훅/디듀프/브로드캐스트는 유지됩니다. |
| | `GET` | `/api/route?origin=current` | 현재 위치 → 다음 약속 경로 |
| | `GET` | `/api/route/compare` | 대중교통·택시·도보 비교 |
| 알림/판단 | `POST` | `/api/notifications/ingest` | Android 알림 수집기 인입 → 판단 결과 반환 |
| | `POST` | `/api/decisions/{id}/approve` / `reject` / `undo` | 제안 승인·거절·되돌리기(자동 반영 포함) |
| | `GET` | `/api/scenarios`, `POST /api/scenarios/{id}/run` | 5개 고정 시나리오 재현 |
| | `GET` | `/api/traces/{decision_id}` | 판단 추적 JSON |
| 프로액티브 | `GET` | `/api/proactive/alerts?since=<ISO>&run_tick=1&limit=20` | 백그라운드 틱·훅 사이클을 실행하고 `since` 이후 대기/자동 반영 결정·브리핑·저녁 리뷰·대중교통 안내·출발 알림·프로필 질문을 통합 조회(`{ok, cursor, alerts, processed}`). 인증 규칙 적용(`AUTH_REQUIRED=false`면 공개) |
| 채팅 | `POST` | `/api/chat/stream` | Pi 채팅 SSE 스트림(도구 호출·일정 편집) |
| 프로필/기억 | `POST` | `/api/profile/select` | 개인화 프로필 선택 |
| | `GET` / `POST` | `/api/user/persona`, `/api/memories` | 페르소나·장기 기억 조회/저장 (`DELETE /api/memories/{id}`) |
| 채팅방 기억/RAG | `GET` / `PUT` | `/api/chat-rooms`, `/api/chat-rooms/detail?room_title=`, `/api/chat-rooms/search?room_title=&q=`, `/api/chat-rooms/relationship?room_title=` | 알림 수신 시 채팅방별 폴더(`chat_rooms/<폴더>/`)에 대화를 저장하고 관계 추정(가족·연인·친구·직장·학교·단체·서비스·미분류)과 BM25+한글 n-gram RAG 검색 결과를 반환. `PUT .../relationship`으로 관계·말투를 수동 지정하면 이후 메시지에도 유지 |
| 주변 인물 | `GET` / `POST` | `/api/people?refresh=`, `/api/people/resolve?q=&limit=`, `/api/people/refresh` | 채팅방 폴더·참여자·별칭·장기 기억을 하나로 합친 인물 그래프(`people/contacts.json`)와 퍼지 이름/호칭/관계어 해석(예: `인서`, `누나`, `인서누아`, `그 친구`)을 반환 |
| 인증 | `POST` | `/api/auth/register`, `/api/auth/login`, `/api/auth/google` | 가입·로그인·Google ID 토큰 로그인 |
| | `GET` | `/api/auth/me`, `/api/auth/config`, `/api/auth/google/start`, `/api/auth/google/callback` | 세션 확인·Google OAuth 시작/콜백 |
| | `POST` | `/api/auth/logout` | 세션 삭제 |
| | `PATCH` | `/api/settings` | 사용자 설정(이동수단 등) |
| 플러그인 | `GET` | `/api/plugins`, `POST /api/plugins/toggle` | 카탈로그 상태·설치/제거 |
| | `POST` | `/api/plugins/campus/sync`, `/api/plugins/campus/screenshot` | 캠퍼스 시간표 연동 |
| | `POST` | `/api/plugins/toss/analyze`, `GET /api/plugins/toss/settlement` | 토스 알림 분석·정산 |
| | `GET` | `/api/plugins/weather`, `/api/plugins/parcel/list`, `POST /api/plugins/parcel/add` | 날씨·택배 |
| | `POST` | `/api/plugins/gcal/sync`, `/api/plugins/notion/sync` | Google 캘린더·Notion 동기화 |
| 통화/음성 | `POST` | `/api/plugins/call/upload` | 통화 녹음 업로드·전사/요약(실험실) |
| | `GET` / `POST` | `/api/voice/profile`, `/api/voice/enroll` | 본인 음성 등록 |
| 화면/파일 | `GET` / `POST` | `/api/context/screen` | 화면/클립보드 인식 컨텍스트 |
| | `GET` | `/api/files/search` | 저장 파일 검색 |
| | `POST` | `/api/web/summarize` | 공유 링크 요약 |
| 화면 제어 | `GET` / `POST` | `/api/phone/agent/health`, `/api/phone/agent/step` | 화면 비서 상태·스텝(실험실, 단계 수 제한 없음) |
| | `WS` | `/ws/phone/agent` | Android 화면 제어 세션 |
| 휴대폰 사용 | `POST` / `GET` | `/api/phone/use/tasks`, `/api/phone/use/tasks/pending`, `/api/phone/use/tasks/{id}/start`, `/api/phone/use/tasks/{id}/result`, `/api/phone/use/result` | 다른 기능·훅·플러그인이 공유하는 휴대폰 작업 큐와 결과 분석(채팅 후속 답변) |
| 자동화/훅 | `GET` / `PATCH` | `/api/automation` | 24시간 훅 설정·상태(`enabled`, `auto_apply` 기본 true, 정책 허용 범주만 자동 반영) |
| | `POST` | `/api/automation/tick` | 현재 사용자 훅 이벤트 즉시 1회 처리 |
| | `GET` | `/api/hooks` | 훅 이벤트 처리 이력 |
| | `POST` | `/api/hooks/trigger` | 외부 이벤트 주입 (`event_type`, `payload`, `sync`; `HOOK_SHARED_SECRET` 시 `X-Hook-Secret`) |
| | `POST` | `/api/background/tick` | 알림 처리·출발 알림·아침 브리핑·저녁 리뷰·대중교통 안내·프로필 질문 백그라운드 틱 |
| | (내부 훅) | `time.adherence_check` | 출발 전후 체크포인트(pre30 10–30분 전, pre10 0–10분 전, start 0–10분 후, late10 10–30분 후; 일정·시작시각·체크포인트별 디듀프)에서 준수 점검·SOFT 지각 조정·HARD 지연 경고 |
| | (내부 훅) | `time.event_ended` | 일정 종료 후 참석 확인. 도착·위치 미상·스테일이면 자동 완료, 신선한 위치가 멀면 `HOLD` 확인 질문 |
| 공유 | `POST` | `/api/share/create` | 빈 시간 공유 링크 생성 |
| | `GET` | `/share/{token}` | 공개 빈 시간표 페이지(토큰별 사용자 컨텍스트) |
| | `POST` | `/api/share/{token}/propose` | 친구가 선택한 시간으로 약속 제안 |
| 로그 | `POST` / `GET` | `/api/app-logs` | Android 앱 로그 수집/조회 |

---

## 4. 5개 핵심 시나리오 & 개인화 분기 재현 표

`data/scenarios.json`의 고정 시드와 `data/initial_schedule.json`의 2026-12-14 시간표를 기준으로 합니다.

| # | 시나리오 | 대표 알림 | 기대 decision | 시스템 동작 |
|---|---|---|---|---|
| `01` | 장소 변경 + 동선 재계산 | 민수: "7시 저녁 약속 천안역 말고 신부동 터미널 앞 식당으로 바꿀 수 있어?" | `ACTION_PROPOSED` | 대중교통 기준 약 +20분 지연을 계산하고, 21:00 운동을 보호하는 재배치안과 답장 초안을 제안합니다. |
| `02` | 단톡방 빈말 · 남들 약속 무시 | 지훈: "언제 밥 한번 먹자 ㅋㅋ 영수야 너 내일 6시에 강남에서 보기로 했지?" | `SILENT` | 사용자와 무관한 대화로 판단해 개입하지 않고 기록만 남깁니다. |
| `03` | 중복 확인 알림 무시 | 민수: "오늘 7시에 천안역 저녁 약속 잊지 않았지?" | `NO_CHANGE` | 이미 시간표에 반영된 약속이므로 일정 변경 없이 처리합니다. |
| `04` | 정보 부족 보류 | 수진: "내일 저녁에 시간 돼? 잠깐 보자" | `HOLD` | 시간·장소가 불명확하므로 일정을 바꾸지 않고 확인 질문 초안만 만듭니다. |
| `05` | 거절 이력 반영 & 프로필 B 전환 | 1차 제안 거절: "운동은 9시 고정으로 가고 싶고, 7시 정시에 맞추고 싶어" → 재확인 알림 | `REJECTED` → `ACTION_PROPOSED` | 거절 사유를 기록하고 프로필 B(택시 허용·버퍼 5분)로 재계산해 19:00 정시 도착 분기를 제안합니다. |

### Decision 유형

| Decision | 의미 |
|---|---|
| `ACTION_PROPOSED` | 일정 패치·경로 정보·답장 초안을 만들고 사용자 승인을 기다립니다. |
| `SILENT` | 사용자에게 노출하지 않고 추적만 남깁니다. |
| `NO_CHANGE` | 알림은 유효하지만 시간표 변경이 필요 없습니다. |
| `HOLD` | 정보가 부족해 변경을 보류하고 확인 질문 초안을 만듭니다. |

`REJECTED`는 decision 유형이 아니라 승인 상태입니다. 거절 사유는 `action_history`에 저장되고, 이후 프로필 전환과 재계산에 사용됩니다.

### 개인화 프로필

| 프로필 | 이름 | 이동 수단 | 버퍼 | 운동 보호 |
|---|---|---|---|---|
| `profile_a` | A. 대중교통 · 여유형 | `TRANSIT` | 20분 | 사용 |
| `profile_b` | B. 택시 허용 · 시간 엄수 | `TAXI_ALLOWED` | 5분 | 사용 안 함 |

시나리오 `05`는 프로필 A의 제안을 거절한 뒤 프로필 B로 전환했을 때 19:00 정시 도착이 가능해지는 분기를 검증합니다.

---

## 5. 아키텍처 · 도구 · 데이터 · 인증

```mermaid
flowchart LR
    K[KakaoTalk · Messages] --> S[Android NotificationListenerService]
    S -->|POST /api/notifications/ingest| API[FastAPI backend]
    API --> AG[Deep Agents<br/>LangChain + LangGraph]

    subgraph TOOLS[에이전트 도구 24개]
        direction LR
        T1[조회 도구<br/>schedule · profile · history · location]
        T2[결정론 도구<br/>route · reschedule · propose]
        T3[부가 도구<br/>memory · timebox · plugins · files · calls]
    end

    AG --> T1
    AG --> T2
    AG --> T3

    T2 --> RT[routing.py<br/>결정론적 경로 계산]
    T2 --> SC[scheduler.py<br/>결정론적 재배치]
    T2 --> DC{Decision}
    DC -->|ACTION_PROPOSED| UI[승인 카드<br/>Human-in-the-Loop]
    DC -->|SILENT · NO_CHANGE · HOLD| LOG[기록 · 초안만]
    DC -->|auto_apply=true + 안전 범주| POL[policy.py<br/>evaluate_auto_apply]
    POL -->|AUTO_APPLIED · 되돌리기| HIST[action_history · traces]
    API --> PRO[GET /api/proactive/alerts<br/>Android 60초 폴링]
```

### 에이전트 코어 구조 (`backend/agent_core/`)

- `events.py`: 모든 입력을 `AgentEvent`(트리거 계열: `notification` · `location` · `time` · `schedule` · `user` · `external`)로 정규화합니다.
- `triggers.py`: 시간 트리거(출발 임박·준수 체크포인트·종료 확인·하루 시작·2시간 리뷰)를 감지해 `hook_events`에 중복 제거 키로 적재합니다. 감지(`collect_time_triggers`)와 적재(`evaluate_time_hooks`)가 분리됩니다.
- `conditions.py`: 이벤트를 처리할 맥락이 있는지 클레임 시점에 1회 평가합니다(4시간 내 일정이 없는 위치 업데이트 등은 `SKIPPED`).
- `pipeline.py`: 트리거 수집 → 조건 → 에이전트 판단 → `policy.py` 안전 관문 → 자동 반영/승인 대기/채팅 전달을 하나의 훅 사이클로 실행합니다.
- `intervention.py`: 거절·무시 피드백을 기억합니다. 12시간 무응답 제안은 `IGNORED`로 만료되고, 같은 패치 지문(전후 diff 해시)의 재제안은 쿨다운 동안 `SILENT`로 억제됩니다.
- `llm_runner.py`: 알림/훅 레인의 라이브 Deep Agents 호출(타임아웃·JSON 파싱·도구 호출 추적)을 공용화합니다.
- `backend/agent/decision_model.py` + `backend/agent/judgments.py`: OpenGateway Decisions API 클라이언트와 도메인 판단 질문(알림 인텐트·노이즈, 채팅 새 약속 의도, 시간대 AM/PM 힌트, 훅 행동·위험, 자동 반영 안전성, 종료 일정 참석 여부, 대화방 관계·개입 수준)을 정의합니다. `jev-omni`는 문장을 생성하지 않고 `noul`(예 확률)·`choice`(최대 확률 선택)·`score`(순서형 기대값)만 반환하며, 각 호출자는 명시적 임계값으로 분기합니다. 타임아웃·오류 시 `None`을 반환해 기존 결정론 규칙으로 폴백하고, 호출 통계는 `/api/state`·`/api/diagnostics`에 노출됩니다.
- `runtime.py` + `backend/worker.py`: `python -m backend.worker`로 API와 분리 실행할 수 있으며, SQLite 리더 리스로 내장 데몬과 워커가 동시에 떠도 한 프로세스만 사이클을 실행합니다.
- `hooks_store.py`: `hook_events`에 `attempts`·`next_attempt_at`·`lease_owner`를 두고, 실패한 훅은 지수 백오프로 재시도(기본 3회)한 뒤 `FAILED` 처리합니다.

### 에이전트 팩 · 관측 · 확장 API

최근 리팩터로 추가된 플랫폼 기능은 `backend/routers/`의 모듈형 라우터로 노출됩니다.

| 영역 | 엔드포인트 | 설명 |
|---|---|---|
| 관측 | `GET /api/metrics` | 제안 승인율, 개입 억제 수, 자동 반영 되돌리기율, 훅 상태·재시도·지연 p95, 미확인 알림 집계 |
| 에이전트 팩 | `GET /api/agent-packs`, `PATCH /api/agent-packs/{id}`, `POST /api/agent-packs/{id}/dispatch` | 선언형 팩 매니페스트(`schedule-core`, `expense-split`, `weather-watch`, `transit-watch`, `team-coordination`), 활성/비활성, 이벤트 디스패치. 새 팩은 `backend/agent_core/packs.py:register_pack()`으로 등록 |
| 에이전트 알림 | `GET /api/agent-alerts`, `POST /api/agent-alerts/{id}/ack` | 팩/외부 신호가 만든 프로액티브 알림 저장소(`agent_alerts`). `/api/proactive/alerts` 응답에도 합쳐짐 |
| 캘린더(.ics) | `POST /api/calendar/import`, `GET /api/calendar/export.ics` | UID 기반 upsert/삭제, 접힌 줄·UTC·종일·DURATION 파싱, RFC 5545 내보내기. `/api/plugins/gcal/sync`도 동일 엔진 사용 |
| 외부 신호 | `POST /api/signals/refresh`, `GET /api/signals/status` | 위치 기반 날씨(Open-Meteo)와 이동 시간 악화를 감지해 `external.weather.alert`/`external.transit.alert` 훅을 생성. 백그라운드 틱에서 스로틀 실행 |
| 푸시 | `POST/DELETE /api/push/register`, `DELETE /api/push/register/{id}`, `GET /api/push/status`, `POST /api/push/test` | 사용자별 기기 토큰 등록과 선택적 HTTP 릴레이. 상태 응답은 마스킹 토큰과 해시 `id`를 반환해 다른 기기 토큰도 해제 가능. 알림 생성 시 자동 전송(릴레이 미설정 시 조용히 폴링 유지) |
| 팀 협업 | `GET/POST /api/teams`, `POST /api/teams/join`, `GET /api/teams/{id}`, `POST /api/teams/{id}/leave`, `GET /api/teams/{id}/availability`, `POST /api/teams/{id}/propose`, `POST /api/teams/{id}/proposals/{pid}/confirm` | 초대 코드 기반 팀, 제목을 노출하지 않는 공통 빈 시간 계산, 충돌 검사 후 확정 시 멤버별 시간표에 일정 기록. 팀 API는 로그인 사용자만 사용 |

### 에이전트 도구

`backend/agent/tools.py`의 `ALL_TOOLS`는 24개 도구로 구성됩니다. 알림 판단(`NOTIFICATION_TOOLS`)과 훅 판단(`HOOK_TOOLS`)은 지연 시간을 줄이기 위해 더 작은 도구 집합만 사용합니다.

| 그룹 | 도구 | 역할 |
|---|---|---|
| 조회 | `get_current_schedule`, `get_user_profile`, `get_conversation_history`, `search_room_memory`, `resolve_person`, `get_action_history`, `get_user_location` | 일정·프로필·방 폴더 RAG·주변 인물 해석·승인 이력·현재 위치 조회 |
| 결정론 | `search_naver_places`, `calculate_naver_route`, `simulate_reschedule`, `propose_schedule_patch`, `add_schedule_with_route` | 네이버 실제 장소 검색, 경로 계산, 충돌 검사·diff, 승인 대기 제안 생성, 이동 블록 포함 일정 추가 |
| 기억/일정 | `save_user_memory`, `remember_fact`, `recall_memories`, `auto_timebox_task`, `create_recurring_schedule`, `evaluate_weekly_routines` | 페르소나·장기 기억, 빈 시간 배치, 반복 일정, 루틴 평가 |
| 플러그인/기기 | `get_plugin_context`, `suggest_plugin_install`, `get_screen_context`, `request_phone_use`, `get_call_transcripts`, `search_saved_files` | 설치 플러그인·토스 기록, 화면 컨텍스트, 휴대폰 작업 요청, 통화 전사, 저장 파일 검색 |

`NOTIFICATION_TOOLS`는 `get_current_schedule`, `get_user_profile`, `get_conversation_history`, `search_room_memory`, `resolve_person`, `get_action_history`, `search_naver_places`, `calculate_naver_route`, `simulate_reschedule` 9개이고, `HOOK_TOOLS`는 `get_current_schedule`, `get_user_profile`, `get_action_history`, `get_user_location`, `calculate_naver_route`, `simulate_reschedule` 6개입니다.

### 결정론적 연산, 약속 추출과 자동 반영 가드

- `backend/routing.py`: 출발·도착 좌표와 이동 수단으로 이동 시간을 계산합니다. 동일 입력은 항상 동일 출력을 냅니다.
- 장소 검증(`ROUTING_MODE != mock`): 일정 추가/수정(`/api/schedule`, `/api/schedule/recurring`), 채팅·알림 기반 새 약속/장소 변경, `add_schedule_with_route`·`create_recurring_schedule` 도구가 장소를 네이버 지도에서 확인합니다. 확인되면 네이버 지도의 정식 장소명과 좌표로 정규화하고, 확인되지 않으면 API는 400, 에이전트는 `HOLD`로 실제 장소를 다시 묻습니다. 장소 추천은 `search_naver_places` 도구 결과만 사용합니다. 일정 편집 UI도 네이버 지도 검색 결과를 선택해야 저장됩니다.
- `backend/scheduler.py`: 기존 블록, 이동 시간, 프로필 버퍼를 받아 재배치 후보와 전후 diff를 계산합니다.
- `backend/agent/appointment_nlu.py`: LLM 없이 한국어 약속을 추출하는 결정론 NLU. 상대 날짜(오늘/내일/모레/이번 주·다음 주+요일, `M월 D일`, `M/D`, `YYYY-MM-DD`), 시간(오전/오후/저녁/밤/새벽/아침 + `N시`/`N시 반`/`N:MM`, 범위, 기본 60/90분), 장소(라우팅·알려진 장소)를 파싱합니다. 맥락으로 해소되지 않는 모호한 시각·장소/시간 누락은 `HOLD` 질문으로 남기고, 새 약속은 SOFT 블록(1:1 0.92, 단톡 0.8)으로 생성하며 당일 이동 블록을 자동 계획합니다. HARD 충돌은 `HOLD`, SOFT 겹침은 메모가 붙은 `ACTION_PROPOSED`가 됩니다.
- `backend/adherence.py`: 결정론적 일정 준수 엔진. 활성 비-TRAVEL 블록을 현재 위치·시각·프로필과 비교해 `ON_TRACK`, `ARRIVED`, `ATTENDED`, `AT_RISK`(시작 전, ETA 지연), `LATE`(진행 중, 목적지 미도착), `MISSED`(종료 후, 신선한 위치인데 목적지 밖), `STALE_LOCATION`(기기 위치 30분 경과), `UNKNOWN`, `SKIPPED`를 판정합니다. 도착 반경 250m(좌표 haversine, 라벨 폴백), 위치 신선도 30분, 전망 4시간, 종료 후 조회 60분. 기존 scheduler 경로 계획으로 현재 위치 기준 ETA·지연 분·5분 올림 제안 시작(기존 소요 시간 유지)을 계산합니다(Naver live, mock/오프라인은 결정론 폴백).
- `backend/automation.py`: `time.adherence_check` 훅을 체크포인트별로 생성하고, `location.updated`/`time.departure_window`도 준수 엔진을 사용해 진행 중 일정까지 고려합니다(조치가 필요한 가장 이른 일정 우선, 없으면 가장 이른 예정 일정). `AT_RISK`/`LATE`에서 SOFT 블록은 도달 가능한 ETA로 시작/종료 시각을 자동 조정하고 상태를 `DELAYED`로 바꾸며 현재 위치에서 이동 블록을 재구성합니다. HARD 블록은 시각을 유지하고 가장 빠른 이동 블록으로 재구성하며 ETA·지연·경로(필요 시 택시) 요약 경고를 냅니다. 변경이 없으면 `NO_CHANGE`를 반환해 중복 알림을 막습니다. `time.adherence_check` 승인 시 기존 현재-origin 이동 계획을 보존합니다.
- `backend/policy.py`: `evaluate_auto_apply()`가 자동 반영 가능 여부를 판정합니다. 허용 범주는 ▲ TRAVEL 전용 변경 ▲ `time.event_ended`의 상태만 `COMPLETED` 변경 ▲ `location.updated`/`time.departure_window`/`time.adherence_check`에서 변경된 비-TRAVEL 블록이 모두 SOFT이고 `start_time`/`end_time`/`status`만 바뀐 경우 ▲ `notification.received`에서 신뢰도 0.9 이상 SOFT 새 약속 추가(기존 비-TRAVEL 변경 없음·비-TRAVEL 삭제 없음)입니다. HARD 약속 시각 변경, 장소·제목·날짜 변경, 취소는 승인 대기(PENDING)로 남습니다.
- **판단 모델의 적용 범위**: 알림 프리체크는 명백한 노이즈/서비스/잡담을 키워드 대신 `jev-omni`의 인텐트·`directed_to_user`·`has_concrete_plan` 확률로 조용히 넘기고, 약속 의도가 있으면 Deep Agent가 놓친 경우에도 결정론 추출로 이어 `HOLD` 질문 또는 새 약속 등록까지 진행합니다. 채팅 새 약속 전처리도 모델 인텐트로 게이트합니다. 일정 종료 훅은 모델의 미참석 확률이 높으면 자동 완료 대신 확인 질문으로 전환합니다. 자동 반영 정책은 HARD 변경·장소 변경·날짜 변경·삭제·취소·필수값 누락을 코드 불변식으로 막은 뒤, 허용 목록 밖의 SOFT/이동 변경에 한해 모델의 `safe_to_apply`·`reversible` 확률이 임계값 이상이고 `DANGEROUS`가 아니면 자동 반영합니다.
- 자동 반영된 결정은 `action_history`에 `APPROVED`로 기록되고 `AUTO_APPLIED` 알림으로 전달되어 Android에서 `되돌리기`(`POST /api/decisions/{id}/undo`)가 가능합니다.
- 프로액티브 알림: `GET /api/proactive/alerts`가 백그라운드 틱과 훅 사이클을 실행해 `ACTION_PROPOSED`, `HOLD`, `AUTO_APPLIED`, `BRIEFING`, `EVENING_REVIEW`(KST 20:00~23:30 1일 1회), `TRANSIT_GUIDANCE`, `DEPARTURE_NUDGE`, `PERSONA_ASK`를 `since` 이후분으로 중복 제거해 반환합니다(`since` 포함, `limit` 상한). 응답은 `{ok, cursor, alerts, processed}`, 각 알림은 `{id, kind, decision_id, decision_type, title, body, reply_draft, created_at}`입니다.
- 에이전트는 위 계산을 직접 수행하지 않고 도구 결과를 인용합니다. LLM이 만든 숫자는 일정 확정에 사용되지 않습니다.

### 저장소와 추적

- SQLite 스키마(`SCHEMA_VERSION=4`): 기존 13개 테이블에 `agent_alerts`, `push_tokens`, `teams`, `team_members`, `team_proposals`가 추가되었습니다. `hook_events`는 `attempts`·`next_attempt_at`·`lease_owner` 컬럼으로 재시도와 리스를 추적하고, `chat_messages.thought`에 답변 아래 표시할 생각을 저장합니다.
- `backend/calendar_sync.py`: `.ics` 파서/임포터/익스포터. `device_state`의 `ics_sync_map`으로 UID↔블록 매핑을 유지해 중복 없이 갱신·삭제합니다.
- `backend/external_signals.py`: 날씨(Open-Meteo, `ROUTING_MODE=mock`에서는 네트워크 생략)와 교통 지연 감지. 결과는 `hook_events`를 거쳐 에이전트 팩이 알림으로 승격합니다.
- `backend/teams.py`: 공유 DB의 팀/멤버/제안과 멤버별 사용자 DB 시간표 쓰기를 담당합니다. 가용성 응답에는 비공개 일정 제목이 포함되지 않습니다.
- `backend/db.py`: 스키마 버전(`SCHEMA_VERSION` + `PRAGMA user_version`) 기반 마이그레이션, SQLite WAL 모드, `busy_timeout=5000`, `schedule_blocks.travel_plan_json` 추가 마이그레이션
- `backend/room_memory.py`: 수신 알림을 `<user_data_dir>/chat_rooms/<안전한 방 폴더>/`의 `messages.jsonl`·`meta.json`·`relationship.json`에 미러링합니다. 방 폴더는 제목 slug+해시이며 경로 이탈을 막고, 게스트는 루트·로그인 사용자는 `users/<uid>/chat_rooms/`에 격리됩니다. 관계는 방 이름·호칭·참여자 수·장기 기억에서 결정론적으로 추정하고(`family`·`partner`·`friend`·`coworker`·`school`·`group`·`service`·`unknown`) 말투/개입 지침(`assistance`)을 생성합니다. RAG는 폴더의 메시지를 BM25+한국어 글자 n-gram으로 검색하며, `get_conversation_history`·`search_room_memory`와 알림 에이전트 프롬프트·채팅 컨텍스트에 관계·관련 대화를 주입합니다. 수동 재정의(`PUT /api/chat-rooms/relationship`)는 이후 메시지 수신에도 유지됩니다.
- `backend/people_graph.py`: 방 폴더의 1:1 제목·참여자·호칭과 장기 기억을 합쳐 `<user_data_dir>/people/contacts.json` 인물 그래프를 만듭니다. `인서누나`·`인서`·단체방 발신자 `인서`처럼 다른 방에 흩어진 별칭을 호칭 제거 stem으로 병합하고, 방 폴더/관계 파일 또는 기억이 바뀌면 자동 재빌드합니다. `resolve_person`은 정확 일치·별칭 stem·부분 문자열·한국어 글자 bigram 유사도·관계어(`그 친구`) 순으로 후보를 점수화하며, 후보가 여럿이면 `ambiguous`로 표시합니다. 이 결과는 `resolve_person` 도구, `GET /api/people*`, 채팅 컨텍스트의 `주변 인물` 줄에 반영됩니다.
- 실행 추적: 매 판단의 도구 호출·근거·전후 시간표가 `traces/*.json`에 저장됩니다.
- LangSmith: 유효한 `LANGSMITH_API_KEY`가 있을 때 `LANGSMITH_PROJECT`(기본 `pulseroute-hackathon-2026`)로 업로드됩니다. 키가 없으면 원격 업로드만 비활성화되고 로컬 JSON 추적은 유지됩니다.

### 인증 · 멀티유저 · 게스트 모드

- `AUTH_REQUIRED=false`(기본): 로그인 없이 게스트 모드로 동작합니다. 게스트 데이터는 `DB_PATH`의 SQLite 파일을 사용합니다.
- `AUTH_REQUIRED=true`: `/api/*` 요청에 유효한 세션이 필요합니다. 예외는 `GET /api/health`, `/api/auth/*`, `/api/share/*`, `OPTIONS` 프리플라이트, 그리고 `HOOK_SHARED_SECRET`이 설정된 경우 `X-Hook-Secret` 헤더가 일치하는 `POST /api/hooks/trigger`입니다. `/`와 `/share/{token}` 페이지는 공개입니다.
- 로그인 사용자: 인증 테이블(`users`, `user_sessions`)은 기준 DB에 저장되고, 사용자별 일정·판단·기억 등은 `users/<uid>/pulseroute.db`에 분리 저장됩니다. 요청마다 인증 컨텍스트가 해당 DB를 선택합니다.
- 토큰 전달: `POST /api/auth/register|login|google`은 Bearer 토큰을 반환합니다. 미들웨어는 `Authorization: Bearer`, `pulseroute_token` 쿠키, SSE(`/api/events`)의 `token` 쿼리를 허용합니다.
- 웹 UI: 토큰을 `localStorage`의 `haru_auth_token`에 저장하고 API 요청에 Bearer 헤더로 첨부합니다. 부팅 시 `/api/state`가 401이면 사용자/로그인 탭으로 이동하며, 로그인 성공 후 상태를 다시 로드합니다. SSE 연결도 토큰과 함께 재연결합니다.
- 24/7 자동화 데몬은 게스트 DB와 등록된 모든 사용자 DB를 순회합니다.

---

## 6. 플러그인 카탈로그

웹 UI(`frontend/app.js`의 `HARU_PLUGINS`)에는 실제로 구현된 **12개 핵심 플러그인**만 노출합니다. 과거의 미구현 목록 항목은 카탈로그에서 제거되었습니다.

| ID | 이름 | 비고 |
|---|---|---|
| `campus-timetable` | 캠퍼스 | 강의실·수업 종료 시각을 동선에 반영 |
| `bus-eta` | 시내버스 실시간 배차 | 천안 시내버스 배차를 출발 알림·경로에 반영 |
| `toss-notif` | 토스 알림 분석 | 결제·송금·정산 알림 분석 |
| `parcel-tracker` | 택배 · 배달 도착 추적 | 운송장 등록·상태 |
| `weather-outfit` | 실시간 날씨 · 우산 알림 | 현재 위치 날씨 |
| `morning-briefing` | 아침 8시 모닝 브리핑 | 첫 일정·출발 시각·지출 요약 |
| `late-shield` | 지각 방어 · 택시 전환 | 대중교통 vs 택시 비교·양해 톡 |
| `meeting-links` | 줌 · 공지 링크 요약 | URL 제목·본문 요약 |
| `google-calendar` | Google 캘린더 | `.ics` 일정 동기화 |
| `notion-sync` | Notion 데이터베이스 | 할 일·회의록 DB 조회 |
| `call-recorder` | 통화 녹음 · 필사 | **실험실**. 설치 전 동의·법적 책임 경고 확인 |
| `phone-agent` | 화면 자동 제어 · HUD | **실험실**. 접근성·오버레이·마이크 권한 경고 후 활성화 |

실험실 플러그인은 일반 플러그인과 분리 표시되며, 설치 시 확인 경고를 거쳐야 합니다. `phone-agent`는 사용자가 직접 켜는 동안만 동작하고, `call-recorder`는 통화 녹음 동의·법적 책임 안내를 포함합니다.

설정의 자동 반영 토글은 **기본 체크** 상태이며 문구는 **"안전한 변경 자동 반영"**(이동 블록·유연 일정·새 약속은 바로 반영하고 되돌릴 수 있으며, 중요 일정 변경·취소는 승인 후 반영)입니다. 끄면 모든 변경이 승인 대기로 전환됩니다.

웹 UI는 부팅·폴링·상태 변경·SSE·틱 후 `/api/adherence`를 병렬로 조회합니다(404·401·네트워크 오류는 조용히 무시). 플래너 카드에는 `AT_RISK`("지각 위험 · N분"), `LATE`("지각 중 · N분"), `MISSED`("미참석 확인 필요") 컴팩트 배지가 hover 메시지와 함께 표시됩니다. 섹션 헤더 아래에는 가장 급한 항목(우선순위 `MISSED` > `LATE` > `AT_RISK`)을 띄우는 닫기 가능한 준수 배너가 있으며, 항목이 없으면 숨고 메시지/상태가 바뀌면 다시 표시됩니다.

---

## 7. Android 수집기 구성

`android-app/`(패키지 `com.pulseroute.app`, minSdk 26 / targetSdk 35)은 다음을 수행합니다.

- **알림 수집 화이트리스트**: KakaoTalk·삼성/구글 문자와 주요 DM 앱(Instagram·Threads·Messenger·Telegram·WhatsApp·Discord·LINE·BAND·X·Google Chat·Teams·Slack)만 수집해 JSON으로 `POST /api/notifications/ingest` 전송(중복 억제 포함, `MessagingStyle`의 `EXTRA_MESSAGES` 본문도 추출)
- **백그라운드 제안 알림**: `ACTION_PROPOSED`·`HOLD` 응답 시 잠금화면/상단 알림에 `[반영]`·`[유지]`·`[답장]` 액션 표시
- **자동 반영 알림·되돌리기**: `AUTO_APPLIED` 응답/알림은 전용 프로액티브 채널로 "자동 반영됨 · 되돌리기 가능" 알림을 띄우고 `되돌리기` 액션이 `NotificationActionReceiver`에서 `POST /api/decisions/{id}/undo`를 호출합니다. 알림 인입 응답이 자동 반영을 포함하는 경우에도 같은 되돌리기 알림을 게시합니다.
- **백그라운드 승인/거절**: 앱 UI가 꺼져 있어도 `NotificationActionReceiver`가 `POST /api/decisions/{id}/approve|reject` 호출
- **프로액티브 폴링**: `NotificationForwarderService`가 알림 리스너 서비스가 살아 있는 동안 `ScheduledExecutorService`로 `GET /api/proactive/alerts?run_tick=1&limit=20&since=<cursor>`를 폴링합니다(시작 후 약 5초, 이후 60초 간격, 중복 실행 가드, 커서와 최대 100개 seen-id 영속, `Authorization: Bearer` 첨부, 연결·읽기 8초 타임아웃, 비-2xx·네트워크 오류는 조용히 처리). 60초 주기 폴링이며 FCM 푸시는 아직 없습니다.
- **인라인 답장**: `RemoteInput`으로 받은 답장을 `ReplyShareActivity`를 통해 카카오톡·문자 공유 시트로 전달
- **백그라운드 실시간 위치**: `LocationTrackerService`(포그라운드 서비스, `foregroundServiceType="location"`, 채널 `pulseroute_location`, 상시 알림 "하루가 위치를 확인하고 있어요")가 앱 UI가 닫혀 있어도 동작합니다. 플랫폼 `LocationManager`(API 31+ `FUSED`, `NETWORK`, `GPS`)로 15초/10m 간격 업데이트를 받고 `START_STICKY`로 복구되며, 시작 시 마지막 알려진 위치를 즉시 전송합니다. 업로드는 첫 수신·25m 이상 이동·30초 이상 경과 시로 스로틀링하고, 토큰이 있으면 `Authorization: Bearer`로 `POST /api/location`에 `{lat, lng, accuracy}`만 전송한 뒤 HTTP 상태만 확인합니다(클라이언트 라벨 캐시·응답 라벨 파싱 없음; 라벨 재사용/갱신은 서버 앵커 로직이 담당, 오류는 조용히 무시).
- **부팅 후 위치 추적 복구**: `LocationBootReceiver`가 `BOOT_COMPLETED`를 받으면 `bg_location_enabled` 설정(기본 true)과 위치 권한이 허용된 경우 추적을 다시 시작합니다.
- **위치 설정/권한 UX**: `MainActivity`는 resume 시 백그라운드 추적을 시작하고, Android 10+에서 백그라운드 위치 권한이 없으면 프로세스당 1회 요청합니다(Android 11+는 설정 화면으로 유도). 포그라운드 60초 `locationTick`은 서비스가 실행 중이 아닐 때만 폴백으로 동작합니다. `PulseNative` 브리지의 `isBackgroundLocationEnabled()` / `setBackgroundLocationEnabled(enabled)`는 `SharedPreferences("pulseroute_collector")`의 `bg_location_enabled`(기본 true)로 저장되며, 켤 때 위치 권한(없으면 fine/coarse, Android 13+ `POST_NOTIFICATIONS`)을 요청하고 서비스를 시작하며, 끄면 서비스를 중지하고 알림을 취소합니다. 웹 설정의 "백그라운드 실시간 위치" 토글은 네이티브 브리지가 있을 때만 표시되고 네이티브 값과 동기화됩니다(오류 시 토스트 후 되돌림).
- **WebView 보안**: WebView는 `base_url`과 같은 scheme·host·port의 origin만 내부 로드로 허용하고, 다른 http/https URL은 외부 브라우저로 엽니다(`isTrustedOrigin`, `shouldOverrideUrlLoading`). 따라서 `PulseNative` 브리지도 신뢰한 origin에서만 노출됩니다. `mixedContentMode`는 릴리스에서 `MIXED_CONTENT_NEVER_ALLOW`, `ApplicationInfo.FLAG_DEBUGGABLE`이 설정된 디버그 빌드에서만 허용됩니다.
- **인증 토큰 동기화**: 페이지 로드 완료 및 앱 복귀(`onPageFinished`·`onResume`) 시 신뢰한 origin의 WebView `localStorage['haru_auth_token']`을 `SharedPreferences("pulseroute_collector")`의 `auth_token`으로 동기화합니다. 알림 인입·승인/거절·위치·앱 로그·통화 업로드·헬스/상태·화면 제어 등 모든 네이티브 HTTP/WS 호출 지점이 토큰이 있으면 `Authorization: Bearer <token>` 헤더를 첨부하고, 토큰이 없으면 기존과 동일하게 게스트 호출로 동작합니다.
- **네트워크 정책**: 매니페스트에 `android:usesCleartextTraffic="false"`와 `android:networkSecurityConfig="@xml/network_security_config"`를 선언하고, 메인 `res/xml/network_security_config.xml`은 평문 HTTP를 차단합니다. 디버그 빌드의 `src/debug/res/xml/network_security_config.xml`만 로컬 개발용 평문 HTTP(에뮬레이터·LAN)를 허용합니다.
- **권한 범위**: 매니페스트는 `INTERNET`, `POST_NOTIFICATIONS`, `ACCESS_FINE_LOCATION`/`ACCESS_COARSE_LOCATION`/`ACCESS_BACKGROUND_LOCATION`, `READ_PHONE_STATE`, `RECORD_AUDIO`, 포그라운드 서비스(`FOREGROUND_SERVICE`, `FOREGROUND_SERVICE_MICROPHONE`, `FOREGROUND_SERVICE_SPECIAL_USE`, `FOREGROUND_SERVICE_LOCATION`), `RECEIVE_BOOT_COMPLETED`, `SYSTEM_ALERT_WINDOW`, `READ_MEDIA_IMAGES`/`READ_MEDIA_AUDIO`, `QUERY_ALL_PACKAGES` 등을 선언하고 `LocationTrackerService`(`foregroundServiceType="location"`), `LocationBootReceiver`(`BOOT_COMPLETED`)를 등록합니다. 통화 녹음·화면 제어 권한은 실험실 기능을 활성화한 경우에만 사용됩니다.
- **실험실 기능**: 통화 녹음·전사(`CallRecordingService`)와 화면 제어·HUD(`PhoneAgentAccessibilityService`, `PhoneAgentSessionService`)는 실험실 플러그인 활성화 및 관련 권한 허용 후에만 동작합니다.
- **휴대폰 사용 공유 기능**: 채팅·자동화 훅(`phone.use.request`)·플러그인은 `/api/phone/use/tasks` 또는 `phone_use.request_task`/`request_phone_use` 도구로 같은 휴대폰 작업 큐에 목표를 넣을 수 있습니다. Android는 포그라운드 복귀·백그라운드 알림 리스너 폴링에서 대기 작업을 감지해 실행합니다. HUD와 상태 화면은 단계 로그 대신 **목표와 문장 단위 계획**을 표시하고 완료한 문장은 초록색으로 표시합니다. 실행이 끝나면 자동으로 원래 앱으로 돌아가 결과를 서버로 보고하고, 서버가 결과를 분석한 답변을 채팅에 이어 붙여 대화를 계속합니다. 단계 수 제한은 없으며 중지 버튼으로 언제든 멈출 수 있습니다.
- **채팅 근거 대화**: 에이전트 응답에 근거가 있으면 `근거 대화` 카드에 도구 요약이 아니라 저장된 실제 대화(사용자·하루 채팅, 같은 방 알림·대화 원문, 통화 전사)를 시간순 말풍선 `실제 대화 N턴`으로 보여주고, 그 아래 `하루의 생각` 한 줄을 표시합니다. 도구 호출은 live/폴백 채팅 모두 `chat_messages.tool_events`에 저장되며, 모델이 반환한 `THOUGHT:` 줄은 본문에서 분리해 `thought` 컬럼에 저장합니다.

서버 주소는 `SharedPreferences("pulseroute_collector")`의 `base_url` 키(앱 설정)로 지정합니다. USB 개발이면 `adb reverse tcp:8000 tcp:8000` 후 `http://127.0.0.1:8000`, Wi-Fi면 PC의 LAN IP를 사용합니다(디버그 빌드에서만 HTTP 허용). 운영 서버는 HTTPS URL을 사용해야 합니다. 설치 후 **설정 > 앱 > 특수 접근 > 알림 접근**과 알림·위치 권한을 허용해야 합니다.

> **검증 범위**: `gradle :app:compileDebugKotlin` 및 `:app:assembleDebug`(Gradle 8.12 오프라인 캐시) 컴파일은 통과했습니다. Android 실기기 런타임 검증(특히 백그라운드 위치 권한·부팅 복구·배터리 최적화·접근성/HUD 실제 동작)은 별도로 필요합니다.

---

## 8. 새로 만든 범위와 기존 자산 구분

별도 레거시 프로젝트를 포크하지 않고 처음부터 새로 작성한 코드베이스입니다.

| 구분 | 경로 | 내용 | 성격 |
|---|---|---|---|
| 신규 구현 | `backend/` | FastAPI API, SQLite 영속화·마이그레이션, Deep Agents 오케스트레이션, 결정론적 경로·스케줄·준수 엔진, 자동 재계획, 정책 가드, 인증/멀티유저, 자동화 데몬 | 신규 코드 |
| 신규 구현 | `frontend/` | 시간표·준수 배지/배너·제안 승인·채팅 스트림·플러그인·설정을 제공하는 웹 UI | 신규 코드 |
| 신규 구현 | `android-app/` | 알림 수집, 백그라운드 승인/거절, 인라인 답장, 백그라운드 실시간 위치 추적, WebView, 실험실 기능 | 신규 코드 |
| 신규 구현 | `tests/` | 경로·스케줄·시나리오·정책·인증·DB 마이그레이션·모호성·프로액티브·약속 추출·위치·준수·운영 하드닝·채팅 근거/생각·네이버 지도 장소 검증·OpenGateway 판단 모델 회귀 테스트 223개, 28개 파일(`pytest.ini`, `requirements-dev.txt`) | 신규 코드 |
| 고정 시드 | `data/` | `profiles.json`, `initial_schedule.json`, `scenarios.json` | 데모 재현용 픽스처 |
| 실행 산출물 | `pulseroute.db`, `users/`, `traces/`, `app_logs.jsonl` | SQLite DB·사용자 DB·추적·앱 로그 | 런타임 생성물, Git 추적 제외 |

외부 SaaS(DeepSeek/OpenGateway, NCP Maps, LangSmith)는 코드 자산이 아니라 선택적 런타임 의존성입니다. 키가 없어도 mock·폴백 경로로 전체 흐름을 재현할 수 있습니다.

---

## 9. 알려진 한계

- **발신 메시지는 수집되지 않습니다.** Android `NotificationListenerService`는 사용자에게 도착한 알림만 전달합니다. 사용자가 직접 보낸 답장은 대화 맥락에 포함되지 않습니다.
- **대중교통 상세는 네이버 지도 응답에 의존합니다.** 일정 사이 자동 이동 블록은 `ROUTING_MODE != mock`일 때 네이버 지도 대중교통 길찾기 응답을 저장하고 현재 시각·GPS 기반 탑승 안내를 생성합니다. 응답이 없거나 `ROUTING_MODE=mock`이면 결정론적 폴백을 사용합니다. 단발 경로 계산은 NCP Driving API 보정치 또는 키 없는 OSRM 자동차 경로를 사용하며, 실시간 교통에 따라 달라질 수 있습니다.
- **LLM 키가 없어도 동작하지만 품질은 달라집니다.** `DEEPSEEK_API_KEY`/`OPEN_GATEWAY_API_KEY`가 없거나 잔액이 부족하면 동일한 도구와 결정론적 수학 엔진을 실행하는 로컬 안전 폴백 모드로 전환됩니다. 흐름과 수치는 재현되지만 자연어 판단·답장 문장의 품질과 지연 시간은 live 모드와 다를 수 있습니다.
- **통화 녹음·전사는 실험실 기능입니다.** 통화 상대방의 동의와 지역 법규(통신비밀보호법 등)를 준수할 책임은 사용자에게 있으며, Play Store 정책상 통화 녹음·접근성 서비스는 엄격한 제한과 심사 대상입니다.
- **접근성 기반 화면 제어는 실험실 기능입니다.** `PhoneAgentAccessibilityService`는 사용자가 직접 실행한 세션에서만 동작하도록 설계됐지만, 민감 화면(결제·비밀번호 등)에서의 사용은 권장하지 않으며 Play 정책상 접근성 API 사용 목적이 명확해야 합니다.
- **네이티브 앱은 `AUTH_REQUIRED=true`일 때 로그인이 필요합니다.** WebView에서 로그인해 토큰이 동기화되지 않으면 알림 인입·승인/거절·위치 전송·프로액티브 폴링이 401로 실패합니다. 앱 내 로그인 UI 또는 WebView 로그인 후 동기화가 선행되어야 합니다.
- **백그라운드 실시간 위치는 권한·정책·배터리 제약을 받습니다.** Android 11+에서는 사용자가 설정에서 "항상 허용"을 선택해야 하며, 제조사 배터리 최적화가 포그라운드 서비스를 종료할 수 있습니다. Google Play는 백그라운드 위치 사용 선언·공개(disclosure)를 요구하므로 배포 전 정책 검토와 실기기 검증이 필요합니다.
- **일정 준수·자동 재계획은 신선한 위치와 경로 정확도에 의존합니다.** 기기 위치가 30분보다 오래되면 `STALE_LOCATION`으로 조치를 보류해 잘못된 자동 조정을 막습니다. live 모드는 Naver 경로를 사용하고, `ROUTING_MODE=mock`·오프라인에서는 결정론적 추정치를 쓰므로 일부 출발지→목적지 쌍의 ETA가 실제와 다를 수 있습니다. 도착 반경 250m·신선도 30분 등 임계값은 파일럿 데이터로 보정이 필요합니다.
- **프로액티브 알림은 60초 폴링 기반입니다.** FCM 푸시가 아니므로 알림 도착이 최대 약 1분 지연될 수 있고, OS의 백그라운드 제한에 영향을 받을 수 있습니다.
- **자동 답장 전송은 비활성입니다.** 답장 초안을 알림 인라인 답장·공유 시트로 전달할 뿐, 카카오톡·문자로 자동 전송하지 않습니다.
- **공유 링크와 Google OAuth 설정**은 서버 환경에 의존합니다. Google 로그인은 `GOOGLE_CLIENT_ID`/`GOOGLE_CLIENT_SECRET`이 필요하고, 공유 링크는 토큰 파일 기반으로 별도 만료 정책이 없습니다.
- **실기기 런타임 검증은 아직 별도로 필요합니다.** Android 디버그 빌드는 Gradle 8.12로 컴파일을 확인했지만, 접근성 HUD·백그라운드 위치·통화 전사 폴링과 Play 정책 검증은 실기기에서 추가로 확인해야 합니다.

### 최근 운영 보완 메모 (2026-12-18)

- Three.js를 `/static/vendor/three.min.js`로 자체 호스팅해 ORB 404를 제거했고, SSE는 쿼리 토큰 대신 `Authorization` 헤더 기반 fetch 스트림과 가시성 기반 연결/지수 백오프로 전환했습니다.
- 앱 로그·서버 로그의 `token=`은 `***`로 마스킹되고 1MB×3 회전합니다.
- 긴 통화는 `/api/plugins/call/upload`가 즉시 `job_id`를 반환하고 `/api/plugins/call/jobs/{id}`로 폴링하는 비동기 전사(로컬 STT 900초 타임아웃)로 처리합니다.
- 알림은 미디어/초단문 노이즈·60초 동일 중복·같은 방 3분 내 HOLD 중복을 LLM 없이 억제합니다. `SILENT`/`NO_CHANGE` 결정과 트레이스는 경량화/기본 생략하고 14일 보존 유지보수를 기동·시간별로 실행합니다.
- `/api/version`·`/api/diagnostics`·`/api/health/ready`로 배포 버전·DB·기기 하트비트·자동화 오류를 노출하고, `/api/route`는 30초 캐시와 빈 일정 200 응답, `/api/background/tick`은 5초 코얼레싱을 사용합니다.

---

## 10. 배포 가이드 (Oracle Cloud Always Free)

Ubuntu 인스턴스(예: `VM.Standard.A1.Flex` 또는 `VM.Standard.E2.1.Micro`) 기준입니다. Uvicorn은 외부에 직접 노출하지 않고 Nginx 뒤에서 `127.0.0.1:8000`으로만 수신합니다.

### 10.1 인스턴스와 방화벽

Oracle Cloud 콘솔의 Security List(또는 NSG) 인바운드 규칙에 `22`, `80`, `443`만 엽니다. `8000`은 공개하지 않습니다.

```bash
sudo apt update
sudo apt install -y git nginx python3.11 python3.11-venv
```

이미지에 Python 3.11 패키지가 없다면 deadsnakes PPA 등으로 3.11을 설치한 뒤 `python3.11 -m venv`를 사용합니다.

### 10.2 애플리케이션 준비

```bash
cd /home/ubuntu/pulseroute
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
nano .env
```

운영 `.env`에서 최소한 다음 값을 조정합니다.

```dotenv
HOST=127.0.0.1
PORT=8000
DB_PATH=pulseroute.db
AGENT_MODE=live
HOOK_AGENT_TIMEOUT_SECONDS=60
AUTOMATION_ENABLED=true
AUTOMATION_INTERVAL_SECONDS=15
ROUTING_MODE=naver

# 운영 보안 (필수 권장)
AUTH_REQUIRED=true
CORS_ORIGINS=https://your-domain.example
HOOK_SHARED_SECRET=<충분히 긴 랜덤 문자열>
```

- `AUTH_REQUIRED=true`를 켜면 게스트 접근이 차단되고 사용자별 DB가 생성됩니다. 공개가 필요한 경로는 `GET /api/health`, `/api/auth/*`, `/api/share/*`, `/`·`/share/{token}`이며, 외부 훅은 `X-Hook-Secret` 헤더가 있어야 합니다.
- `CORS_ORIGINS`는 운영 도메인만 나열합니다(빈 값은 교차 출처 차단, `*`는 자격 증명 없이 전체 허용이므로 운영에서 권장하지 않음).
- `HOOK_SHARED_SECRET`은 외부 `POST /api/hooks/trigger` 호출에 `X-Hook-Secret` 헤더로 전달합니다. 값이 비어 있으면 `AUTH_REQUIRED=true`에서도 훅 트리거는 인증 대상이 됩니다.
- `DEEPSEEK_API_KEY`(또는 `OPEN_GATEWAY_API_KEY`), `NCP_CLIENT_ID`, `NCP_CLIENT_SECRET`, `LANGSMITH_API_KEY`, Google 로그인용 `GOOGLE_CLIENT_ID`/`GOOGLE_CLIENT_SECRET`은 발급받은 실제 값을 `.env`에 직접 입력합니다. 판단 모델은 `DECISION_API_KEY`가 비어 있으면 `OPEN_GATEWAY_API_KEY` 또는 OpenGateway 기반 `DEEPSEEK_BASE_URL`의 `DEEPSEEK_API_KEY`를 재사용합니다. NCP 키가 없으면 `ROUTING_MODE=auto`가 OSRM/OpenStreetMap으로 폴백하고, DeepSeek 키가 없으면 `AGENT_MODE=auto`가 로컬 폴백 에이전트로 동작합니다.
- 24/7 자동화를 API 프로세스와 분리하려면 `EMBEDDED_DAEMON=false`로 두고 `python -m backend.worker`를 별도 systemd 서비스나 컨테이너 프로세스로 실행합니다. 어느 구성에서도 DB 리더 리스가 중복 사이클을 막습니다.

애플리케이션은 `python-dotenv`로 프로젝트 루트의 `.env`를 직접 읽으므로 systemd의 `EnvironmentFile`을 별도로 지정하지 않습니다.

### 10.3 systemd 서비스

`/etc/systemd/system/pulseroute.service`를 생성합니다.

```ini
[Unit]
Description=PulseRoute FastAPI service
After=network.target

[Service]
Type=simple
User=ubuntu
Group=ubuntu
WorkingDirectory=/home/ubuntu/pulseroute
Environment=PYTHONUNBUFFERED=1
ExecStart=/home/ubuntu/pulseroute/.venv/bin/uvicorn backend.main:app --host 127.0.0.1 --port 8000
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now pulseroute
sudo systemctl status pulseroute
sudo journalctl -u pulseroute -f
```

### 10.4 Nginx 리버스 프록시와 HTTPS

`/etc/nginx/sites-available/pulseroute`를 생성합니다. SSE 엔드포인트 `/api/chat/stream`과 `/api/events`는 버퍼링을 끄지 않으면 이벤트가 한 번에 몰려 도착합니다.

```nginx
server {
    listen 80;
    listen [::]:80;
    server_name your-domain.example;

    client_max_body_size 1m;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }

    location /api/chat/stream {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;

        proxy_buffering off;
        proxy_cache off;
        proxy_read_timeout 3600s;
        proxy_send_timeout 3600s;
    }

    location /api/events {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;

        proxy_buffering off;
        proxy_cache off;
        proxy_read_timeout 3600s;
        proxy_send_timeout 3600s;
    }
}
```

```bash
sudo ln -s /etc/nginx/sites-available/pulseroute /etc/nginx/sites-enabled/pulseroute
sudo rm -f /etc/nginx/sites-enabled/default
sudo nginx -t
sudo systemctl reload nginx
sudo apt install -y certbot python3-certbot-nginx
sudo certbot --nginx -d your-domain.example
```

Certbot이 443 인증서와 HTTP→HTTPS 리다이렉트를 적용합니다.

### 10.5 방화벽과 배포 확인

```bash
sudo ufw allow OpenSSH
sudo ufw allow 'Nginx Full'
sudo ufw enable

curl -I http://127.0.0.1:8000/
curl -I https://your-domain.example/
curl https://your-domain.example/api/health
```

### 10.6 Android 서버 URL

운영 서버는 HTTPS 도메인을 사용합니다. 릴리스 빌드는 `usesCleartextTraffic="false"`와 네트워크 보안 설정으로 평문 HTTP를 차단하고 WebView 혼합 콘텐츠도 `MIXED_CONTENT_NEVER_ALLOW`로 막습니다. 앱 설정의 서버 주소(`base_url`)에 `https://your-domain.example`을 입력하고, 앱 내 WebView에서 로그인해 `haru_auth_token`이 네이티브 `auth_token`으로 동기화되게 합니다. `AUTH_REQUIRED=true`인 운영에서는 이 토큰이 있어야 60초 프로액티브 폴링(`/api/proactive/alerts`)과 백그라운드 위치 업로드(`/api/location`)가 동작합니다. 백그라운드 실시간 위치는 Android 11+에서 설정의 "항상 허용" 권한과 Play Store 백그라운드 위치 선언·공개가 필요하며, 제조사 배터리 최적화 예외를 안내해야 합니다. 로컬 개발은 디버그 빌드에서만 `http://127.0.0.1:8000`(`adb reverse`) 또는 LAN IP를 사용합니다(디버그 빌드는 평문 HTTP와 혼합 콘텐츠를 허용). Android Kotlin 컴파일·실기기 빌드는 Gradle이 있는 환경에서 별도로 확인해야 합니다.

---

## 관련 문서

- [docs/DIRECTION.md](docs/DIRECTION.md) — 제품·기술 방향, 로드맵, 정책·프라이버시, 의사결정 제안
