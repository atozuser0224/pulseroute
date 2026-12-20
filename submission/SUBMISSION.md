# PulseRoute (하루 · Haru) — 최종 제출 문서

> **2026 LangChain Personal Agent Hackathon**
> 알림 기반 실시간 동적 시간표·동선 퍼스널 에이전트

---

## 1. 한 줄 소개

**PulseRoute(하루)**는 카카오톡·문자 알림을 읽어 약속의 변경·새 약속을 감지하고, 대중교통·택시·도보 이동 시간과 기존 일정 충돌을 결정론적으로 계산한 뒤 **필요한 순간에만** 일정 변경을 제안하거나 안전하고 되돌릴 수 있는 변경을 자동 반영하는 개인 일정·동선 에이전트입니다.

---

## 2. 해결하려는 문제

- 친구나 팀원에게서 *"7시 약속 천안역 말고 종합터미널로 바꾸자"* 같은 알림이 오면, 기존 캘린더는 이를 이해하지 못하고 사용자가 직접 이동 시간 계산·일정 수정·후속 일정 조율·답장까지 모두 해야 합니다.
- 반대로 범용 챗봇은 사용자가 매번 현재 시간표와 상황을 설명해야 하며, 단톡방 빈말이나 중복 확인에도 불필요하게 개입하면 알림 피로가 커집니다.

**PulseRoute(하루)**는 *"내가 매번 묻지 않아도 무엇을 해야 하는지 알아차리고, 실제로 도움이 되는 다음 단계까지 준비"*하면서도, 다음 3대 원칙으로 안전하게 동작합니다.

| 원칙 | 내용 | 구현 |
|---|---|---|
| **Silence by Default** | 무관한 단톡방 빈말·중복 확인에는 개입하지 않는다. | `SILENT` · `NO_CHANGE` · `HOLD` 결정으로 조용히 기록 |
| **Deterministic Math** | 시간·거리·이동·충돌·지각 계산을 LLM에 맡기지 않는다. | `backend/routing.py`, `backend/scheduler.py`, `backend/adherence.py` |
| **Human-in-the-Loop** | 중요 일정(HARD)·장소 변경·취소는 반드시 사용자 승인 후 반영한다. | diff 미리보기 모달(`확정하기`)·되돌리기(`undo`)·거절 사유 학습 |

---

## 3. 핵심 아키텍처

1. **판단 계층 (OpenGateway Decisions API · `sionic-ai/jev-omni`)**: 알림이 실제 일정 변경인지, 소음인지, 정보 부족인지 확률·선택·점수로 1차 판별합니다.
2. **추론·대화 계층 (LangChain Deep Agents · `deepseek/deepseek-v4.1-flash-eco`)**: 도구 호출(`get_current_schedule`, `calculate_naver_route`, `simulate_reschedule`, `get_action_history`, `get_conversation_history` 등)로 변경안과 답장 초안을 생성합니다.
3. **결정론적 안전 불변식**: 날짜·장소 검증(네이버 지도 실제 장소만 허용), 경로 산술, HARD 일정 보호, 정책 기반 자동 반영(`backend/policy.py`), 방별 대화 기억/RAG(`backend/room_memory.py`).
4. **실시간 동기화 & 플랫폼**: FastAPI + SSE(`/api/events`), PWA 웹 UI, Android 알림 수집기(`android-collector/`).

---

## 4. 제출 증거 및 데모 영상

| 항목 | 파일 | 설명 |
|---|---|---|
| **소스 코드 저장소** | https://github.com/atozuser0224/pulseroute | 공개 저장소 (`master`, 개인정보·시크릿 제외) |
| **실제 작동 데모 영상** | [`submission/pulseroute_final_demo.mp4`](pulseroute_final_demo.mp4) | 100% 가상 데이터(`김민준`)·순수 실제 앱 화면(자막/가짜 배너 없음). AI 대기 시간만 컷 편집. `SILENT` → `NO_CHANGE` → `ACTION_PROPOSED`(diff 모달 `확정하기`) → 내일 새 약속 자동 추가 → `HOLD` 근거대화/답장초안 → 직접 채팅 질의 답변 → 경로·플러그인·설정 탭. |
| **합성 시나리오 trace 6건** | [`submission/evidence/`](evidence/README.md) | `ACTION_PROPOSED` 승인, `SILENT`, `NO_CHANGE`, `HOLD`, 거절(`REJECTED`) → 프로필 B 재제안 trace 원문 |
| **브라우저 시뮬레이션 보고서** | [`docs/SIMULATION_REPORT_2026-12-20.md`](../docs/SIMULATION_REPORT_2026-12-20.md) | 20개 사용자 시나리오 · 스크린샷 29장 |

