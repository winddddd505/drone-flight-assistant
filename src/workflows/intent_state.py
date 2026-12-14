"""Shared state for conversational intent routing."""
from typing import Literal, TypedDict

Intent = Literal["open_question", "flight_task", "ambiguous"]


class IntentState(TypedDict, total=False):
    user_input: str
    flight_request: str
    intent: Intent
    reason: str
    route: str
    assistant_response: str
    flight_draft: dict[str, object]
    missing_fields: list[str]
    validation_errors: list[str]
    pending_stage: str
    confirmed: bool
    confirmation_input: str
    cancelled: bool
    flight_result: dict[str, object]
