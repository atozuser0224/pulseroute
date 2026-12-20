# PulseRoute(하루) 제품·기술 방향

작성 기준: 2026-12-19 현재 저장소 상태. 수치는 실제 코드/실행 결과 기준이며, 미구현 항목은 "제안" 또는 "계획"으로 구분한다.

## 0. 한 줄 진단

**"알림→판단→결정론적 경로 계산→승인/안전 자동 반영→되돌리기"라는 핵심 루프와 백그라운드 실시간 위치·프로액티브 알림·ETA 기반 일정 준수/자동 재계획이 검증됐다. 다만 기능 표면(라우트 71개·도구 20개·플러그인 12개)과 모놀리식 진입점(`backend/main.py` 3,446줄, `frontend/app.js` 5,353줄)이 제품 검증 속도를 앞질렀다. 지금은 기능 추가가 아니라 신뢰 경계(정책·인증·프라이버시)와 관측 가능성을 다지며 파일럿 검증으로 넘어가는 단계다.**

근거:

- **작동하는 자산**
  - 핵심 루프: 알림 인입(`POST /api/notifications/ingest`) → `ACTION_PROPOSED`/`SILENT`/`NO_CHANGE`/`HOLD` 판단 → 승인/거절/되돌리기 → `action_history` 반영.
  - 5개 고정 시나리오(`data/scenarios.json`)와 회귀 테스트: `tests/` 23개 테스트 파일, `.venv/Scripts/python -m pytest -q` → **195 passed, 0 failed**(2026-12-19 확인). 장소 검증은 `test_places.py`로 네이버 지도 검색 파싱·지역 우선 정렬·미확인 장소 거부를 검증한다. Android 디버그 APK는 Gradle 8.12로 컴파일·조립을 확인했다.
  - 판단 모델 도입: OpenGateway `/v1/decisions`의 `sionic-ai/jev-omni`(폴백 `openai/gpt-6-luna`)가 알림 인텐트·노이즈, 채팅 새 약속 의도, AM/PM 힌트, 훅 행동·위험, 종료 일정 참석 여부, 자동 반영 안전성, 대화방 관계를 `noul`/`choice`/`score`로 판정한다. 코드는 날짜·장소 추출, 경로 산술, 임계값, HARD 일정·삭제·취소·필수값 불변식을 담당하고, 모델 비활성·오류 시 기존 결정론 규칙으로 폴백한다.
  - 결정론 엔진 분리: `backend/routing.py`, `backend/scheduler.py`, 약속 추출 `backend/agent/appointment_nlu.py`, 일정 준수 `backend/adherence.py`. LLM은 도구 결과를 인용만 한다.
  - 장소 신뢰 경계: 사용자에게 보이는 장소는 네이버 지도에 실제로 등록된 장소만 사용한다. `/api/places`와 `search_naver_places` 도구는 NAVER API HUB 지역 검색(키 구독 시) → NAVER Map 모바일 검색 폴백만 사용하고, 실패 시 빈 결과를 반환한다(로컬 가상 거점·OSM 대체 없음). 일정 폼은 검색 결과 선택을 강제하고, API/에이전트는 `resolve_naver_place`로 정식 장소명·좌표를 확인한 뒤 저장하며 미확인 장소는 400 또는 `HOLD`로 거부한다.
  - 일정 준수·자동 재계획: `adherence.py`가 활성 비-TRAVEL 블록을 `ON_TRACK`/`ARRIVED`/`ATTENDED`/`AT_RISK`/`LATE`/`MISSED`/`STALE_LOCATION`/`UNKNOWN`/`SKIPPED`로 판정(도착 250m·위치 신선도 30분·전망 4시간·종료 후 60분). `automation.py`가 `time.adherence_check` 체크포인트(pre30·pre10·start·late10)와 `location.updated`/`time.departure_window`에서 SOFT는 ETA 기준 자동 미루기(`DELAYED`)·이동 재구성, HARD는 시각 유지·최속 동선/지연 경고, 변경 없으면 `NO_CHANGE`. `time.event_ended`는 신선한 위치가 멀면 `HOLD`. `GET /api/adherence`가 동일 판정을 노출하고 웹 UI가 배지·배너로 표시.
  - 안전 가드: `auto_apply` 기본값 **true**이며 `backend/policy.py: evaluate_auto_apply()`가 안전·가역 범주만 허용한다: TRAVEL 전용 변경, `time.event_ended` 상태-only 완료 처리, `location.updated`/`time.departure_window`/`time.adherence_check`의 SOFT 시작·종료·상태 변경, `notification.received`의 신뢰도 0.9 이상 SOFT 새 약속 추가. HARD 약속 변경·장소/제목/날짜 변경·취소는 승인 필수. 자동 반영은 `action_history`에 `APPROVED`로 남고 `AUTO_APPLIED` 알림의 되돌리기로 취소 가능하다.
  - 멀티유저/인증: `AUTH_REQUIRED` 기본 false(게스트), true면 `/api/*` 인증 필수(공개: `GET /api/health`, `/api/auth/*`, `/api/share/*`, `OPTIONS`, `HOOK_SHARED_SECRET` 설정 시 `X-Hook-Secret`이 맞는 `POST /api/hooks/trigger`). 사용자 DB는 `users/<uid>/pulseroute.db`.
  - 저장소: SQLite 13개 테이블, `SCHEMA_VERSION=1` + `PRAGMA user_version` 마이그레이션, WAL, `busy_timeout=5000`. `backend/db.py`의 중복 `_DEFAULT_USER_SETTINGS` 정의도 단일 정의로 정리됨.
  - 웹: 플러그인 카탈로그 12개(실험실 2개: `call-recorder`, `phone-agent`), 자동 반영 체크박스 기본 체크("안전한 변경 자동 반영"), 부팅 401 시 로그인 탭 전환·로그인 후 상태 재로드.
  - Android: 알림 화이트리스트 KakaoTalk·Samsung/Google Messages + 주요 DM 앱(Instagram·Threads·Messenger·Telegram·WhatsApp·Discord·LINE·BAND·X·Google Chat·Teams·Slack), 백그라운드 승인/거절, 인라인 답장, `LocationTrackerService` 포그라운드 서비스 기반 백그라운드 실시간 위치(15초/10m, `START_STICKY`, 25m/30초 업로드 스로틀, `LocationBootReceiver` 부팅 복구, `bg_location_enabled` 기본 true, 웹 설정 토글), WebView 신뢰 origin 제한·외부 링크 브라우저·`PulseNative` 브리지 신뢰 origin 격리, 릴리스 평문 차단/혼합 콘텐츠 `MIXED_CONTENT_NEVER_ALLOW`·디버그 로컬 HTTP/혼합 콘텐츠 허용, `onPageFinished`·`onResume`에서 WebView 토큰을 네이티브 `SharedPreferences`로 동기화하고 모든 네이티브 HTTP/WS 호출에 Bearer 헤더 첨부(토큰 없으면 기존 게스트 동작). 리스너 생존 중 `ScheduledExecutorService`로 `/api/proactive/alerts`를 시작 5초·이후 60초 간격 폴링(중복 실행 가드, 커서·최대 100개 seen-id 영속, 8초 타임아웃, 조용한 오류 처리)하고 `AUTO_APPLIED` 알림에 되돌리기 액션을 제공한다. `POST /api/location`은 서버 지리 앵커(`label_lat`/`label_lng`/`label_at`) 기준으로 앵커 거리 <150m·경과 <600초면 이전 비일반 라벨을 재사용해 역지오코딩을 생략하고 `moved`를 반환한다. Android 클라이언트는 `{lat, lng, accuracy}`만 전송한다.