---

## 5. 핵심 5개 시나리오 결과

| # | 시나리오 | 입력 알림 예시 | 결정 | 동작 |
|---|---|---|---|---|
| 01 | 장소 변경 + 동선 재계산 | 민수: "7시 저녁 약속 천안역 말고 신부동 터미널로 바꿀 수 있어?" | `ACTION_PROPOSED` | 이동 시간 재계산 + 변경 전후 diff 모달 + 답장 초안, 승인 후 반영 |
| 02 | 단톡방 빈말·타인 대화 | 지훈: "언제 밥 한번 먹자 ㅋㅋ 영수야 너 내일 6시 강남이지?" | `SILENT` | 사용자 무관 대화로 개입 없음, 시간표 불변 |
| 03 | 중복 확인 알림 | 민수: "오늘 7시에 천안역 저녁 약속 잊지 않았지?" | `NO_CHANGE` | 이미 확정된 일정으로 변경 없음 |
| 04 | 정보 부족 보류 | 수진: "내일 저녁에 시간 돼? 잠깐 보자" | `HOLD` | 임의 등록 대신 근거 대화 + 확인 질문 답장 초안 제공 |
| 05 | 거절 이력 반영 | 1차 거절 사유 기록 → 재확인 알림 | `REJECTED` → `ACTION_PROPOSED` | 거절 사유·선호(프로필 B) 반영 재제안 |

---

## 6. 검증 결과

- **단위·회귀 테스트**: `.\.venv\Scripts\python.exe -m pytest -q` → **221 passed**
- **장소·경로 테스트**: `tests/test_places.py`, `tests/test_routing.py` → **17 passed**
- **실전 라이브 E2E** (격리 DB, `AGENT_MODE=auto`, `DECISION_MODEL=sionic-ai/jev-omni`, `ROUTING_MODE=auto`): **16 / 16 PASS**
  - 실전 테스트로 발견·수정한 버그:
    - `backend/agent/appointment_nlu.py`: 한국어 일반 어구(`바로`, `알려주시면`) 장소 오탐 수정
    - `backend/agent/deep_agent.py`: 장소 확인 질문 문장 미확인 안내 덮어쓰기 방지
    - `backend/routing.py`: `"천안종합터미널"` → 본 터미널(`천안시외버스터미널`) 우선 선택(주차장/부속 시설 감점)

---

## 7. 로컬 실행 방법

```powershell
uv venv --python 3.11 .venv
.\.venv\Scripts\Activate.ps1
uv pip install -r requirements.txt
Copy-Item .env.example .env
uvicorn backend.main:app --host 0.0.0.0 --port 8000
```

- API 키 없이도 `AGENT_MODE=mock`, `ROUTING_MODE=mock` 폴백으로 5개 핵심 시나리오를 완전 오프라인 재현할 수 있습니다.
- OpenGateway 키 및 NCP 지도 키를 `.env`에 넣으면 라이브 AI 판단·실제 네이버 지도/경로로 동작합니다.

---

## 8. 제출 전 확인 체크리스트

- [x] 개인정보·로컬 운영 DB(`pulseroute.db`, `users/`, `chat_rooms/`, `traces/*.json`, `app_logs.jsonl` 등) 삭제 및 `.gitignore` 차단 완료
- [x] 원격 서버(`oracle-hermes`) 최신 코드 배포 및 `healthy` 확인
- [x] 최종 데모 영상(`submission/pulseroute_final_demo.mp4`) 및 제출 문서(`submission/SUBMISSION.md`) 생성
- [ ] AIFactory 제출 페이지 + Luma 등록 확인 및 GitHub 저장소 업로드(필요 시)
- [ ] 네이버 클라우드 플랫폼(NCP) 콘솔 Web 서비스 URL에 시연/배포 도메인 등록 확인 (지도 타일 표시용)
