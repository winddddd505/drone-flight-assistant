"""Request and response models for assistant chat APIs."""

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=4000)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000, description="用户消息")
    chat_history: Optional[list[ChatMessage]] = Field(
        default=None, description="显式传入（含空列表）时，由调用方管理历史。"
    )
    session_id: Optional[str] = Field(
        default=None,
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9_-]+$",
        description="会话标识。传入且不提供历史时，由服务端读取和保存该会话。",
    )
    task_id: Optional[str] = Field(
        default=None,
        min_length=32,
        max_length=32,
        pattern=r"^[a-f0-9]{32}$",
        description="已确认并归档的任务编号；后端据此恢复所属会话。",
    )

    def history_for_agent(self) -> Optional[list]:
        if self.chat_history is not None:
            return [message.model_dump() for message in self.chat_history]
        # 没有独立会话标识时保持无状态，避免不同调用方共用默认历史。
        return None if self.session_id else []


class ChatResponse(BaseModel):
    response: str
    task_id: Optional[str] = None
    task_revision: Optional[int] = None
    task_status: Optional[str] = None
    evaluation_status: Optional[str] = None


class TaskListItem(BaseModel):
    task_id: str
    task_no: int
    current_revision: int
    task_status: str
    created_at: str
    updated_at: str


class TaskListResponse(BaseModel):
    status: Literal["ok"] = "ok"
    data: list[TaskListItem]


class TaskRevision(BaseModel):
    task_id: str
    revision: int
    snapshot: dict[str, Any]
    changed_fields: list[str]
    created_at: str


class EvaluationRecord(BaseModel):
    evaluation_id: str
    task_id: str
    revision: int
    evaluation_status: str
    input_snapshot: dict[str, Any]
    weather_snapshot: dict[str, Any]
    sensor_snapshot: dict[str, Any]
    result_snapshot: dict[str, Any]
    report_id: Optional[str] = None
    created_at: str


class TaskDetail(BaseModel):
    task_id: str
    task_no: int
    current_revision: int
    task_status: str
    created_at: str
    updated_at: str
    revisions: list[TaskRevision]
    evaluations: list[EvaluationRecord]


class TaskDetailResponse(BaseModel):
    status: Literal["ok"] = "ok"
    data: TaskDetail


class TaskMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str


class TaskMessages(BaseModel):
    task_id: str
    messages: list[TaskMessage]


class TaskMessagesResponse(BaseModel):
    status: Literal["ok"] = "ok"
    data: TaskMessages