- **구조적 문제**
  - `backend/main.py` 3,446줄에 라우트·인증·플러그인·자동화·프로액티브·공유·음성 등이 혼재. 라우트 71개로 변경 영향 범위 파악이 어렵다.
  - `frontend/app.js` 5,943줄 단일 파일. 플러그인 상세 분기·상태 렌더·준수 배지/배너·네이티브 브리지가 한 파일에 집중.
  - LLM 호출 경로가 알림/훅/채팅/플러그인별로 분산돼 있고, 토큰 비용·지연·실패율 통합 대시보드가 없다(로컬 `traces/*.json`, `app_logs.jsonl`만 존재).
  - Android는 여러 권한(`READ_PHONE_STATE`, `RECORD_AUDIO`, `SYSTEM_ALERT_WINDOW`, `READ_MEDIA_IMAGES`/`READ_MEDIA_AUDIO`, `QUERY_ALL_PACKAGES`, 포그라운드 서비스 등)을 선언하지만 실험실 기능은 opt-in. 스토어 정책·심사 리스크가 남아 있다.
  - 백엔드 테스트는 195개(23개 파일)로 확대됐고 Android Kotlin 컴파일·디버그 APK 조립과 웹 UI(Three.js ORB·진단·SSE 위치 갱신·근거 대화 카드·네이버 지도 장소 검증) 브라우저 검증을 마쳤다. 실기기 런타임(접근성 HUD·백그라운드 위치·통화 전사 폴링)과 Play 정책 검증은 남아 있다.
  - 프로액티브 알림은 FCM이 아닌 60초 폴링이며, 답장 자동 전송은 아직 비활성이다. 백그라운드 위치는 Android 11+ "항상 허용" 권한·제조사 배터리 최적화·Play 백그라운드 위치 선언/공개 요구사항에 영향을 받는다.
  - 플러그인 데이터·설정 일부가 사용자 디렉토리 JSON 파일(`voice_profile.json`, `plugin_configs.json`, `call_turns.json` 등)과 SQLite에 이중 저장된다.

## 1. 포지셔닝

**"내 알림을 읽고, 내 하루의 이동·시간표를 대신 계산해 주는 조용한 개인 비서."**

- 카테고리: 알림 기반 개인 일정·동선 에이전트 (캘린더 앱도, 범용 챗봇도 아님).
- 차별점:
  1. 알림 스트림을 상시 감시하되 **기본은 침묵**.
  2. 이동 시간·충돌·재배치를 **결정론적으로 계산**해 숫자를 신뢰할 수 있게.
  3. 변경은 **사용자 승인**이 기본이지만, 이동 블록·유연 일정·고신뢰 새 약속·완료 처리처럼 안전하고 되돌릴 수 있는 변경은 기본 자동 반영하고 알림으로 되돌리기를 제공.
  4. 국내 생활 밀착 표면(카카오톡·문자·천안 버스·등하교·토스)에 맞춘 실행형 기능.
- 타깃 사용자:
  - 1차: 대학생·사회초년생. 하루에 약속·수업·알바가 3~6개 있고, 장소 변경 알림을 자주 받으며, 이동 수단 선택에 민감한 사용자.
  - 2차: 자주 약속이 바뀌는 팀원·프리랜서. 다만 초기 검증은 1차에 집중한다.
- 코어 루프:
  1. 알림/위치/시간 이벤트가 들어온다.
  2. 에이전트가 일정 변경 여부를 판단한다(`SILENT`·`NO_CHANGE`·`HOLD`·`ACTION_PROPOSED`).
  3. 변경 시 경로·충돌·재배치안과 답장 초안을 계산한다.
  4. 사용자가 승인·거절·되돌리기·직접 편집을 한다.
  5. 그 이력이 프로필·기억·다음 제안에 반영된다.
- 제품 원칙:
  - **Silence by Default**: 불확실하면 말하지 않고 기록만 한다.
  - **Deterministic Math**: 숫자는 결정론 엔진, LLM은 판단·문장만.
  - **Human-in-the-Loop**: 일정 확정은 승인 경유가 기본. 자동 반영은 `policy.py`의 안전·가역 범주로 제한하고 항상 되돌리기 가능하며, 중요 변경·취소는 승인 필수.
  - **Minimal Surface**: 검증되지 않은 기능은 카탈로그/메인 동선에 노출하지 않는다.
  - **Privacy first**: 원문 알림·통화·위치의 보관 범위를 최소화하고 사용자에게 명시한다.
- 안티골(하지 않을 것):
  - 모든 기능을 넣은 만능 슈퍼앱화. 코어 루프 밖 기능은 실험실/플러그인으로 격리.
  - LLM이 일정 시간·경로·금액을 직접 확정하게 두기.
  - 비가역·무단 자동 반영, 무제한 데이터 보관, 동의 없는 통화 녹음/화면 수집, 사용자 확인 없는 답장 자동 전송.
  - 미구현 기능을 카탈로그에 올려 "있는 척"하는 것(과거 정리 완료, 재발 방지).
  - 해커톤 데모 전용 하드코딩을 실사용 경로로 확장.

## 2. Keep / Freeze / Lab

| 영역 | 분류 | 결정 | 근거 |
|---|---|---|---|
| 알림 판단·승인·되돌리기·안전 자동 반영 코어 루프 | **Keep** | 지속 투자, 지연·정확도·오탐·오자동 반영 개선 | 5개 시나리오와 결정론 도구, 테스트 182 passed |
| 결정론 경로·재배치·약속 추출(`routing.py`, `scheduler.py`, `appointment_nlu.py`) | **Keep** | 외부 의존 폴백 유지, 성능·캐시·NLU 정확도 개선 | 키 없이도 동작, 결정론 약속 파싱 |
| 일정 준수·자동 재계획(`adherence.py`, `time.adherence_check`, `/api/adherence`) | **Keep** | 임계값 보정·상태 커버리지 확대, HARD 시각 불변 유지 | ETA 기반 SOFT 지각 조정·HARD 지연 경고·종료 참석 확인 구현, `test_adherence.py` 20개 |
| `auto_apply` 정책 가드(`policy.py`) | **Keep** | 기본 on 유지, 안전·가역 범주 제한과 정책 테스트 확대 | TRAVEL·완료 처리·`time.adherence_check` SOFT 타이밍·고신뢰 SOFT 새 약속 허용, HARD/장소/취소 승인 |
| 프로액티브 알림(`/api/proactive/alerts`, Android 60초 폴링) | **Keep(단계적)** | 파일럿까지 유지, 이후 FCM 전환 검토 | 브리핑·저녁 리뷰·대중교통·출발 알림·자동 반영 되돌리기 전달 |
| 백그라운드 실시간 위치(`LocationTrackerService`, 부팅 복구, 설정 토글) | **Keep(조건부)** | 기본 on 유지, Play 선언·배터리 최적화·동의 UX 보강 | 출발 알림·동선 자동 조정의 입력 품질 확보, PIPA·Play 정책 준수 필요 |
| 인증·멀티유저·사용자별 SQLite | **Keep** | 운영 기본값 `AUTH_REQUIRED=true`로 전환 | 구현됨, Android 토큰 동기화 있음 |
| 플러그인 12개 카탈로그 | **Freeze** | 신규 플러그인 추가 동결, 기존 품질·에러 처리만 | 표면 과다, 구현 품질 편차 |
| Google 캘린더·Notion·택배·날씨 등 부가 플러그인 | **Freeze** | 버그 수정·최소 유지, 확장 없음 | 코어 루프와 거리 있음 |
| `phone-agent`(접근성 화면 제어) | **Lab** | opt-in 실험실 유지, 기본 숨김·경고 | Play 접근성 정책·민감 화면 리스크 |
| `call-recorder`(통화 녹음·전사) | **Lab** | opt-in 실험실 유지, 동의·법적 안내 필수 | 통신비밀보호법·Play 정책 리스크 |
| `backend/main.py` 추가 확장 | **Freeze** | 신규 라우트는 모듈 분리 후 | 3,446줄 모놀리식 |
| 5개 시나리오 픽스처 | **Keep** | 회귀 기준선 유지 | 데모·테스트 공통 자산 |

## 3. 단계별 로드맵

### Phase 0 — 기반 정리 (완료 항목 + 잔여)

완료된 것:

