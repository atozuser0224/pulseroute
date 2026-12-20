"""Pydantic v2 data schemas for PulseRoute."""

from __future__ import annotations

from typing import Any, Literal
from pydantic import BaseModel, Field


TransportPref = Literal["TRANSIT", "TAXI_ALLOWED"]
TonePref = Literal["casual", "polite"]
Flexibility = Literal["HARD", "SOFT", "TRAVEL"]
BlockStatus = Literal["CONFIRMED", "TENTATIVE", "DELAYED", "CANCELED"]
DecisionType = Literal["ACTION_PROPOSED", "SILENT", "HOLD", "NO_CHANGE"]
ApprovalStatus = Literal["PENDING", "APPROVED", "REJECTED", "N/A"]
ActionType = Literal["APPROVED", "REJECTED", "CHAT_OVERRIDE"]
ChatRole = Literal["user", "assistant", "system_event"]


class UserProfile(BaseModel):
    profile_id: str
    name: str
    preferred_transport: TransportPref
    buffer_minutes: int
    protect_workout_same_day: bool = True
    tone: TonePref = "casual"
    is_active: bool = False


class ScheduleBlock(BaseModel):
    id: str
    date: str
    title: str
    start_time: str
    end_time: str
    flexibility: Flexibility
    location_name: str
    lat: float
    lng: float
    status: BlockStatus = "CONFIRMED"
    related_room: str = ""
    updated_at: str = ""


class ScheduleBlockCreate(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    date: str
    start_time: str
    end_time: str
    location_name: str = Field(min_length=1, max_length=160)
    flexibility: Flexibility = "HARD"
    status: BlockStatus = "CONFIRMED"
    related_room: str = ""
    lat: float | None = None
    lng: float | None = None


class ScheduleBlockUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=120)
    date: str | None = None
    start_time: str | None = None
    end_time: str | None = None
    location_name: str | None = Field(default=None, min_length=1, max_length=160)
    flexibility: Flexibility | None = None
    status: BlockStatus | None = None
    related_room: str | None = None
    lat: float | None = None
    lng: float | None = None


class DeviceLocationIn(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)
    accuracy: float | None = None
    label: str = "현재 위치"


class NotificationIn(BaseModel):
    package_name: str = "com.kakao.talk"
    room_title: str
    sender: str
    text: str
    timestamp: str = ""


class NotificationRecord(NotificationIn):
    id: str
    processed: bool = False


class ToolCallRecord(BaseModel):
    tool: str
    input: dict[str, Any] = Field(default_factory=dict)
    output: Any = None
    duration_ms: int = 0


class RouteInfo(BaseModel):
    origin: str = ""
    destination: str = ""
    origin_coord: dict[str, float] = Field(default_factory=dict)
    dest_coord: dict[str, float] = Field(default_factory=dict)
    duration_minutes: int = 0
    distance_km: float = 0.0
    mode: str = "TRANSIT"
    source: str = "mock"
    summary: str = ""
    path: list[list[float]] = Field(default_factory=list)


class AgentDecision(BaseModel):
    id: str
    notification_id: str = ""
    decision_type: DecisionType
    confidence: float = 0.9
    reason: str
    evidence: list[str] = Field(default_factory=list)
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)
    route_info: dict[str, Any] | None = None
    before_blocks: list[dict[str, Any]] = Field(default_factory=list)
    after_blocks: list[dict[str, Any]] = Field(default_factory=list)
    diff_summary: str = ""
    reply_draft: str = ""
    requires_approval: bool = False
    approval_status: ApprovalStatus = "N/A"
    reject_reason: str = ""
    trace_file_path: str = ""
    created_at: str = ""


class ActionHistoryRecord(BaseModel):
    id: str
    decision_id: str
    action: ActionType
    user_feedback: str = ""
    created_at: str = ""


class ChatMessage(BaseModel):
    id: str
    role: ChatRole
    content: str
    tool_events: list[dict[str, Any]] = Field(default_factory=list)
    attached_decision_id: str | None = None
    thought: str = ""
    created_at: str = ""


class ProfileSelectRequest(BaseModel):
    profile_id: str


class RoomRelationshipUpdate(BaseModel):
    relationship_type: str | None = Field(default=None, alias="type", max_length=20)
    tone: str | None = Field(default=None, max_length=20)
    label: str | None = Field(default=None, max_length=40)


