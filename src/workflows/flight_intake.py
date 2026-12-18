"""飞行任务参数提取、跨轮合并与确定性校验。"""
from __future__ import annotations

import math
import re
from datetime import datetime, time, timedelta, timezone
from typing import Any
from unicodedata import normalize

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
    "execution_time": "执行时间（例如明天、明天上午 9 点）",
    "uav_model": f"无人机型号（{'、'.join(SUPPORTED_UAV_MODELS)}）",
    "mission_type": "任务类型（测绘、巡检、植保三选一）",
    "battery_percent": "当前电量（0 到 100 的整数；满电请说明 100%）",
}
_PAYLOAD_UNITS = {"克": 1, "g": 1, "公斤": 1000, "千克": 1000, "kg": 1000}
FARM_NAME = "广州市从化区石联村光伏生态农场"
FARM_LOCAL_TIME = timezone(timedelta(hours=8))
_RELATIVE_DAYS = {"今天": 0, "明天": 1, "后天": 2}
_RELATIVE_TIME = re.compile(r"(今天|明天|后天)(?:\s+(\d{2}:\d{2}))?")
_CLOCK_TIME = re.compile(r"\d{2}:\d{2}")
_PAYLOAD_AMOUNT = re.compile(r"([+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+))\s*(克|g|公斤|千克|kg)?")


class FlightTaskExtraction(BaseModel):
    """模型提取出的原始字段；有效性由 Python 代码检查。"""

    model_config = ConfigDict(extra="forbid")

    execution_time: str | None = None
    uav_model: str | None = None
    mission_type: str | None = None
    battery_percent: StrictInt | None = None
    payload_weight_text: str | None = None
    work_end: str | None = None


EXTRACTION_PROMPT = """从用户本轮原话中提取无人机飞行任务信息：
- execution_time：只说“今天”“明天”“后天”时原样返回。包含钟点时使用“明天 09:00”这种格式，钟点一律用 24 小时制（下午 6 点是 18:00）。只有钟点时返回“09:00”。绝对日期和钟点用带时区的 ISO 8601；用户未指定时区时按固定作业地点的北京时间（+08:00）。用户提到了时间但只有“上午”等模糊表达时，原样返回该表达供程序追问。不要补充用户未说的日期或钟点。
- uav_model：只抄录用户明确说出的型号，不要改写、补全别名或猜测。
- mission_type：只输出“测绘”“巡检”“植保”之一；分别代表场区测绘、光伏组件与阵列运行巡检、农业植保。用户描述不能明确归入三者之一时，原样返回其任务描述供规则校验。
- battery_percent：提取明确给出的 0 到 100 整数；“满电”或“100%”返回 100。未提供时返回 null；不要假定为 100。
- payload_weight_text：仅在用户明确填写或修改载荷重量时，照抄数值及其单位，例如“1.2 公斤”或“800克”。如果只给数字或只回复单位，照抄该部分。不要猜单位、换算或采用示例中的重量。未提供时返回 null。
- work_end：只在用户明确给了结束钟点时提取。与开始时间共用日期时只返回结束钟点，如“明天上午 9 点到 11 点”返回 execution_time="明天 09:00"、work_end="11:00"。若明确说了不同的结束日期，保留该日期。忽略用户输入的气象因素和地点。
只提取本轮明确表达的信息，不填补缺项，不生成评估结论。"""


def _as_local_time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.utcoffset() is None:
        raise ValueError("缺少时区")
    return parsed.astimezone(FARM_LOCAL_TIME)


def is_all_day(start: datetime, end: datetime) -> bool:
    return start.time() == time.min and end == start + timedelta(days=1)