- 인증/멀티유저(가입·로그인·Google OAuth, Bearer/쿠키/SSE 토큰, 사용자별 DB `users/<uid>/`).
- `AUTH_REQUIRED` 게이트와 공개 경로 정의, `HOOK_SHARED_SECRET` 기반 훅 인증.
- CORS 허용 목록(`CORS_ORIGINS`)과 보안 헤더(`X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`), `GET /api/health`.
- 안전 자동 반영: `auto_apply` 기본 **true** + `policy.evaluate_auto_apply()` 범주 제한(TRAVEL 전용, `time.event_ended` 완료 처리, `location.updated`/`time.departure_window`/`time.adherence_check` SOFT 타이밍·상태 변경, `notification.received` 고신뢰(≥0.9) SOFT 새 약속 추가). HARD·장소·제목·날짜 변경·취소는 승인 대기. 자동 반영은 `action_history` `APPROVED`·`AUTO_APPLIED` 알림·undo로 추적.
- 일정 준수·자동 재계획: `backend/adherence.py`(도착 250m, 위치 신선도 30분, 전망 4시간, 종료 후 60분; `ON_TRACK`/`ARRIVED`/`ATTENDED`/`AT_RISK`/`LATE`/`MISSED`/`STALE_LOCATION`/`UNKNOWN`/`SKIPPED`). `automation.py`의 `time.adherence_check` 체크포인트(pre30·pre10·start·late10, 디듀프) 및 `location.updated`/`time.departure_window`가 가장 급한 일정을 선택해 재계획. SOFT는 ETA 기준 5분 올림 지연(`DELAYED`)·이동 블록 재구성, HARD는 시각 유지·가장 빠른 동선·지연/택시 경고, 변화 없으면 `NO_CHANGE`. `time.event_ended`는 신선한 위치가 약속 장소 밖이면 `HOLD`. `GET /api/adherence`(인증은 `/api/state`와 동일)가 `{ok, items, generated_at}` 반환. `backend/agent/prompts.py`에 훅 지침 반영. 프론트는 부팅·폴링·SSE·틱 후 병렬 조회해 카드 배지(`AT_RISK` "지각 위험 · N분", `LATE` "지각 중 · N분", `MISSED` "미참석 확인 필요")와 긴급도 `MISSED` > `LATE` > `AT_RISK` 배너 표시.
- 결정론 약속 추출: `backend/agent/appointment_nlu.py` (상대 날짜·다양한 시간 표현·범위·장소 파싱, 기본 60/90분, 모호한 시각·누락은 HOLD, 1:1 0.92·단톡 0.8 SOFT 새 약속, HARD 충돌 HOLD, SOFT 겹침 ACTION_PROPOSED, 당일 이동 블록 자동 계획). 기존 시나리오 01–05 동작 유지.
- 프로액티브 전달: `GET /api/proactive/alerts`(배경 틱·훅 사이클 실행, `since` 포함, dedupe, limit, `{ok, cursor, alerts, processed}`; kind: `ACTION_PROPOSED`, `HOLD`, `AUTO_APPLIED`, `BRIEFING`, `EVENING_REVIEW`, `TRANSIT_GUIDANCE`, `DEPARTURE_NUDGE`, `PERSONA_ASK`). `_run_background_tick_body`에 KST 20:00~23:30 1일 1회 저녁 리뷰(`EVENING_REVIEW`) 추가.
- 백그라운드 실시간 위치: Android `LocationTrackerService`(포그라운드 서비스 `location`, 채널 `pulseroute_location`, 상시 알림 "하루가 위치를 확인하고 있어요", `LocationManager` FUSED(31+)/NETWORK/GPS, 15초/10m, `START_STICKY`, 첫 수신·≥25m·≥30초 업로드 스로틀, Bearer 헤더, `{lat, lng, accuracy}`만 전송·HTTP 상태만 확인, 클라이언트 라벨 캐시 없음, 오류 무시) + `LocationBootReceiver`(`BOOT_COMPLETED`, `bg_location_enabled` 기본 true·권한 확인 시 재시작). `MainActivity`는 resume 시 추적 시작·Android 10+ 백그라운드 위치 권한 프로세스당 1회 요청(11+ 설정 이동), 포그라운드 60초 `locationTick`은 서비스 미실행 시 폴백. `PulseNative`에 `isBackgroundLocationEnabled()`/`setBackgroundLocationEnabled()` 추가(`pulseroute_collector`/`bg_location_enabled`), 웹 설정 "백그라운드 실시간 위치" 토글은 브리지 존재 시만 표시. 매니페스트에 `ACCESS_BACKGROUND_LOCATION`, `FOREGROUND_SERVICE_LOCATION`, `RECEIVE_BOOT_COMPLETED`와 서비스/리시버 등록.
- 위치 API 최적화(서버 앵커): `db.set_device_location`이 `label_lat`/`label_lng`/`label_at`을 위치 레코드에 저장. 명시적 비일반 클라이언트 라벨이 최우선(현재 좌표/시각으로 앵커), 아니면 이전 비일반 라벨+앵커를 앵커 거리 <150m·라벨 경과 <600초일 때 재사용(역지오코딩 생략). 첫 수신·앵커에서 ≥150m·600초 경과·이전 라벨 일반값(`""`, `"현재 위치"`, `"내 위치"`)이면 `reverse_geocode_naver` 호출 후 앵커 갱신. 앵커 없는 레거시 레코드는 이전 비일반 라벨에 한해 이전 좌표/`updated_at`으로 폴백. `moved`는 첫 수신·앵커 ≥150m·해석 라벨 변경·명시 라벨 변경 시 true이며 응답 `{user_location, state, moved}`, `location.updated` 훅/디듀프/브로드캐스트 유지. `tests/test_location.py` 8개 테스트.
- DB 정리: 13개 테이블, 스키마 버전 마이그레이션, WAL, `busy_timeout`, 중복 `_DEFAULT_USER_SETTINGS` 정의 제거.
- 프론트: 플러그인 카탈로그 12개 정리, 실험실 2개 경고, 자동 반영 체크박스 기본 체크("안전한 변경 자동 반영" — 이동·유연 일정·새 약속 자동, 중요 변경 승인), 401 부팅 처리·로그인 후 재로드.
- Android 하드닝: 매니페스트 `usesCleartextTraffic="false"` + 네트워크 보안 설정(메인 차단·디버그만 로컬 HTTP 허용), WebView 혼합 콘텐츠 릴리스 차단(`MIXED_CONTENT_NEVER_ALLOW`)·디버그만 허용, WebView 신뢰 origin 격리·외부 링크 브라우저 전환·`PulseNative` 브리지 신뢰 origin 한정, `onPageFinished`·`onResume` 토큰 동기화와 모든 네이티브 HTTP/WS 호출의 Bearer 헤더 첨부.
- Android 프로액티브: `NotificationForwarderService`가 리스너 생존 중 `ScheduledExecutorService`로 `/api/proactive/alerts`를 시작 5초·이후 60초 간격 폴링(중복 실행 가드, 커서·최대 100개 seen-id 영속, Bearer 헤더, 8초 타임아웃, 비-2xx·네트워크 오류 조용히 처리). `DecisionNotifier`에 자동 반영 되돌리기 알림·프로액티브 채널 추가, `NotificationActionReceiver`가 `ACTION_UNDO` → `POST /api/decisions/{id}/undo` 처리, 인입 응답의 자동 반영 경로도 undo 알림 게시.
- 테스트 인프라: `pytest.ini`, `requirements-dev.txt`, `tests/conftest.py` 격리 픽스처, 23개 테스트 파일 **195 passed, 0 failed**(`test_places.py` 13개 장소 검증·`test_decision_model.py` 13개 판단 모델 검증 포함). 시나리오 01–05 + SSE는 `scripts/run_scenarios.py`(mock) 전부 통과.

잔여:

