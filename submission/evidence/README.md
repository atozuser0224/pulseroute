# 실행 기록 (evidence)

`data/scenarios.json`의 합성 시나리오로 뽑아 둔 trace 6개입니다. 실제 카카오톡 알림이 들어 있던 로컬 `traces/` 파일은 개인정보 때문에 제출물에서 뺐습니다.

## 실행 조건

- 에이전트 모드: `AGENT_MODE=auto` (Deep Agents live 호출, `metadata.runner == "deepagents_live"`)
- 경로 계산: `ROUTING_MODE=mock` (API 키 없이 재현되는 천안 로컬 테이블)
- DB: 시드 초기화 후 시나리오별 독립 실행 (`data/profiles.json`, `data/initial_schedule.json`)
- 기준일: 2026-12-15 (시드 일정은 실행일 기준으로 자동 이동)
- 참고: 이 6건은 `sionic-ai/jev-omni` 판단 모델 레이어 및 네이버 실장소 검증 강화를 붙이기 전 기본 `deepagents_live` + `ROUTING_MODE=mock` 조건에서 생성된 합성 기준선 기록입니다. 따라서 JSON 내에는 `jev-omni`·`search_naver_places` 호출 필드가 없으며, 해당 기능은 최신 회귀 테스트(`tests/test_decision_model.py`, `tests/test_places.py`)로 검증합니다.

## 파일 목록

| 파일 | 사례 | 결정 | 호출 도구 | 결과 요약 |
|---|---|---|---|---|
| `01_live_action_place_change.json` | 행동 제안·승인 | `ACTION_PROPOSED` → `APPROVED` | `get_user_profile`, `get_current_schedule`, `get_action_history`, `calculate_naver_route` ×2, `simulate_reschedule` | 천안역 19:00 → 신부동 터미널 19:20(20분 지연), 이동 18:20~18:55, 운동 21:00 → 21:30 |
| `02_live_silent_noise.json` | 침묵 | `SILENT` | `get_user_profile`, `get_current_schedule`, `get_action_history` | 단톡방 잡담·제3자(영수) 대화 무시 |
| `03_live_no_change_duplicate.json` | 중복 확인 | `NO_CHANGE` | `get_user_profile`, `get_current_schedule`, `get_action_history` | 이미 잡힌 19:00 천안역 약속 확인 메시지, 변경 없음 |
| `04_live_hold_missing.json` | 보류 | `HOLD` | `get_user_profile`, `get_current_schedule`, `get_action_history`, `get_conversation_history` | 시각·장소 누락, 일정 변경 없이 확인 질문 초안만 생성 |
| `05a_profile_a_rejected.json` | 거절 기록 | `ACTION_PROPOSED` → `REJECTED` | `get_user_profile`, `get_current_schedule`, `get_action_history`, `calculate_naver_route` ×2, `simulate_reschedule` | 프로필 A(대중교통·버퍼 20분)안 19:20 제안 거절, 사유 저장 |
| `05b_profile_b_reproposal.json` | 거절 반영 재제안 | `ACTION_PROPOSED` (`PENDING`) | `get_user_profile`, `get_current_schedule`, `get_action_history`, `get_conversation_history`, `get_current_schedule`, `calculate_naver_route`, `simulate_reschedule` | 프로필 B(택시 허용·버퍼 5분, 존댓말)로 재계산, 저녁 19:00·운동 21:00 유지 |

각 JSON에는 입력 알림(`notification`), 활성 프로필(`profile`), 호출한 도구 입출력(`tool_calls`), 결정 이유·근거·변경 전후 시간표·답장 초안(`decision`)이 그대로 남아 있습니다. 승인·거절된 `01`, `05a`는 `decision.approval_status`, `decision.reject_reason`, 최상위 `outcome_updated_at`까지 갱신돼 있습니다.

## 관련 코드

- `backend/agent/deep_agent.py`: 알림 에이전트 실행 (`run_notification_agent`)
- `backend/agent/tools.py`: 도구 세트 (`NOTIFICATION_TOOLS`)
- `backend/agent/prompts.py`: 시스템 프롬프트 (`NOTIFICATION_SYSTEM_PROMPT`)
- `backend/tracer.py`: trace 저장 및 상태 갱신
- `backend/main.py`: 승인·거절 처리 (`_approve_decision`, `_reject_decision`)