def _normalize_time_input(draft: FlightTaskExtraction, previous: dict[str, Any]) -> dict[str, Any]:
    updates = draft.model_dump(exclude={"payload_weight_text"}, exclude_none=True)
    today = datetime.now(FARM_LOCAL_TIME).date()
    start_text = draft.execution_time
    if start_text is not None:
        relative = _RELATIVE_TIME.fullmatch(start_text.strip())
        if relative:
            day, clock = relative.groups()
            date = today + timedelta(days=_RELATIVE_DAYS[day])
            if clock is None and draft.work_end is None:
                start = datetime.combine(date, time.min, FARM_LOCAL_TIME)
                updates.update(execution_time=start.isoformat(), work_end=(start + timedelta(days=1)).isoformat())
                return updates
            if clock is not None:
                try:
                    updates["execution_time"] = datetime.combine(
                        date, time.fromisoformat(clock), FARM_LOCAL_TIME,
                    ).isoformat()
                except ValueError:
                    pass
        elif _CLOCK_TIME.fullmatch(start_text.strip()) and previous.get("execution_time"):
            try:
                date = _as_local_time(previous["execution_time"]).date()
                updates["execution_time"] = datetime.combine(
                    date, time.fromisoformat(start_text.strip()), FARM_LOCAL_TIME,
                ).isoformat()
            except ValueError:
                pass

    start_value = updates.get("execution_time", previous.get("execution_time"))
    if not start_value:
        return updates
    try:
        start = _as_local_time(start_value)
        if draft.work_end is not None:
            end_text = draft.work_end.strip()
            if _CLOCK_TIME.fullmatch(end_text):
                updates["work_end"] = datetime.combine(
                    start.date(), time.fromisoformat(end_text), FARM_LOCAL_TIME,
                ).isoformat()
            elif relative_end := _RELATIVE_TIME.fullmatch(end_text):
                day, clock = relative_end.groups()
                if clock is not None:
                    date = today + timedelta(days=_RELATIVE_DAYS[day])
                    updates["work_end"] = datetime.combine(date, time.fromisoformat(clock), FARM_LOCAL_TIME).isoformat()
        elif start_text is not None and previous.get("execution_time") and previous.get("work_end"):
            old_start = _as_local_time(previous["execution_time"])
            old_end = _as_local_time(previous["work_end"])
            if start.date() != old_start.date() or (start != old_start and is_all_day(old_start, old_end)):
                updates["work_end"] = None
    except ValueError:
        # 保留原始字段，让统一校验给出可更正的提示。
        pass
    return updates


