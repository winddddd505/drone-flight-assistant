"""Request and response models for assistant chat APIs."""

from typing import Literal, Optional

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

    def history_for_agent(self) -> Optional[list]:
        if self.chat_history is not None:
            return [message.model_dump() for message in self.chat_history]
        # 没有独立会话标识时保持无状态，避免不同调用方共用默认历史。
        return None if self.session_id else []


class ChatResponse(BaseModel):
    response: str
