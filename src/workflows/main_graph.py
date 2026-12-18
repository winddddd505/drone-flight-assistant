"""Top-level chat workflow with resumable task collection and confirmation."""
from __future__ import annotations

import math
import re
from copy import deepcopy
from datetime import datetime, timedelta
from statistics import mean
from typing import Any
from uuid import uuid4

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from src.risk_tools.comprehensive_assessment import format_two_paragraphs
from src.risk_tools.weather_assessment import calculate_likelihood
from src.tools.amap.weather import WeatherError, WeatherTool
from src.workflows.checkpointer import SQLiteCheckpointer
from src.workflows.flight_intake import (
    FARM_LOCAL_TIME,
    FARM_NAME,
    FIELD_LABELS,
    extract_and_validate_flight_task,
    is_all_day,
)
from src.workflows.intent_nodes import (
    clarify_intent_node,
    classify_intent_node,
    open_question_node,
)
from src.workflows.intent_state import IntentState
from src.workflows.task_history import TaskHistory

DISTRICT_NAME = "广州市从化区"
ONE_HOUR = timedelta(hours=1)
FORECAST_FIELDS = (
    ("windspeed", "平均风速", 0, 360, mean, 3.6, "m/s"),
    ("temperature", "气温", -100, 100, min, 1, "℃"),
    ("humidity", "相对湿度", 0, 100, max, 1, "%"),
    ("visibility", "能见度", 0, 100, min, 1, "km"),
    ("precip", "降雨量", 0, 500, max, 1, "mm/h"),
)


def _forecast_hours(draft: dict[str, Any]) -> tuple[datetime, datetime]:
    start = datetime.fromisoformat(draft["execution_time"]).astimezone(FARM_LOCAL_TIME)
    first = start.replace(minute=0, second=0, microsecond=0)
    if not draft.get("work_end"):
        return first, first + ONE_HOUR
    end = datetime.fromisoformat(draft["work_end"]).astimezone(FARM_LOCAL_TIME)
    last = end.replace(minute=0, second=0, microsecond=0)
    return first, last if end == last else last + ONE_HOUR