- [ ] Android Kotlin 컴파일·실기기 런타임 검증(Gradle/kotlinc 미설치로 미실행; `LocationTrackerService`·`LocationBootReceiver`·권한 다이얼로그·부팅 복구 포함), 릴리스 빌드 서명·배포 파이프라인과 WebView 로그인 실패 UX 점검.
- [ ] 플러그인 토글·Android 토큰 동기화·프로액티브 폴링·백그라운드 위치 E2E는 아직 자동 테스트 없음.
- [ ] 웹 준수 배지·배너를 실제 브라우저에서 시각·반응형 검증(`node --check`만 완료).
- [ ] 준수 임계값(도착 250m·신선도 30분)과 mock 추정 ETA의 현장 보정.
- [ ] 백그라운드 위치의 Play Store 선언·공개, Android 11+ "항상 허용" 온보딩, 제조사 배터리 최적화 예외 처리 점검.
- [ ] 프로액티브 전달은 60초 폴링 — FCM 푸시 전환 검토.
- [ ] 답장 자동 전송은 비활성(초안·인라인 답장·공유 시트까지만).
- [ ] `backend/main.py`에서 자동화/프로액티브/플러그인/공유/음성 라우트를 `backend/routers/` 등으로 분리(동작 변경 없이).
- [ ] `frontend/app.js`에서 플러그인/설정/채팅 뷰 분리.
- [ ] `.env.example`에 `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `OPEN_GATEWAY_API_KEY`, `LOCAL_STT_URL` 등 실제로 읽는 변수 반영 여부 정리.

Exit criteria:

- 백엔드 테스트 100개 전부 통과(현재 충족).
- `AUTH_REQUIRED=true` 환경에서 게스트 경로가 의도대로 401 처리되고, 로그인 사용자 데이터가 `users/<uid>/`에만 쓰인다.
- `auto_apply=true`여도 HARD 약속 변경·장소/제목/날짜 변경·취소는 자동 반영되지 않는다는 정책 테스트가 존재한다.
- 준수 엔진이 SOFT 지각은 자동 조정·HARD는 시각 유지, 스테일 위치(`STALE_LOCATION`)에서는 조치 보류, 신선한 위치가 먼 종료 일정은 `HOLD`로 처리한다는 테스트가 존재한다.
- 모든 자동 반영이 `AUTO_APPLIED` 알림·undo로 이어지고, Android 하드닝·프로액티브 폴링·백그라운드 위치 변경이 Gradle 환경에서 컴파일되어 실기기에서 로그인·토큰 동기화·알림 인입·되돌리기·백그라운드 위치 업로드/부팅 복구가 확인된다.

### Phase 1 — 코어 루프 신뢰도 (4~6주)

목표: "제안이 맞고, 조용해야 할 때 조용하다"를 수치로 증명.

- 알림 판단 품질: 시나리오 확장(장소 변경·시간 변경·취소·단톡방 노이즈·중복) 20~30개로 확대, 오탐/누락 측정.
- 지연 시간: 알림 인입→알림 표시 p50/p95 목표 설정(예: p50 < 4초, p95 < 10초, `HOOK_AGENT_TIMEOUT_SECONDS` 이내 폴백).
- 결정론 엔진 강화: 경로 실패 시 폴백 명시, 캐시 TTL, 재시도 정책, 동일 입력 재현 테스트.
- 위치 품질: 15초/10m 수집·25m/30초 업로드 스로틀·앵커 기반 150m/600초 라벨 재사용의 정확도/배터리/역지오코딩 절감 측정.
- 일정 준수: 상태 전이(`AT_RISK`/`LATE`/`MISSED`/`STALE_LOCATION`) 정확도, 도착 반경·신선도 임계값 보정, SOFT 자동 조정 후 사용자 수정/되돌리기율, HARD 지연 경고 유용성 측정.
- 정책 가드 확장: 안전 자동 반영 범주별 단위 테스트 유지, 거절 사유 저장·재제안 편향 방지, 오자동 반영·되돌리기 품질 측정.
- 프로액티브 전달 신뢰성: 60초 폴링의 지연·중복·누락 측정, 파일럿 이후 FCM 전환 여부 결정.
- 구조 분리: `main.py` 라우트 모듈화, 공통 decision pipeline(`_ingest_single_notification` 주변) 단일화.
- 관측: decision별 latency·tool 호출·LLM 토큰·자동 반영 허용/보류 사유·프로액티브 전달 지연을 구조화 로그/추적에 통일.

Exit criteria:

- 확장 시나리오 셋에서 오탐률·누락률 기준 충족(목표치는 데이터 확보 후 확정).
- 인입→알림 지연 p50/p95 목표 달성, 폴백 경로 실패율 1% 미만.
- 준수 점검에서 스테일 위치·위치 미상 시 잘못된 자동 조정 0건, HARD 시각 자동 변경 0건.
- `main.py` 라우트가 도메인별 모듈로 분리되고 기존 API 계약 테스트 통과.

### Phase 2 — 파일럿 (소수 실사용자)

목표: 실제 알림 스트림에서 안정성·유용성 검증.

- 파일럿 5~10명(대학생 중심), 2~4주, 동의 기반.
- Android 실기기 배포(디버그가 아닌 릴리스 서명, HTTPS 서버), 알림 접근·위치 권한 온보딩 정리.
- 알림 원문 보관 최소화(예: 처리 후 민감정보 마스킹/만료), LLM 전송 전 마스킹 규칙.
- 승인률·거절률·되돌리기율·무시율·오자동 반영률·프로액티브 알림 지연·준수 자동 조정 수용률·오판정률·LLM 비용 측정.
- 백그라운드 실시간 위치의 배터리 소모·권한 거부율·Play 정책 영향을 측정하고 기본 on 정책과 배터리 최적화 대응을 확정.
- 답장 자동 전송은 파일럿에서 수요·리스크를 검증한 뒤에만 도입 검토.
- 플러그인은 `campus-timetable`, `bus-eta`, `late-shield` 등 코어 인접 3~4개만 기본 활성 후보로 검증.

Exit criteria:

- 파일럿 참가자 주당 활성 사용 유지, 승인된 제안의 되돌리기율 < 5%.
- 치명적 오작동(무단 일정 변경, 민감정보 노출) 0건.
- 운영 비용(LLM+지도) 사용자당 월 상한 내.

### Phase 3 — 확장

목표: 개인화·자동화 범위를 넓히되 정책 가드 유지.

- 학습형 개인화: 프로필 A/B를 넘어 사용자 이력 기반 버퍼·이동수단 제안(단, 결정론 계산은 유지).
- Android 백그라운드 신뢰성(제조사 배터리 최적화 대응, 위치 서비스 복구율 개선), 알림 액션 커스터마이징.
- 실험실 기능의 정식 승격 여부 결정: `phone-agent`는 Play 정책·수요 검증 후, `call-recorder`는 법률 검토 후에만.
- 선택적 동기화(백업/멀티기기) 도입 검토. 기본은 로컬/서버 격리 유지.
- 플러그인 SDK/격리 정책: 서드파티 확장은 권한·데이터 범위 선언 후에만.

Exit criteria:

- 개인화 제안이 파일럿 대비 승인률·체감 유용성 개선.
- 실험실 기능은 정책·법률 체크리스트 통과 항목만 승격.
- 운영 장애 대응 런북과 롤백 절차 문서화.

## 4. 기술 아키텍처 방향

### 4.1 모듈화

- `backend/main.py`는 앱 생성·미들웨어·lifespan만 남기고 도메인 라우터로 분리: `auth`, `schedule`, `routing`, `decisions`, `plugins`, `automation`, `share`, `voice`, `phone_agent`, `logs`.
- `frontend/app.js`는 상태 스토어·API 클라이언트·뷰 렌더러·준수 배지/배너·네이티브 브리지·플러그인 뷰로 분리. 빌드 도구 도입은 선택이지만, 최소한 파일 분리와 명시적 의존 방향을 둔다.
- 사용자 데이터 파일(`voice_profile.json`, `plugin_configs.json` 등)은 가능하면 SQLite 테이블로 이관하거나, 파일 유지 시 스키마·경로 규칙을 한 모듈로 집중.

### 4.2 단일 결정 파이프라인

- 알림 인입·훅·시나리오·백그라운드 틱·프로액티브 조회가 모두 같은 판단 파이프라인을 통과하도록 통합: 정규화 → 중복/노이즈 필터 → 결정론 약속 추출(`appointment_nlu.py`)/LLM·폴백 판단 → 결정론 검증(경로·준수 `adherence.py`) → 정책 가드 → 저장/브로드캐스트.
- 준수 점검은 읽기 전용 `GET /api/adherence`와 훅(`time.adherence_check`·`location.updated`·`time.departure_window`·`time.event_ended`)이 같은 `adherence.py` 판정을 공유한다. 체크포인트 이벤트는 디듀프되고, 재계획 결과가 기존 시간표와 같으면 `NO_CHANGE`로 끝내 중복 알림을 막는다.
- 자동 반영 판단은 파이프라인 내 단일 지점에서만 수행한다. 현재 `backend/policy.py`를 그 기준으로 삼고, 우회 경로가 생기지 않게 테스트로 고정.
- 프로액티브 알림(`/api/proactive/alerts`)은 별도 알림 생성 로직을 만들지 않고 백그라운드 틱·훅 사이클·저장된 결정/tick 결과를 단일 응답으로 합쳐 dedupe한다. kind와 커서 계약을 유지한다.

### 4.3 결정론 정책 가드

- `evaluate_auto_apply()` 허용 범주: ▲ TRAVEL 전용 변경 ▲ `time.event_ended`의 상태-only `COMPLETED` 변경 ▲ `location.updated`/`time.departure_window`/`time.adherence_check`에서 비-TRAVEL 변경이 모두 SOFT이고 `start_time`/`end_time`/`status`만 변경 ▲ `notification.received`에서 신뢰도 ≥0.9 SOFT 새 약속 추가(기존 비-TRAVEL 변경·삭제 없음, title/location/start/end 필수). 그 외 HARD·장소·제목·날짜·flexibility 변경과 취소는 거부.
- 지각 대응에서는 HARD 일정 시각을 절대 자동 변경하지 않는다. SOFT만 ETA로 자동 조정(`DELAYED`)하고 HARD는 현재 위치 기준 이동 블록 재구성·지연 경고만 수행하며, 위치가 30분 경과(`STALE_LOCATION`)하면 어떤 자동 조정도 하지 않는다.
- 자동 반영은 `action_history` `APPROVED`와 `AUTO_APPLIED` 알림·undo로 감사 가능해야 하며, 되돌리기 실패·오자동 반영률을 모니터링한다.
- 거절/승인 이력이 자동 반영 허용 범위를 넓히지 못하게 한다. 정책 변경은 코드 리뷰+테스트 필수.
- 정책 거부 사유를 사용자에게 설명 가능한 문구로 매핑.

### 4.4 사용자별 SQLite + 마이그레이션

- 게스트 DB와 사용자 DB(`users/<uid>/pulseroute.db`)의 스키마 버전을 동일하게 관리. `SCHEMA_VERSION` 증가 시 additive 마이그레이션 원칙 유지.
- WAL·`busy_timeout`은 유지하되, 다중 프로세스 배포가 필요해지면 SQLite 한계를 인정하고 PostgreSQL 전환을 검토(현재는 단일 프로세스 전제).
- 인증 테이블(`users`, `user_sessions`)은 기준 DB에 두고, 사용자 데이터와 분리 유지.

### 4.5 LLM 비용·지연

- 판단 모델(`backend/agent/decision_model.py`, `backend/agent/judgments.py`): `DECISION_API_KEY`·`DECISION_MODEL=sionic-ai/jev-omni`(폴백 `openai/gpt-6-luna`, 최저가 텍스트 전용 대안 `sionic-ai/decider-4b`)로 OpenGateway `/v1/decisions`를 호출한다. 응답은 문장이 아니라 `noul`(0~1 확률)·`choice`(선택지 확률)·`score`(순서형 기대값)이며, 호출 통계(호출·성공·오류·캐시·입력 토큰·지연)는 `/api/state`와 `/api/diagnostics.capabilities.decision_model_health`에 노출한다. 판단 모델이 꺼졌거나 실패하면 `None`을 반환해 기존 결정론 경로로 폴백한다.
- 판단 모델 적용면: 알림 프리체크(잡담·서비스·노이즈 조용히 넘김), 알림/채팅 새 약속 의도 게이트·부분 정보 HOLD, AM/PM 맥락 힌트(확률 임계값 이상만), 종료 일정 참석 여부(`HOLD`/완료), 자동 반영 위험 판정(안전·가역 확률이 임계값 이상일 때만 허용, `DANGEROUS` 거부), 대화방 관계 유형·개입 수준 추론. HARD 일정 변경·삭제·취소·필수값 누락은 모델이 허용해도 코드 불변식이 자동 반영을 막는다.

- 알림 판단은 최소 도구 집합(`NOTIFICATION_TOOLS` 6개) 유지, 훅도 `HOOK_TOOLS` 6개 유지.
- 타임아웃(LLM/에이전트/훅)과 결정론 폴백을 명시적 SLA로 관리.
- 동일 알림/이벤트 중복 호출 방지(현재 디듀프 키·해시 로직 강화), 짧은 캐시, 실패 시 재시도 횟수 제한.
- 토큰·비용·지연을 decision trace에 필드로 남겨 사용자별/기능별 집계 가능하게.
- 준수 판정·자동 재계획은 LLM 토큰 없이 결정론적으로 수행하고, 상태·ETA·지연 분·체크포인트·스테일 위치 여부를 추적/로그 필드로 남긴다.
- 결정론 약속 추출(`appointment_nlu.py`)로 단순 새 약속·상대 날짜·시간 표현의 LLM 호출을 줄이고, 모호한 경우만 LLM/`HOLD`로 넘긴다.

### 4.6 Android

- 네트워크: 매니페스트 `usesCleartextTraffic="false"` + 메인 `network_security_config.xml`로 릴리스 평문 차단. 디버그 빌드(`src/debug`)만 에뮬레이터·LAN 로컬 HTTP 허용. WebView `mixedContentMode`는 릴리스 `MIXED_CONTENT_NEVER_ALLOW`, `FLAG_DEBUGGABLE` 디버그만 허용.
- 격리: WebView는 `base_url`과 같은 scheme·host·port만 내부 로드, 다른 링크는 외부 브라우저로 전달, `PulseNative` 브리지도 신뢰 origin에서만 동작.
- 토큰: `onPageFinished`·`onResume`에서 `localStorage['haru_auth_token']`을 `SharedPreferences("pulseroute_collector")` `auth_token`으로 동기화. 알림 인입·승인/거절·위치·앱 로그·통화 업로드·헬스/상태·화면 제어 등 모든 네이티브 HTTP/WS 호출 지점이 토큰이 있으면 `Authorization: Bearer`를 첨부하고, 없으면 기존 게스트 동작을 유지한다. 다음 단계로 토큰 만료·로그아웃 시 네이티브 저장소 삭제 경로를 검증하고 온보딩 문구를 정리한다.
- 프로액티브: `NotificationForwarderService`가 알림 리스너 생존 중 `ScheduledExecutorService`로 `/api/proactive/alerts?run_tick=1&limit=20&since=<cursor>`를 시작 5초·이후 60초 간격 폴링한다. 단일 실행 가드, `since` 커서·최대 100개 seen-id 영속, Bearer 헤더, 연결·읽기 8초 타임아웃, 비-2xx·네트워크 오류 조용히 처리. FCM 푸시로의 전환은 파일럿 후 결정한다.
- 백그라운드 위치: `LocationTrackerService`가 `location` 타입 포그라운드 서비스로 상시 알림(채널 `pulseroute_location`, "하루가 위치를 확인하고 있어요")을 표시하며 플랫폼 `LocationManager`(FUSED 31+ / NETWORK / GPS)로 15초·10m 업데이트를 수신하고 `START_STICKY`·마지막 알려진 위치 즉시 전송을 사용한다. 업로드는 첫 수신·≥25m·≥30초 스로틀, Bearer 헤더, `{lat, lng, accuracy}`만 전송하고 HTTP 상태만 확인(클라이언트 라벨 캐시·응답 라벨 파싱 없음, 오류 무시). `LocationBootReceiver`가 `BOOT_COMPLETED` 시 `bg_location_enabled`(기본 true)·권한 확인 후 재시작한다. `MainActivity`는 resume 시 시작, Android 10+ 권한 프로세스당 1회 요청(11+ 설정 이동), 포그라운드 60초 틱은 서비스 미실행 시 폴백. `PulseNative`의 `isBackgroundLocationEnabled`/`setBackgroundLocationEnabled`와 웹 설정 토글로 on/off(비활성 시 서비스 중지·알림 취소).
- 위치 API: `POST /api/location`의 라벨 결정은 서버 지리 앵커(`label_lat`, `label_lng`, `label_at`) 기준이다. 명시적 비일반 라벨 우선(현재 좌표/시각 앵커), 아니면 이전 비일반 라벨+앵커를 앵커 거리 <150m·경과 <600초일 때 재사용하고, 첫 수신·≥150m·600초 경과·이전 라벨 일반값일 때만 역지오코딩 후 앵커를 갱신한다. 앵커 없는 레거시 레코드는 이전 비일반 라벨에 한해 이전 좌표/`updated_at`으로 폴백한다. `moved`(첫 수신·앵커 ≥150m·라벨 변경)를 응답에 포함하고 `location.updated` 훅·디듀프·브로드캐스트는 유지한다.
- 자동 반영 UX: `AUTO_APPLIED`는 프로액티브 채널의 "자동 반영됨 · 되돌리기 가능" 알림으로 표시하고 되돌리기 액션이 `ACTION_UNDO` → `POST /api/decisions/{id}/undo`를 호출한다. 알림 인입 응답 경로도 같은 undo 알림을 게시한다.
- 백그라운드 승인/거절·인라인 답장은 401/오프라인 시 사용자 피드백과 재시도 큐 정책 정의.
- 권한: 매니페스트가 알림·위치(`ACCESS_FINE_LOCATION`/`ACCESS_COARSE_LOCATION`/`ACCESS_BACKGROUND_LOCATION`)·`READ_PHONE_STATE`·`RECORD_AUDIO`·포그라운드 서비스(`LOCATION` 포함)·`RECEIVE_BOOT_COMPLETED`·`SYSTEM_ALERT_WINDOW`·미디어 읽기·`QUERY_ALL_PACKAGES`를 선언하지만 실험실 기능은 opt-in. 접근성 서비스는 사용자 시작 세션·중지 버튼·민감 화면 차단 정책을 유지한다.
- 검증: Gradle/kotlinc가 없는 환경에서는 매니페스트 XML 파싱·중괄호 균형·엔드포인트/인증/SharedPreferences 키 정적 확인과 `node --check frontend/app.js`만 수행했다. 프로액티브 폴링·undo 알림·백그라운드 위치를 포함한 릴리스/디버그 빌드와 실기기 동작은 CI 또는 로컬 Android SDK 환경에서 확인해야 한다.

### 4.7 관측 가능성

- `traces/*.json`과 `app_logs.jsonl`을 넘어, 결정 ID 기준 상관관계(알림 ID, decision ID, hook event ID, Android 로그)를 통일.
- 핵심 카운터: 인입 수, decision 유형 분포, 승인/거절/되돌리기, 자동 반영 시도/허용/보류, 자동 반영 후 되돌리기율, 프로액티브 알림 생성/전달/중복 제거, 위치 업로드 수/`moved` 비율/역지오코딩 절감률, 준수 상태 분포(`AT_RISK`/`LATE`/`MISSED`/`STALE_LOCATION`)·자동 재계획 수·`NO_CHANGE` 비율, LLM 실패/폴백, p50/p95 지연.
- 개인정보가 로그·추적에 남지 않도록 마스킹 유틸을 공통화.

## 5. 프라이버시 · 보안 · 정책

- **PIPA(개인정보 보호법)**: 알림 원문, 위치, 통화 전사, 기억 저장은 개인정보 처리에 해당할 수 있다. 수집 항목·목적·보관 기간·파기 방법을 앱/README에서 명시하고, 파일럿은 별도 동의를 받는다.
- **데이터 최소화**: 알림 원문은 판단·추적에 필요한 범위만 저장하고, 보관 기간을 정한다(예: 원문 N일 후 요약/삭제). 통화 전사·녹음은 사용자가 명시적으로 업로드/활성화한 경우에만 저장.
- **LLM 전송 마스킹**: 외부 LLM 호출 전 전화번호·계좌번호·주소 상세·민감 키워드를 마스킹하는 공통 계층을 둔다(현재는 원문 전달 경로가 있으므로 우선 과제).
- **인증/세션**: 운영은 `AUTH_REQUIRED=true`, `CORS_ORIGINS=https://...`, `HOOK_SHARED_SECRET` 설정을 기본으로 한다. 비밀번호는 PBKDF2 해시, 세션 토큰은 무작위이며 로그아웃 시 삭제.
- **Android 권한**: 알림 접근은 화이트리스트(메신저·문자·주요 DM 앱)로 제한. 백그라운드 위치는 사용자 opt-out 토글(기본 on), 상시 알림, Android 11+ "항상 허용" 권한 설명, Play Store 백그라운드 위치 선언·공개를 포함한다. 접근성 서비스(`phone-agent`)는 Play 정책상 "주요 기능이 접근성 요구"를 입증해야 하며, 민감 화면 차단·사용자 시작 세션을 유지한다. 통화 녹음(`call-recorder`)은 상대방 동의·지역법(통신비밀보호법)·Play 정책 제약이 크므로 정식 기능 승격 전 법률 검토와 스토어 정책 확인이 필수다.
- **실험실 격리**: 실험실 플러그인은 설치 경고를 거쳐야 하고, 기본 비활성·opt-in. 데이터 저장 범위와 위험을 플러그인 상세에 표시.
- **배포 보안**: HTTPS 필수, Nginx 프록시, 릴리스 평문 차단. `*` CORS는 자격 증명 없이만 허용되므로 운영에서 사용하지 않는다.

## 6. UX 방향

- **조용함을 시각화**: 침묵한 알림도 "확인함/무시됨"의 짧은 흔적만 남기고, 사용자를 방해하지 않는다.
- **한 화면에서 결정**: 제안 카드에 변경 전후, 이동 시간 변화, 답장 초안, 승인/거절/되돌리기를 한 곳에. 거절 시 이유 입력을 선택적으로 받되 강제하지 않는다.
- **안전 자동 반영 + 1탭 되돌리기**: 설정 토글은 기본 체크이며 "안전한 변경 자동 반영"(이동 블록·유연 일정·새 약속 자동, 중요 일정 변경·취소는 승인) 문구로 범위를 명시한다. 끄면 모든 변경이 승인 대기로 가고, 켜져 있어도 HARD·장소·제목·날짜 변경·취소는 승인을 요구한다. 자동 반영 알림에 되돌리기 액션을 제공한다.
- **로그인/게스트 상태 명확화**: 부팅 401 시 로그인 탭으로 이동하고, 로그인 후 보고 있던 화면을 잃지 않게 상태를 재로드. Android에서 로그인 필요 시 웹뷰 로그인 유도.
- **플러그인 피로 감소**: 카탈로그 12개 유지, 추천은 코어 루프에 실제 도움이 되는 2~3개만. 실험실은 명확한 배지와 경고.
- **실패 상태 구분**: 서버 연결 실패, 인증 만료, 권한 부족, 외부 지도 실패를 구분해 다음 행동을 제시.
- **백그라운드 위치 투명성**: 설정 토글과 상시 알림으로 추적 상태를 드러내고, 권한 거부·"항상 허용" 미선택 시 조용히 폴백(전경 갱신)하되 필요한 설정 경로를 안내한다.
- **준수 상태 가시화**: 시간표 카드에 `AT_RISK`("지각 위험 · N분")·`LATE`("지각 중 · N분")·`MISSED`("미참석 확인 필요") 배지를 붙이고, 화면 상단에는 가장 급한 항목(`MISSED` > `LATE` > `AT_RISK`)만 닫기 가능한 배너로 보여준다. 같은 메시지/상태면 재표시하지 않고 상태가 바뀌면 다시 노출한다.

## 7. 지표

| 지표 | 정의 | 수집 방법 | 목표(파일럿 기준) |
|---|---|---|---|
| 오탐률 | `SILENT`/`NO_CHANGE`여야 할 알림을 `ACTION_PROPOSED`로 판단한 비율 | 시나리오 셋 + 사용자 피드백 | 확장 셋에서 < 5% |
| 누락률 | `ACTION_PROPOSED`여야 할 알림을 놓친 비율 | 시나리오 셋 | < 10% |
| 승인율 | `ACTION_PROPOSED` 중 승인된 비율 | `decisions`/`action_history` | 기준선 측정 후 ≥ 60% 목표 |
| 되돌리기율 | 승인·자동 반영 후 undo된 비율 | `action_history` | < 5% |
| 오자동 반영률 | 자동 반영 중 사용자가 되돌리거나 정책 위반으로 판명된 비율 | `action_history`·`AUTO_APPLIED`·정책 테스트 | < 2% |
| 자동 반영 보류율 | `auto_apply` 시도 중 정책 거부 비율 | `auto_apply_denied_reason` | 사유 분포 모니터링 |
| 알림 지연 | 인입→Android 알림 표시 p50/p95 | trace·앱 로그 | p50 < 4s, p95 < 10s |
| 프로액티브 전달 지연 | 서버 이벤트 생성→Android 프로액티브 알림 표시 p50/p95 | trace·앱 로그 | 폴링 주기 내(≤ 60s, FCM 전환 시 재설정) |
| 백그라운드 위치 수신 | 서비스 구동 중 위치 업로드 성공률·업로드 간격·`moved` 비율·역지오코딩 절감률 | `app_logs.jsonl`·서버 위치 저장/훅 | 업로드 성공 ≥ 95%, 불필요 역지오코딩 최소화 |
| 준수 판정 정확도 | `AT_RISK`/`LATE`/`MISSED` 판정 중 실제 지각·미참석이었던 비율 및 오판정률 | 준수 판정 로그·사용자 피드백·훅 이력 | 파일럿에서 보정, 오판정 < 10% 목표 |
| 스테일 위치 비율 | 준수 점검 시 위치 나이 > 30분으로 `STALE_LOCATION` 처리된 비율 | `adherence` 판정·위치 `updated_at` | 낮을수록 좋음, 자동 조정 0건 유지 |
| 자동 재계획 수용도 | SOFT 자동 지연·이동 재구성 후 사용자 수정·되돌리기 비율 | `action_history`·`decisions` | 되돌리기 < 5% |
| LLM 폴백률 | LLM 실패/타임아웃으로 결정론 폴백한 비율 | trace | < 5% |
| 사용자당 LLM 비용 | 월간 토큰/비용 | LLM 응답 메타·로깅 | 상한 내 |
| 주간 활성 유지 | 파일럿 참가자 중 주 3일 이상 이벤트 수신 비율 | 이벤트 로그 | 파일럿 종료 시 ≥ 50% |

## 8. 즉시 실행 체크리스트

- [x] Android 하드닝 완료 사항을 README 7장·10.6절, 본 문서 0장·4.6절에 반영.
- [x] 정책·인증·DB 마이그레이션·모호성·프로액티브·약속 추출·위치·준수·네이버 지도 장소 검증 테스트 반영, 최종 테스트 수(182 passed, 22개 파일) 갱신.
- [x] 안전 자동 반영 기본 on·정책 범주·`AUTO_APPLIED` undo 흐름을 README·DIRECTION에 반영.
- [x] 프로액티브 알림 엔드포인트·Android 폴링·저녁 리뷰·결정론 약속 추출을 문서화.
- [x] 백그라운드 실시간 위치(`LocationTrackerService`·`LocationBootReceiver`·설정 토글), `/api/location` 서버 앵커 기반 라벨 재사용/`moved`, `test_location.py` 8개를 반영.
- [x] 일정 준수·자동 재계획(`adherence.py`, `time.adherence_check`, `/api/adherence`, SOFT/HARD 분기, `time.event_ended` HOLD, 프론트 배지/배너)과 `test_adherence.py` 20개(182 passed)를 README·DIRECTION에 반영.
- [ ] 웹 준수 UI(배지·배너)를 실제 브라우저에서 시각 검증하고 임계값(250m·30분)을 현장 데이터로 보정.
- [ ] Gradle/kotlinc 환경에서 Android 릴리스·디버그 빌드 컴파일 및 실기기 알림 인입·토큰 동기화·프로액티브 폴링·되돌리기·백그라운드 위치/부팅 복구 검증.
- [ ] `backend/main.py` 라우트 모듈 분리 계획 작성(라우트 목록·의존성 기준).
- [ ] `AUTH_REQUIRED=true` 통합 테스트(공개 경로 200, 비공개 401, 로그인 후 사용자 DB 분리, 훅 시크릿) 보강.
- [ ] LLM 호출 전 마스킹 유틸 설계 및 적용 지점 목록화.
- [ ] 운영 `.env` 템플릿(`.env.example` 또는 별도 예시)에 인증·Google·STT 관련 변수 정리.
- [ ] Android WebView 로그인→토큰 동기화 온보딩 문구와 로그아웃 시 네이티브 토큰 삭제 확인.
- [ ] 프로액티브 전달 FCM 전환 여부 결정, 백그라운드 위치 Play 선언·공개·배터리 최적화 대응 완료.
- [ ] 플러그인 JSON 설정을 SQLite로 이관할지 결정(유지 시 백업·경로 규칙 문서화).
- [ ] 파일럿 동의서·개인정보 처리 고지 초안 작성.

## 9. 의사결정 트레이드오프

| 결정 | 선택지 | 권장 | 이유 |
|---|---|---|---|
| 기본 인증 모드 | 게스트 허용 vs 기본 인증 필수 | **개발 기본 false, 운영 true** | 로컬 데모 편의 유지, 운영은 사용자 DB 분리·접근 통제 필수 |
| 자동 반영 범위 | 전체 허용 vs 안전 범주 자동 + 중요 변경 승인 vs 완전 수동 | **안전·가역 범주 자동 반영(기본 on) + HARD/장소/취소 승인 + 되돌리기** | 승인 피로를 줄이되 비가역·중요 변경 리스크는 승인과 undo로 통제 |
| 프로액티브 전달 | 60초 폴링 vs FCM 푸시 | **파일럿까지 폴링 유지, 이후 FCM 전환 검토** | 현재 구현 단순·서버 푸시 인프라 불필요, 배터리·지연 한계는 측정 후 결정 |
| 답장 자동 전송 | 자동 전송 vs 초안·공유만 | **초안·인라인 답장·공유 시트 유지** | 오발송 리스크·메신저 정책·사용자 확인 원칙 |
| 백그라운드 위치 | 앱 열림 시만 vs 포그라운드 서비스 상시 수집(기본 on·opt-out) | **포그라운드 서비스 상시 수집 유지, 15초/10m·업로드 스로틀·부팅 복구·설정 토글** | 출발 알림·동선 품질 확보. Play 선언·"항상 허용" 권한·배터리 최적화·PIPA 고지는 파일럿 전 필수 |
| 위치 라벨 역지오코딩 | 매 업로드마다 조회 vs 서버 지리 앵커(150m·600초) 기반 캐시 | **첫 수신·앵커에서 ≥150m·600초 경과·일반 라벨일 때만 조회(구현됨)** | 비용·지연 절감, 근거리 이동에서 라벨 안정성 유지, Android는 좌표만 전송 |
| 일정 준수 판단 | LLM 판단 vs 결정론 `adherence.py` | **결정론 엔진 + 임계값 설정화(구현됨)** | ETA·거리·신선도는 수치 계산, LLM은 문장/예외 판단만. `test_adherence.py` 20개로 고정 |
| 지각 대응 | 모든 일정 승인 대기 vs SOFT 자동 지연 + HARD 고정 | **SOFT 자동 지연·이동 재구성, HARD 시각 유지·지연 경고(구현됨)** | 승인 피로 감소와 약속 시각 보호의 균형, HARD 자동 변경 금지 |
| 스테일 위치 처리 | 마지막 위치로 계속 재계획 vs 30분 초과 시 보류 | **30분 초과 시 `STALE_LOCATION`으로 자동 조정 보류(구현됨)** | 오래된 위치 기반 오조정 방지, 위치 수집 실패 시 조용한 안전 |
| DB 전략 | SQLite 유지 vs PostgreSQL 전환 | **당분간 SQLite 유지** | 단일 프로세스·개인 사용자 규모에 충분, 운영 이전 시 재검토 |
| 플러그인 수 | 확장 vs 12개 동결 | **동결, 코어 인접만 품질 투자** | 표면 확대가 신뢰도·테스트 부담을 키움 |
| 실험실 기능 | 즉시 정식화 vs 격리 유지 | **격리 유지, 정책·법률 통과 후 승격** | 접근성·통화 녹음은 Play 정책·법적 리스크 큼 |
| LLM 호출 | 모두 live vs 결정론 우선 | **결정론 계산 + LLM 판단/문장, 실패 시 폴백** | 비용·지연·환각 리스크 관리 |
| 데이터 저장 | 원문 영구 보관 vs 최소 보관 | **목적별 최소 보관 + 마스킹** | PIPA·유출 리스크 최소화 |
| 프론트 구조 | 단일 파일 유지 vs 모듈 분리 | **모듈 분리(빌드 도구는 선택)** | 5,943줄 단일 파일 유지보수 한계 |
| Android 인증 | 별도 로그인 UI vs WebView 로그인 동기화 | **현재 WebView 동기화 유지, 실패 UX 보완** | 중복 인증 구현 회피, 이미 토큰 동기화 구현됨 |

## 10. 2026-12-17 실행 업데이트 — A·B·E·C 병행

사용자 결정에 따라 코어 집중(A), 도메인 확장(B), 팀 협업(E), 에이전트 팩 플랫폼(C)을 함께 구현했다. 프론트엔드 디자인·구현은 AGY(Gemini 4 Hydrogen Medium)가 전담한다.

- **A 관측·신뢰도**: `GET /api/metrics`가 제안 승인율·개입 억제 수·자동 반영 되돌리기율·훅 상태/재시도/지연 p95·미확인 알림을 집계한다. `tests/test_agent_core.py`(트리거·재시도·리더 리스·피드백 억제)와 `tests/test_platform_features.py`가 회귀 기준선을 확장했다(131 passed).
- **B 도메인 확장**: `backend/calendar_sync.py`의 UID 기반 `.ics` 양방향 동기화(`/api/calendar/import`, `/api/calendar/export.ics`, 기존 gcal 플러그인 통합), `backend/external_signals.py`의 날씨(Open-Meteo)·교통 지연 감지와 `POST /api/signals/refresh`, `backend/push.py`의 기기 토큰 등록·HTTP 릴레이 추상화(`/api/push/*`).
- **E 팀 협업**: `backend/teams.py` + `/api/teams/*`. 초대 코드 팀, 로그인 사용자 전용, 제목을 노출하지 않는 공통 빈 시간 계산, 충돌 검사(409) 후 확정 시 멤버별 사용자 DB에 일정 기록·`TEAM_UPDATE` 알림 생성.
- **C 에이전트 팩**: `backend/agent_core/packs.py`의 선언형 팩 레지스트리(`schedule-core`, `expense-split`, `weather-watch`, `transit-watch`, `team-coordination`), `register_pack()` 확장점, `/api/agent-packs/*`·`/api/agent-alerts/*`. 파이프라인은 팩이 가로챈 이벤트를 LLM 없이 결정론 처리하고, 나머지는 기존 코어 훅 에이전트로 폴백한다.
- **스키마**: `SCHEMA_VERSION=4`, 신규 테이블 `agent_alerts`, `push_tokens`, `teams`, `team_members`, `team_proposals`, `chat_messages.thought`.
- **남은 것**: 프론트엔드 디자인/구현(AGY), Android FCM 토큰 등록·실기기 검증, 외부 캘린더 OAuth(현재는 ICS 구독), 팀 권한 세분화(현재 owner/member), 파일럿 지표 수집 기간 확보.

## 11. 2026-12-18 실행 업데이트 — 운영·성능 하드닝

원격 실사용 로그 83,839줄·요청 30,084건과 Android 앱 로그 347건·원격 SQLite 30.5MB를 분석해 발견한 문제를 코드에 반영했다.

- **ORB·정적 자산**: Three.js r170 CDN 404(실기기 ORB 62회 실패)를 `/static/vendor/three.min.js` 자체 호스팅(r149)으로 교체하고, `favicon.svg`·`/favicon.ico`를 추가했다.
- **프론트 오류·SSE**: 미정의 `closePluginDetail()` 호출 제거, SSE를 `fetch` + `Authorization: Bearer` 스트림으로 전환(토큰 URL 노출 제거), `visibilitychange`에서 숨김 시 연결 종료·복귀 시 재연결, 1s→30s 지수 백오프, 서버 토큰 쿼리 로그 마스킹 필터 추가.
- **Android**: `pushSafeAreaToWeb` null 가드, 서브리소스 WebView 오류 로그 제외·URL 토큰 마스킹, 권한 요청 in-flight/5초 쿨다운, `AppLogReporter` 60초 중복 억제·토큰 마스킹·스택 앞뒤 보존, `PhoneAgentActivity` 생성 실패 안전 처리, 프로액티브 폴링 `client=android&app_version=1.1.0` 하트비트, 통화 전사 비동기 job 폴링. 버전 1.1.0(versionCode 2), `:app:compileDebugKotlin`·`:app:assembleDebug` 성공.
- **알림 비용 절감**: 미디어/이모티콘·초단문 노이즈와 60초 동일 중복을 LLM 없이 SILENT 처리, 같은 방 3분 내 중복 HOLD 억제. `SILENT`/`NO_CHANGE`의 대용량 tool/block 스냅샷 저장 생략·기존 행 슬림화, 해당 트레이스 기본 생략, 14일 보존·트레이스 최대 500개 유지보수를 기동·시간별 실행.
- **성능·운영**: `/api/route` 30초 캐시·빈 일정 200 응답(프론트도 일정 없으면 호출 생략), `/api/background/tick` 5초 코얼레싱(`force=true` 우회), `/api/app-logs` 1MB×3 회전, `/api/version`·`/api/diagnostics`·`/api/health/ready` 신설, Dockerfile HEALTHCHECK, 자동화 성공 시 `last_error` 초기화·`last_success_at` 기록, LLM `LLM_MAX_RETRIES=1`.
- **채팅 근거·생각**: 근거가 있는 채팅 응답은 전사 채팅과 같은 말풍선 스타일의 `근거 대화` 카드에 저장된 실제 대화(사용자·하루 채팅, 같은 방 알림·대화 원문, 통화 전사)를 시간순 `실제 대화 N턴`으로 그대로 표시하고, 그 아래 `하루의 생각`을 붙인다. live 에이전트 도구 호출도 수집하며 `THOUGHT:` 줄은 본문에서 분리해 `chat_messages.thought`에 저장한다.
- **통화 전사**: `/api/plugins/call/upload`가 즉시 `job_id`를 반환하고 백그라운드 스레드에서 로컬 STT(900초 타임아웃)·클라우드 폴백(120초)을 수행한다. `/api/plugins/call/jobs/{id}` 폴링을 프런트·Android가 공통 사용한다.
- **검증**: `pytest -q` 182 passed(22개 파일), `node --check`, `compileall`, 헤드리스 Chromium에서 ORB canvas/진단 UI/SSE 위치 갱신/근거 대화 카드·네이버 지도 실제 장소 검증 확인, 원격 컨테이너 재배포.
