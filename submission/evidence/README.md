# 실행 기록 증거 (핵심 5건 + 개인화 재제안 1건)

이 폴더에는 `data/scenarios.json`의 **합성 시나리오**로 생성한 trace 원문 6개를 고정 보관합니다. 실제 사용자 카카오톡 알림이 포함된 로컬 `traces/` 파일은 제출물에 포함하지 않았습니다.

## 생성 조건

- 실행 모드: `AGENT_MODE=auto` (실제 Deep Agents live 호출 성공, 모든 trace `metadata.runner == "deepagents_live"`)
- 경로 계산: `ROUTING_MODE=mock` (API 키 없이 재현 가능한 천안 로컬 테이블)
- DB: 시드 초기화 후 각 시나리오를 독립 실행 (`data/profiles.json`, `data/initial_schedule.json`)
- 기준일: 2026-12-15 (시드 일정은 실행일 기준으로 자동 시프트)

## 기록 목록

| 파일 | 대회 제출 포인트 | 결정 | 도구 호출 | 핵심 결과 |
|---|---|---|---|---|
| `01_live_action_place_change.json` | 행동한 사례 | `ACTION_PROPOSED` → 사용자 승인 `APPROVED` | `get_user_profile`, `get_current_schedule`, `get_action_history`, `calculate_naver_route` ×2, `simulate_reschedule` | 천안역 19:00 → 신부동 터미널 19:20(20분 지연), 이동 블록 18:20~18:55, 운동 21:00 → 21:30 |
| `02_live_silent_noise.json` | 침묵 사례 | `SILENT` | `get_user_profile`, `get_current_schedule`, `get_action_history` | 단톡방 빈말·제3자(영수) 대화에 개입하지 않음 |
| `03_live_no_change_duplicate.json` | 중복·해결 건 무개입 | `NO_CHANGE` | `get_user_profile`, `get_current_schedule`, `get_action_history` | 이미 확정된 19:00 천안역 약속 확인 메시지 → 변경 없음 |
| `04_live_hold_missing.json` | 보류 사례 | `HOLD` | `get_user_profile`, `get_current_schedule`, `get_action_history`, `get_conversation_history` | 시각·장소 누락 → 일정 변경 없이 확인 질문 답장 초안 생성 |
| `05a_profile_a_rejected.json` | 승인 거절 + 기록 | `ACTION_PROPOSED` → `REJECTED` | `get_user_profile`, `get_current_schedule`, `get_action_history`, `calculate_naver_route` ×2, `simulate_reschedule` | 프로필 A(대중교통·버퍼 20분)안 19:20 제안 → 거절 사유 `운동은 9시 고정으로 가고 싶고, 7시 정시에 맞추고 싶어` 저장 |
| `05b_profile_b_reproposal.json` | 거절 이력 반영 + 개인화 | `ACTION_PROPOSED` (PENDING) | `get_user_profile`, `get_current_schedule`, `get_action_history`, `get_conversation_history`, `get_current_schedule`, `calculate_naver_route`, `simulate_reschedule` | 프로필 B(택시 허용·버퍼 5분, polite)로 재계산 → 저녁 19:00 정시 유지, 운동 21:00 유지, 존댓말 답장 초안 |

## trace에서 확인할 수 있는 것

각 JSON은 다음을 포함합니다.

- `notification`: 입력 알림 원문·발신자·방·시각
- `profile`: 판단 당시 활성 프로필 (이동수단, 버퍼, 운동 보호, 말투)
- `tool_calls`: Deep Agents가 호출한 도구 이름, 입력, 실제 출력, 소요 시간
- `decision`: 결정 유형, 신뢰도, 판단 이유, 근거 목록(`evidence`), 변경 요약(`diff_summary`), 답장 초안(`reply_draft`), 전후 시간표(`before_blocks`/`after_blocks`), 승인 요구 여부
- 승인/거절된 기록(`01`, `05a`)은 `decision.approval_status`, `decision.reject_reason`, `outcome_updated_at`이 최종 상태로 갱신되어 있습니다.

## 관련 코드

- Deep Agents 실행: `backend/agent/deep_agent.py` (`run_notification_agent`)
- 알림 에이전트 도구 세트: `backend/agent/tools.py` (`NOTIFICATION_TOOLS`)
- 시스템 프롬프트: `backend/agent/prompts.py` (`NOTIFICATION_SYSTEM_PROMPT`)
- trace 저장/최종 상태 갱신: `backend/tracer.py`
- 승인/거절 처리: `backend/main.py` (`_approve_decision`, `_reject_decision`)