def _task_forecast(draft: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    first, end = _forecast_hours(draft)
    data: dict[str, Any] = {
        "forecast_context": {
            "source": "和风天气", "location": FARM_NAME, "fallback": False,
            "start": first.isoformat(timespec="minutes"), "end": end.isoformat(timespec="minutes"),
        },
    }
    context = data["forecast_context"]

    hours = (end - first) // ONE_HOUR
    if not 1 <= hours <= 24:
        return data, ["作业时段超出当前逐小时预报的 24 小时覆盖范围。"]
    try:
        try:
            location, _ = WeatherTool._location(f"{DISTRICT_NAME}/石联村光伏生态农场")
        except WeatherError:
            context.update(location=DISTRICT_NAME, fallback=True)
            location, _ = WeatherTool._location(DISTRICT_NAME)
        forecast = WeatherTool.get_weather_forecast(str(location))
    except WeatherError as exc:
        return data, [str(exc)]
    records = forecast.get("forecasts") or []
    hourly = records[0].get("hourly") if records else None
    if not hourly:
        error = records[0].get("hourly_error") if records else None
        return data, [error or "和风天气未返回逐小时预报。"]
    context["has_hourly_forecast"] = True

    rows = {}
    for row in hourly:
        try:
            hour = datetime.fromisoformat(row["time"])
        except (KeyError, TypeError, ValueError):
            continue
        if hour.tzinfo is None:
            continue
        hour = hour.astimezone(FARM_LOCAL_TIME)
        if first <= hour < end and hour == hour.replace(minute=0, second=0, microsecond=0):
            if hour in rows:
                return data, ["和风天气返回了重复的作业时段预报。"]
            rows[hour] = row
    if len(rows) != hours:
        return data, ["和风逐小时预报未完整覆盖作业时段。"]

    missing = []
    for key, label, minimum, maximum, aggregate, divisor, _ in FORECAST_FIELDS:
        try:
            samples = [float(row[key]) for row in rows.values()]
            if not all(minimum <= value <= maximum and math.isfinite(value) for value in samples):
                raise ValueError
        except (KeyError, TypeError, ValueError, OverflowError):
            missing.append(label)
            continue
        data[label] = aggregate(samples) / divisor
        if key == "temperature":
            data["气温范围"] = [min(samples), max(samples)]
            data[label] = max(
                data["气温范围"],
                key=lambda value: (not -20 <= value <= 50, calculate_likelihood(label, value)),
            )
    return data, ["逐小时预报缺少有效指标：" + "、".join(missing) + "。"] if missing else []


def _preset_task_weather(draft: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """提供演示版飞行任务的固定气象数据。"""
    first, end = _forecast_hours(draft)
    start = datetime.fromisoformat(draft["execution_time"]).astimezone(FARM_LOCAL_TIME)
    work_end = draft.get("work_end")
    all_day = bool(work_end and is_all_day(start, datetime.fromisoformat(work_end)))
    return {
        "forecast_context": {
            "source": "预设气象数据", "location": FARM_NAME, "fallback": False,
            "preset": True, "start": first.isoformat(timespec="minutes"),
            "end": end.isoformat(timespec="minutes"),
            "all_day": all_day,
        },
        "平均风速": 7.0,
        "气温": 13.0,
        "相对湿度": 80.0,
        "能见度": 10.0,
        "降雨量": 2.3,
    }, []


def _flight_input(state: IntentState) -> dict[str, Any]:
    draft = state["flight_draft"]
    weather, input_gaps = _preset_task_weather(draft)
    return {
        "user_input": state.get("flight_request", state.get("user_input", "")),
        "task_params": {
            "execution_time": draft["execution_time"],
            "mission_type": draft["mission_type"],
            "scenario": draft["application_scenario"],
            "drone_model": draft["uav_model"],
            **({"payload_weight_g": draft["payload_weight_g"]} if "payload_weight_g" in draft else {}),
        },
        "uav_params": {"model": draft["uav_model"]},
        "uav_status": {"battery_percent": draft["battery_percent"]},
        "weather_data": weather,
        "sensor_data": {},
        "route_candidates": [],
        "input_gaps": input_gaps,
        "errors": [],
    }


def _format_flight_result(result: dict[str, Any]) -> str:
    comprehensive = result.get("comprehensive_risk") or {}
    if "assessment_status" in comprehensive:
        summary, reasons = format_two_paragraphs(
            comprehensive, payload=result.get("payload_risk")
        ).split("\n\n", 1)
        overall = comprehensive.get("comprehensive_risk") or {}
        route = result.get("route_selection") or {}
        selected = route.get("selected_route")
        can_show_candidate = route.get("flight_allowed") is True and selected in ("R1", "R3")
        if (
            result.get("status") == "completed"
            and overall.get("final_status") == "风险评估完成"
            and not comprehensive.get("forced_no_fly")
            and can_show_candidate
        ):
            summary += f"推荐航线：{selected}（预设航线，飞前复核）。"
        else:
            summary += "推荐航线：无。"
        weather = result.get("weather_data") or {}
        if context := weather.get("forecast_context"):
            location_label = "作业地点" if context.get("preset") else "预报地点"
            if context.get("all_day"):
                date = datetime.fromisoformat(context["start"]).date()
                period = f"作业日期为 {date}，评估范围为全天（北京时间）"
            else:
                period = f"时段为 {context['start']} 至 {context['end']}"
            reasons += (
                f"气象来源为{context['source']}，{location_label}为{context['location']}，"
                f"{period}。"
            )
            if context["fallback"]:
                if context.get("has_hourly_forecast"):
                    reasons += "农场名称未能定位，使用从化区代表点预报。"
                else:
                    reasons += "农场名称未能定位，已尝试查询从化区代表点。"
            metrics = [
                f"{label} {weather[label]:g} {unit}"
                for _, label, _, _, _, _, unit in FORECAST_FIELDS if label in weather and label != "气温"
            ]
            if span := weather.get("气温范围"):
                metrics.append(f"气温 {span[0]:g} 至 {span[1]:g} ℃")
            elif "气温" in weather:
                metrics.append(f"气温 {weather['气温']:g} ℃")
            if metrics:
                reasons += "作业时段气象为" + "、".join(metrics) + "。"
        task = result.get("task_risk") or {}
        if task.get("status") == "success":
            reasons += f"任务适配度：{task['suitability']}%（{task['suitability_level']}）。"
        if result.get("status") != "completed":
            if gaps := result.get("input_gaps"):
                reasons += " ".join(gaps)
            reasons += "整体评估未完成，不能据此判断可以起飞。"
        return f"{summary}\n\n{reasons}"
    lines = ["已按确认的任务参数运行现有飞行 StateGraph。"]
    task = result.get("task_risk", {})
    if task.get("status") == "success":
        lines.append(
            f"任务适配度：{task['suitability']}%（{task['suitability_level']}），"
            f"应用场景：{task['scenario']}。"
        )
    payload = result.get("payload_risk") or {}
    if payload.get("status") == "success":
        lines.append(
            f"载荷评估：{payload['risk_level']}（载荷利用率 {payload['utilization_percent']:g}%）。"
            f"实际载荷 {payload['actual_weight_g']:g} 克，项目设定上限 {payload['max_payload_g']:g} 克。"
            f"{payload['description']}"
        )
    elif payload.get("status") == "error":
        reason = "；".join(payload.get("reasons", []))
        lines.append(f"载荷评估：无法评估。{reason}")
    energy = result.get("energy_result") or {}
    route = result.get("route_selection") or {}
    if energy.get("status") == "success" and route.get("status") == "success":
        battery = energy["inputs"]["battery_percent"]
        lines.append(f"能耗与航线（预设航线）｜电量 {battery:g}%｜{route['selected_route']}")
        if energy["safe_distance_km"] is not None:
            lines.append(f"安全可用航程 {energy['safe_distance_km']:.3f} km。")
        for item in route["all_routes"]:
            lines.append(
                f"{item['route']} 航程占用率 {item['risk_percent_display']:g}%（{item['risk_level']}）。"
            )
        lines.append(energy["message"])
    elif energy.get("status") == "error":
        lines.append("能耗评估：无法评估。" + "；".join(energy.get("reasons", [])))
    report = result.get("final_report") or {}
    pending = report.get("pending_assessments", [])
    if result.get("status") != "completed":
        lines.append("整体评估未完成，不能据此判断可以起飞。")
        gaps = result.get("input_gaps", [])
        if gaps:
            lines.append("当前缺少：" + "；".join(gaps))
        if pending:
            lines.append("尚未完成的评估：" + "、".join(pending))
    else:
        lines.append("评估流程已完成；结果不等同于官方飞行许可。")
    return "\n".join(lines)

_CONFIRMATIONS = {
    "是", "是的", "好", "好的", "确认", "正确", "没问题", "确认无误", "同意", "可以"
}
_CANCELLATIONS = {"取消", "取消任务", "退出", "不评估", "先不评估"}
_REJECTIONS = {"不", "否", "不是", "不对", "不正确", "不准确", "需要修改", "我要修改", "修改"}


def _normalize_reply(value: Any) -> str:
    return re.sub(r"[\s，。.!！?？、]+", "", str(value)).lower()


def _is_cancelled(value: Any) -> bool:
    return _normalize_reply(value) in _CANCELLATIONS


def reset_turn_node(_: IntentState) -> dict[str, Any]:
    """为新任务分配编号并清除上一项任务的运行状态。"""
    return {
        "flight_request": "",
        "flight_draft": {},
        "missing_fields": [],
        "validation_errors": [],
        "pending_stage": "",
        "confirmed": False,
        "confirmation_input": "",
        "cancelled": False,
        "flight_result": {},
        "task_id": uuid4().hex,
        "task_revision": 1,
        "task_status": "collecting",
        "task_confirmed": False,
        "confirmed_draft": {},
        "changed_fields": [],
        "evaluation_revision": None,
        "evaluation_status": "not_started",
        "report_id": None,
    }


def _task_label(state: IntentState) -> str:
    task_no = state.get("task_no")
    name = f"任务{task_no:02d}" if task_no is not None else "当前任务"
    return f"{name} · 版本 {state['task_revision']}"


def _confirmed_status(state: IntentState) -> str:
    status = state.get("evaluation_status")
    if status == "completed":
        return "completed"
    if status in {"stale", "incomplete", "error"}:
        return "needs_reassessment"
    return "ready"


def _evaluation_status(result: dict[str, Any]) -> str:
    if result.get("status") == "error":
        return "error"
    report = result.get("final_report") or {}
    if (
        result.get("status") == "completed"
        and report
        and not report.get("pending_assessments")
        and not result.get("input_gaps")
        and not result.get("errors")
    ):
        return "completed"
    return "incomplete"


def start_task_update_node(state: IntentState) -> dict[str, Any]:
    baseline = state.get("confirmed_draft")
    if not baseline and not state.get("task_id") and state.get("confirmed"):
        # 第一阶段的检查点尚未保存任务编号和已确认快照。
        baseline = state.get("flight_draft")
    if not baseline:
        return {
            "route": "flight_task",
            "assistant_response": "当前没有可修改的已确认任务。请先提交并确认一项飞行任务。",
        }
    result = state.get("flight_result", {})
    return {
        "route": "flight_task",
        "task_id": state.get("task_id") or uuid4().hex,
        "task_revision": state.get("task_revision", 1),
        "confirmed_draft": baseline,
        "flight_draft": baseline,
        "evaluation_revision": state.get("evaluation_revision", 1 if result else None),
        "evaluation_status": state.get(
            "evaluation_status", _evaluation_status(result) if result else "not_started"
        ),
        "cancelled": False,
    }


def _extract_task_node(state: IntentState, extractor: Any) -> dict[str, Any]:
    if extractor is None:
        update = {
            "route": "flight_task",
            "assistant_response": "飞行任务参数提取器尚未配置；当前不会启动风险评估。",
            "missing_fields": list(FIELD_LABELS),
            "validation_errors": [],
        }
    else:
        update = extract_and_validate_flight_task(state, extractor)
    task_id = state.get("task_id") or uuid4().hex
    revision = state.get("task_revision", 1)
    update.update(task_id=task_id, task_revision=revision)
    label = _task_label({"task_id": task_id, "task_revision": revision})
    baseline = state.get("confirmed_draft")
    if update["missing_fields"] or update["validation_errors"]:
        status = "collecting"
    elif baseline and baseline == update.get("flight_draft"):
        update.update(
            task_status=_confirmed_status(state),
            pending_stage="unchanged",
            confirmed=True,
            task_confirmed=True,
            assistant_response=f"任务参数没有变化。{label}。如需修改，请说明字段和新值。",
        )
        return update
    else:
        status = "awaiting_confirmation"
    update.update(
        task_status=status,
        pending_stage=status,
        confirmed=False,
        task_confirmed=False,
        assistant_response=f"{update['assistant_response']}\n{label}",
    )
    if baseline and status == "awaiting_confirmation":
        update["assistant_response"] += "\n确认修改后版本将更新，已有的评估结果将失效。"
    return update


def _route_intake(state: IntentState) -> str:
    if state.get("pending_stage") == "unchanged":
        return "unchanged"
    if state.get("missing_fields") or state.get("validation_errors"):
        return "ask_missing"
    return "confirm"


def ask_missing_node(state: IntentState) -> dict[str, Any]:
    question = state.get("assistant_response", "请补充缺少或需要更正的任务信息。")
    reply = interrupt({
        "stage": "collecting",
        "question": question,
        "flight_draft": state.get("flight_draft", {}),
        "missing_fields": state.get("missing_fields", []),
        "validation_errors": state.get("validation_errors", []),
    })
    return {"user_input": str(reply), "pending_stage": "collecting"}


def _route_collection_reply(state: IntentState) -> str:
    return "cancel" if _is_cancelled(state.get("user_input", "")) else "extract"


def confirm_flight_node(state: IntentState) -> dict[str, Any]:
    reply = interrupt({
        "stage": "confirming",
        "question": state.get("assistant_response", "请确认飞行任务参数是否正确。"),
        "flight_draft": state.get("flight_draft", {}),
    })
    return {"confirmation_input": str(reply), "pending_stage": "confirming"}


def _route_confirmation(state: IntentState) -> str:
    reply = _normalize_reply(state.get("confirmation_input", ""))
    if reply in _CANCELLATIONS:
        return "cancel"
    if reply in _CONFIRMATIONS:
        return "confirmed"
    if reply in _REJECTIONS:
        return "ask_modification"
    return "apply_modification"


def ask_modification_node(_: IntentState) -> dict[str, Any]:
    return {
        "assistant_response": (
            "请说明需要修改的项目，例如执行时间、无人机型号、任务类型、当前电量或载荷重量；"
            "也可以回复“取消”。"
        )
    }


def wait_for_modification_node(state: IntentState) -> dict[str, Any]:
    reply = interrupt({
        "stage": "modifying",
        "question": state["assistant_response"],
        "flight_draft": state.get("flight_draft", {}),
    })
    return {"user_input": str(reply), "pending_stage": "collecting"}


def _route_modification_reply(state: IntentState) -> str:
    return "cancel" if _is_cancelled(state.get("user_input", "")) else "extract"


def apply_confirmation_correction(state: IntentState) -> dict[str, Any]:
    return {"user_input": state.get("confirmation_input", ""), "pending_stage": "collecting"}


def confirmed_node(state: IntentState) -> dict[str, Any]:
    draft = state["flight_draft"]
    baseline = state.get("confirmed_draft", {})
    changed_fields = [
        field for field in (*FIELD_LABELS, "payload_weight_g", "work_end")
        if baseline and baseline.get(field) != draft.get(field)
    ]
    revision = state.get("task_revision", 1)
    if changed_fields:
        revision += 1
    task_id = state.get("task_id") or uuid4().hex
    label = _task_label({"task_id": task_id, "task_revision": revision})
    response = f"任务参数已确认。{label}。"
    if changed_fields:
        response += "已更新任务版本，待重新评估。"
        if state.get("flight_result"):
            response += "旧评估结果已失效。"
    return {
        "confirmed": True,
        "pending_stage": "confirmed",
        "task_id": task_id,
        "task_revision": revision,
        "task_status": "needs_reassessment" if changed_fields else "ready",
        "task_confirmed": True,
        "confirmed_draft": draft.copy(),
        "changed_fields": changed_fields,
        "evaluation_revision": None,
        "evaluation_status": "stale" if changed_fields else "not_started",
        "report_id": None,
        "flight_result": {},
        "assistant_response": response + "没有启动风险评估。",
    }


def execute_confirmed_flight_node(
    state: IntentState,
    flight_executor: Any,
    history: TaskHistory | None = None,
    thread_id: str = "",
) -> dict[str, Any]:
    """Run the existing assessment graph only after explicit parameter confirmation."""
    # 现有流程每次确认版本只运行一次评估。用固定编号匹配检查点恢复时的重试。
    evaluation_id = f"{state['task_id']}:{state['task_revision']}"
    saved = history.get_evaluation(evaluation_id) if history is not None else None
    if saved is not None:
        result = saved["result_snapshot"]
        status = saved["evaluation_status"]
        report_id = saved["report_id"]
    else:
        inputs: dict[str, Any] = {}
        try:
            inputs = _flight_input(state)
            result = flight_executor.invoke(deepcopy(inputs))
            status = _evaluation_status(result)
        except Exception:
            status = "error"
            result = {
                "status": "error",
                "task_risk": {},
                "final_report": {"pending_assessments": ["flight_graph"]},
                "input_gaps": ["飞行评估流程执行失败，无法生成评估结论。"],
            }
        if result.get("status") == "completed" and status == "incomplete":
            result = {**result, "status": "incomplete"}
        report_id = uuid4().hex if status == "completed" else None
        if history is not None:
            saved = history.save_evaluation(
                thread_id,
                {
                    **state,
                    "flight_result": result,
                    "evaluation_status": status,
                    "task_status": "completed" if status == "completed" else "needs_reassessment",
                    "report_id": report_id,
                },
                evaluation_id,
                inputs,
            )
            result = saved["result_snapshot"]
            status = saved["evaluation_status"]
            report_id = saved["report_id"]
    note = ""
    if state.get("changed_fields"):
        note = "\n已有评估仅对应之前的版本，当前显示本版本的运行结果。"
    return {
        "confirmed": True,
        "pending_stage": "completed",
        "flight_result": result,
        "task_status": "completed" if status == "completed" else "needs_reassessment",
        "evaluation_revision": state["task_revision"],
        "evaluation_status": status,
        "report_id": report_id,
        "assistant_response": f"{_task_label(state)}{note}\n{_format_flight_result(result)}",
    }


def cancelled_node(state: IntentState) -> dict[str, Any]:
    if baseline := state.get("confirmed_draft"):
        return {
            "cancelled": True,
            "confirmed": True,
            "task_confirmed": True,
            "task_status": _confirmed_status(state),
            "pending_stage": "cancelled",
            "flight_draft": baseline,
            "missing_fields": [],
            "validation_errors": [],
            "assistant_response": f"本次修改已取消，保留{_task_label(state)}的已确认参数。",
        }
    return {
        "cancelled": True,
        "confirmed": False,
        "task_confirmed": False,
        "task_status": "cancelled",
        "pending_stage": "cancelled",
        "assistant_response": "本次飞行任务信息收集已取消，未启动风险评估。",
    }


def build_main_graph(
    classifier: Any,
    extractor: Any = None,
    checkpointer: Any = None,
    flight_executor: Any = None,
):
    """建立可续接的任务收集、修改和确认流程。"""
    history = TaskHistory(checkpointer.db_path) if isinstance(checkpointer, SQLiteCheckpointer) else None

    def confirm_and_archive(state: IntentState, config: RunnableConfig) -> dict[str, Any]:
        update = confirmed_node(state)
        if history is not None:
            old_label = _task_label(update)
            update["task_no"] = history.save_revision(
                config["configurable"]["thread_id"], update
            )
            update["assistant_response"] = update["assistant_response"].replace(
                old_label, _task_label(update)
            )
        return update

    def execute_and_archive(state: IntentState, config: RunnableConfig) -> dict[str, Any]:
        return execute_confirmed_flight_node(
            state, flight_executor, history, config["configurable"]["thread_id"]
        )

    builder = StateGraph(IntentState)
    builder.add_node("classify_intent", lambda state: classify_intent_node(state, classifier))
    builder.add_node("reset_turn", reset_turn_node)
    builder.add_node("start_task_update", start_task_update_node)
    builder.add_node("open_question", open_question_node)
    builder.add_node(
        "extract_flight",
        lambda state: _extract_task_node(state, extractor),
    )
    builder.add_node("ask_missing", ask_missing_node)
    builder.add_node("confirm_flight", confirm_flight_node)
    builder.add_node("ask_modification", ask_modification_node)
    builder.add_node("wait_for_modification", wait_for_modification_node)
    builder.add_node("apply_correction", apply_confirmation_correction)
    builder.add_node("confirmed", confirm_and_archive)
    if flight_executor is not None:
        builder.add_node("execute_flight", execute_and_archive)
    builder.add_node("cancelled", cancelled_node)
    builder.add_node("clarify", clarify_intent_node)

    builder.add_edge(START, "classify_intent")
    builder.add_edge("reset_turn", "extract_flight")
    builder.add_conditional_edges(
        "classify_intent",
        lambda state: state.get("intent", "ambiguous"),
        {
            "open_question": "open_question",
            "flight_task": "reset_turn",
            "task_update": "start_task_update",
            "ambiguous": "clarify",
        },
    )
    builder.add_conditional_edges(
        "start_task_update",
        lambda state: bool(state.get("confirmed_draft")),
        {True: "extract_flight", False: END},
    )
    builder.add_conditional_edges(
        "extract_flight",
        _route_intake,
        {"ask_missing": "ask_missing", "confirm": "confirm_flight", "unchanged": END},
    )
    builder.add_conditional_edges(
        "ask_missing",
        _route_collection_reply,
        {"extract": "extract_flight", "cancel": "cancelled"},
    )
    builder.add_conditional_edges(
        "confirm_flight",
        _route_confirmation,
        {
            "confirmed": "confirmed",
            "cancel": "cancelled",
            "ask_modification": "ask_modification",
            "apply_modification": "apply_correction",
        },
    )
    builder.add_edge("apply_correction", "extract_flight")
    builder.add_edge("ask_modification", "wait_for_modification")
    builder.add_conditional_edges(
        "wait_for_modification",
        _route_modification_reply,
        {"extract": "extract_flight", "cancel": "cancelled"},
    )
    if flight_executor is not None:
        builder.add_edge("confirmed", "execute_flight")
        builder.add_edge("execute_flight", END)
    else:
        builder.add_edge("confirmed", END)
    for node in ("open_question", "cancelled", "clarify"):
        builder.add_edge(node, END)

    return builder.compile(checkpointer=checkpointer or MemorySaver())
