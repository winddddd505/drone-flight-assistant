"""飞行任务参数提取、跨轮合并与确定性校验。"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, ConfigDict, StrictInt

from src.workflows.intent_state import IntentState

MISSION_SCENARIOS = {
    "测绘": "场区测绘",
    "巡检": "光伏组件与阵列运行巡检",
    "植保": "农业植保",
}
SUPPORTED_UAV_MODELS = ("DJI M4T", "DJI M350 RTK", "DJI M400")
FIELD_LABELS = {
    "execution_time": "执行时间（请提供带时区的 ISO 8601 时间，例如 2026-12-15T09:00:00+08:00）",
    "uav_model": f"无人机型号（{'、'.join(SUPPORTED_UAV_MODELS)}）",
    "mission_type": "任务类型（测绘、巡检、植保三选一）",
    "battery_percent": "当前电量（0 到 100 的整数；满电请说明 100%）",
}


class FlightTaskExtraction(BaseModel):
    """模型提取出的原始字段；有效性由 Python 代码检查。"""

    model_config = ConfigDict(extra="forbid")

    execution_time: str | None = None
    uav_model: str | None = None
    mission_type: str | None = None
    battery_percent: StrictInt | None = None


EXTRACTION_PROMPT = """从用户本轮原话中提取无人机飞行任务信息：
- execution_time：执行日期和时间。只输出明确可确定的 ISO 8601 时间；必须包含 UTC offset。相对时间或无时区时间无法可靠转换时返回 null，不要推测日期或时区。
- uav_model：只抄录用户明确说出的型号，不要改写、补全别名或猜测。
- mission_type：只输出“测绘”“巡检”“植保”之一；分别代表场区测绘、光伏组件与阵列运行巡检、农业植保。用户描述不能明确归入三者之一时，原样返回其任务描述供规则校验。
- battery_percent：提取明确给出的 0 到 100 整数；“满电”或“100%”返回 100。未提供时返回 null；不要假定为 100。
只提取本轮明确表达的信息，不填补缺项，不生成评估结论。"""


def extract_and_validate_flight_task(
    state: IntentState, extractor: Any
) -> dict[str, Any]:
    """Extract this turn, merge it with the draft, and validate without assessment."""
    previous_draft = dict(state.get("flight_draft", {}))
    try:
        raw = extractor.invoke(
            [
                SystemMessage(content=EXTRACTION_PROMPT),
                HumanMessage(
                    content=(
                        f"已有参数（除非用户明确要求修改，不要重复提取或更改）：{previous_draft}\n"
                        f"用户本轮补充或修改：{state.get('user_input', '')}"
                    )
                ),
            ]
        )
        draft = (
            raw
            if isinstance(raw, FlightTaskExtraction)
            else FlightTaskExtraction.model_validate(raw)
        )
    except Exception:
        return {
            "route": "flight_task",
            "flight_request": state.get("flight_request") or state.get("user_input", ""),
            "flight_draft": previous_draft,
            "missing_fields": [
                field for field in FIELD_LABELS if previous_draft.get(field) is None
            ],
            "validation_errors": ["暂时无法可靠提取任务信息，请用明确字段重述。"],
            "assistant_response": "任务信息提取暂时失败。请明确提供执行时间及其时区、无人机型号、任务类型和当前电量。",
        }

    flight_draft = {
        **previous_draft,
        **{
            key: value
            for key, value in draft.model_dump().items()
            if value is not None
        },
    }
    flight_draft.pop("application_scenario", None)
    errors: list[str] = []

    mission = flight_draft.get("mission_type")
    if mission is not None and mission not in MISSION_SCENARIOS:
        errors.append("任务类型只能是测绘（场区测绘）、巡检（光伏组件与阵列运行巡检）或植保（农业植保）。")

    model = flight_draft.get("uav_model")
    if model is not None and model not in SUPPORTED_UAV_MODELS:
        errors.append(f"无人机型号不在当前支持列表中，请从{'、'.join(SUPPORTED_UAV_MODELS)}中选择。")

    battery = flight_draft.get("battery_percent")
    if battery is not None and (isinstance(battery, bool) or not 0 <= battery <= 100):
        errors.append("电量必须是 0 到 100 之间的整数。")

    execution_time = flight_draft.get("execution_time")
    if execution_time is not None:
        try:
            parsed_time = datetime.fromisoformat(execution_time.replace("Z", "+00:00"))
            if parsed_time.tzinfo is None or parsed_time.utcoffset() is None:
                errors.append("执行时间必须包含明确的时区偏移，例如 +08:00。")
            else:
                flight_draft["execution_time"] = parsed_time.isoformat()
        except (TypeError, ValueError):
            errors.append("执行时间格式无效，请使用带时区的 ISO 8601 格式。")

    if mission in MISSION_SCENARIOS:
        flight_draft["application_scenario"] = MISSION_SCENARIOS[mission]
    missing = [field for field in FIELD_LABELS if flight_draft.get(field) is None]
    response = _format_intake_response(flight_draft, missing, errors)
    return {
        "route": "flight_task",
        "flight_request": state.get("flight_request") or state.get("user_input", ""),
        "flight_draft": flight_draft,
        "missing_fields": missing,
        "validation_errors": errors,
        "assistant_response": response,
    }


def _format_intake_response(
    draft: dict[str, Any], missing: list[str], errors: list[str]
) -> str:
    lines = ["已识别为具体飞行任务。"]
    if any(value is not None for value in draft.values()):
        lines.append("当前已收集的信息：")
        if draft.get("execution_time") is not None:
            lines.append(f"- 执行时间：{draft['execution_time']}")
        if draft.get("uav_model") is not None:
            lines.append(f"- 无人机型号：{draft['uav_model']}")
        if draft.get("mission_type") in MISSION_SCENARIOS:
            mission = draft["mission_type"]
            lines.append(f"- 任务类型：{mission}（{draft.get('application_scenario', MISSION_SCENARIOS[mission])}）")
        elif draft.get("mission_type") is not None:
            lines.append(f"- 任务类型：{draft['mission_type']}（需更正）")
        if draft.get("battery_percent") is not None:
            lines.append(f"- 当前电量：{draft['battery_percent']}%")
    if errors:
        lines.append("需要更正：")
        lines.extend(f"- {error}" for error in errors)
    if missing:
        lines.append("还需要提供：")
        lines.extend(f"- {FIELD_LABELS[field]}" for field in missing)
    if errors:
        lines.append("请先更正上述信息；更正后系统会重新检查。当前不会启动风险评估。")
    elif missing:
        lines.append("补齐以上信息后，系统会重新检查。当前不会启动风险评估。")
    else:
        lines.extend(
            [
                "参数已通过格式检查，请确认以上信息是否正确。回复“确认”完成确认；",
                "回复要修改的字段即可更正，也可以回复“取消”结束本次任务。当前不会启动风险评估。",
            ]
        )
    return "\n".join(lines)