class RejectDecisionRequest(BaseModel):
    reason: str = "사용자 거절"


class ChatStreamRequest(BaseModel):
    message: str


class AppStateResponse(BaseModel):
    active_profile: UserProfile | None = None
    profiles: list[UserProfile] = Field(default_factory=list)
    schedule_blocks: list[ScheduleBlock] = Field(default_factory=list)
    notifications: list[NotificationRecord] = Field(default_factory=list)
    decisions: list[AgentDecision] = Field(default_factory=list)
    action_history: list[ActionHistoryRecord] = Field(default_factory=list)
    chat_messages: list[ChatMessage] = Field(default_factory=list)
    today: str = ""
    now: str = ""
    user_location: dict[str, Any] | None = None
    routing_mode: str = "mock"
    has_ncp_key: bool = False
    ncp_client_id: str = ""
    deepseek_model: str = "deepseek-v4.1-flash"
    langsmith_tracing: bool = True


class AuthRegisterRequest(BaseModel):
    username: str = Field(min_length=2, max_length=40)
    password: str = Field(min_length=4, max_length=128)
    display_name: str = Field(default="", max_length=40)


class AuthLoginRequest(BaseModel):
    username: str = Field(min_length=2, max_length=40)
    password: str = Field(min_length=1, max_length=128)


class GoogleAuthRequest(BaseModel):
    credential: str = Field(min_length=10)


class PhoneAgentScreen(BaseModel):
    width: int = Field(gt=0, le=4096)
    height: int = Field(gt=0, le=4096)
    screen_width: int = Field(gt=0, le=4096)
    screen_height: int = Field(gt=0, le=4096)
    image_base64: str = Field(default="")
    mime_type: str = "image/jpeg"


class PhoneAgentUiNode(BaseModel):
    id: int = Field(ge=0)
    label: str = Field(default="", max_length=120)
    view_id: str = Field(default="", max_length=60)
    clickable: bool = False
    editable: bool = False
    scrollable: bool = False
    x: int = Field(default=500, ge=0, le=1000)
    y: int = Field(default=500, ge=0, le=1000)


class PhoneAgentHistoryEntry(BaseModel):
    step: int = Field(ge=1)
    action: str = Field(default="", max_length=600)
    result: str = Field(default="", max_length=600)
    status: str = Field(default="", max_length=120)


class PhoneAgentStepRequest(BaseModel):
    goal: str = Field(min_length=1, max_length=4000)
    step: int = Field(default=1, ge=1)
    max_steps: int = Field(default=0, ge=0)
    screen: PhoneAgentScreen
    history: list[PhoneAgentHistoryEntry] = Field(default_factory=list, max_length=200)
    follow_ups: list[str] = Field(default_factory=list, max_length=8)
    previous_reply: str | None = Field(default=None, max_length=1200)
    effort: str = Field(default="low", max_length=16)
    installed_apps: list[str] = Field(default_factory=list, max_length=350)
    ui_nodes: list[PhoneAgentUiNode] = Field(default_factory=list, max_length=40)
    foreground_app: str = Field(default="", max_length=160)
    plan: list[str] = Field(default_factory=list, max_length=20)
    completed: list[str] = Field(default_factory=list, max_length=20)


class PhoneUseTaskCreate(BaseModel):
    goal: str = Field(min_length=1, max_length=4000)
    source: str = Field(default="manual", max_length=40)
    conversation_id: str = Field(default="", max_length=80)


class PhoneUseResultRequest(BaseModel):
    task_id: str | None = Field(default=None, max_length=80)
    goal: str = Field(default="", max_length=4000)
    source: str = Field(default="manual", max_length=40)
    status: str = Field(default="COMPLETED", max_length=24)
    outcome: str = Field(default="", max_length=40)
    reply: str = Field(default="", max_length=4000)
    summary: str = Field(default="", max_length=4000)
    steps: list[dict[str, Any]] = Field(default_factory=list, max_length=300)
    plan: list[dict[str, Any]] = Field(default_factory=list, max_length=30)
    conversation_id: str = Field(default="", max_length=80)


class UserSettingsUpdate(BaseModel):
    preferred_transport: TransportPref | None = None
    proactive_chat: bool | None = None
    auto_route: bool | None = None
    tone: TonePref | None = None


class OnboardingStartRequest(BaseModel):
    force: bool = False