def _update_payload_weight(
    flight_draft: dict[str, Any], raw_weight: str | None, user_input: str
) -> str | None:
    pending = flight_draft.get("pending_payload_weight")
    reply = normalize("NFKC", user_input).strip().strip("。！!").strip().lower()
    if pending is not None and reply in _PAYLOAD_UNITS:
        raw_weight = f"{pending}{reply}"
    if raw_weight is None and pending is None:
        return None
    if raw_weight is not None:
        weight_text = normalize("NFKC", raw_weight).strip().lower()
        match = _PAYLOAD_AMOUNT.fullmatch(weight_text)
        if match:
            amount, unit = match.groups()
            if unit is None and float(amount) >= 0 and math.isfinite(float(amount)):
                flight_draft["pending_payload_weight"] = amount
                return "载荷重量的单位是克还是公斤？也可直接回复完整重量，例如 100 克。"
            if unit is not None:
                grams = float(amount) * _PAYLOAD_UNITS[unit]
                if math.isfinite(grams) and grams >= 0:
                    flight_draft["payload_weight_g"] = grams
                    flight_draft.pop("pending_payload_weight", None)
                    return None
        flight_draft["pending_payload_weight"] = ""
    if flight_draft["pending_payload_weight"]:
        return "请补充载荷重量的单位（克或公斤）。"
    return "请提供非负的载荷重量，并注明克或公斤，例如 100 克。"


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
            "assistant_response": "任务信息提取暂时失败。请重新提供执行时间、无人机型号、任务类型和当前电量。",
        }

    flight_draft = {**previous_draft, **_normalize_time_input(draft, previous_draft)}
    if flight_draft.get("work_end") is None:
        flight_draft.pop("work_end", None)
    flight_draft.pop("application_scenario", None)
    flight_draft.pop("weather", None)
    errors: list[str] = []
    if payload_error := _update_payload_weight(
        flight_draft, draft.payload_weight_text, str(state.get("user_input", ""))
    ):
        errors.append(payload_error)

    mission = flight_draft.get("mission_type")
    if mission is not None and mission not in MISSION_SCENARIOS:
        errors.append("任务类型只能是测绘（场区测绘）、巡检（光伏组件与阵列运行巡检）或植保（农业植保）。")

    model = flight_draft.get("uav_model")
    if model is not None and model not in SUPPORTED_UAV_MODELS:
        errors.append(f"无人机型号不在当前支持列表中，请从{'、'.join(SUPPORTED_UAV_MODELS)}中选择。")

    battery = flight_draft.get("battery_percent")
    if battery is not None and (isinstance(battery, bool) or not 0 <= battery <= 100):
        errors.append("电量必须是 0 到 100 之间的整数。")

    times = {}
    for field, label in (("execution_time", "执行时间"), ("work_end", "作业结束时间")):
        if flight_draft.get(field) is None:
            continue
        try:
            parsed_time = datetime.fromisoformat(flight_draft[field].replace("Z", "+00:00"))
            if parsed_time.tzinfo is None or parsed_time.utcoffset() is None:
                errors.append(f"{label}必须包含明确的时区偏移，例如 +08:00。")
            else:
                flight_draft[field] = parsed_time.isoformat()
                times[field] = parsed_time
        except (TypeError, ValueError):
            errors.append(f"{label}无法确定，请说明日期和具体钟点。")
    if "execution_time" in times and "work_end" in times and times["work_end"] <= times["execution_time"]:
        errors.append("作业结束时间必须晚于执行时间。")

    if mission in MISSION_SCENARIOS:
        flight_draft["application_scenario"] = MISSION_SCENARIOS[mission]
    missing = [field for field in FIELD_LABELS if flight_draft.get(field) is None]
    response = _format_intake_response(flight_draft, missing, errors, times)
    return {
        "route": "flight_task",
        "flight_request": state.get("flight_request") or state.get("user_input", ""),
        "flight_draft": flight_draft,
        "missing_fields": missing,
        "validation_errors": errors,
        "assistant_response": response,
    }


def _format_intake_response(
    draft: dict[str, Any], missing: list[str], errors: list[str], times: dict[str, datetime],
) -> str:
    lines = ["已识别为具体飞行任务。", f"固定作业地点：{FARM_NAME}。"]
    start = times.get("execution_time")
    end = times.get("work_end")
    all_day = start is not None and end is not None and is_all_day(
        start.astimezone(FARM_LOCAL_TIME), end.astimezone(FARM_LOCAL_TIME),
    )
    if any(value is not None for value in draft.values()):
        lines.append("当前已收集的信息：")
        if all_day and start is not None:
            lines.append(f"- 作业日期：{start.astimezone(FARM_LOCAL_TIME):%Y-%m-%d}（北京时间，评估范围：全天）")
        elif draft.get("execution_time") is not None:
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
        if draft.get("work_end") and not all_day:
            lines.append(f"- 作业结束时间：{draft['work_end']}")
        elif start is not None and not draft.get("work_end"):
            first = start.astimezone(FARM_LOCAL_TIME).replace(minute=0, second=0, microsecond=0)
            lines.append(f"- 气象评估时段（北京时间）：{first:%H:%M} 至 {first + timedelta(hours=1):%H:%M}。")
        if "pending_payload_weight" not in draft:
            if draft.get("payload_weight_g") is not None:
                lines.append(f"- 载荷重量：{draft['payload_weight_g']} 克")
            elif not missing and not errors:
                lines.append("- 载荷重量（可选）：可回复“载荷 100 克”补充。")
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
