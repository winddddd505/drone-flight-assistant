"""Top-level chat workflow with resumable task collection and confirmation."""
from __future__ import annotations

import re
from typing import Any

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from src.workflows.flight_intake import extract_and_validate_flight_task
from src.workflows.intent_nodes import (
    clarify_intent_node,
    classify_intent_node,
    open_question_node,
)
from src.workflows.intent_state import IntentState


def _flight_input(state: IntentState) -> dict[str, Any]:
    draft = state["flight_draft"]
    return {
        "user_input": state.get("flight_request", state.get("user_input", "")),
        "task_params": {
            "execution_time": draft["execution_time"],
            "mission_type": draft["mission_type"],
            "scenario": draft["application_scenario"],
            "drone_model": draft["uav_model"],
        },
        "uav_params": {"model": draft["uav_model"]},
        "uav_status": {"battery_percent": draft["battery_percent"]},
        "weather_data": {},
        "sensor_data": {},
        "route_candidates": [],
        "input_gaps": [
            "未提供作业地点或城市，无法查询作业时段天气。",
            "尚无设备性能参数库，不能计算可靠的设备能力与能耗。",
            "未提供现场微气象数据和候选航线。",
        ],
        "errors": [],
    }


def _format_flight_result(result: dict[str, Any]) -> str:
    lines = ["已按确认的任务参数运行现有飞行 StateGraph。"]
    task = result.get("task_risk", {})
    if task.get("status") == "success":
        lines.append(
            f"任务适配度：{task['suitability']}%（{task['suitability_level']}），"
            f"应用场景：{task['scenario']}。"
        )
    report = result.get("final_report", {})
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
    """Clear a prior terminal task before handling a new user turn."""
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
    }


def _route_intake(state: IntentState) -> str:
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
            "请说明需要修改的项目，例如执行时间、无人机型号、任务类型或当前电量；"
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


def confirmed_node(_: IntentState) -> dict[str, Any]:
    return {
        "confirmed": True,
        "pending_stage": "confirmed",
        "assistant_response": (
            "任务参数已确认。本阶段尚未接入飞行评估流程，因此没有启动风险评估。"
        ),
    }


def execute_confirmed_flight_node(
    state: IntentState, flight_executor: Any
) -> dict[str, Any]:
    """Run the existing assessment graph only after explicit parameter confirmation."""
    try:
        result = flight_executor.invoke(_flight_input(state))
    except Exception:
        result = {
            "status": "error",
            "task_risk": {},
            "final_report": {"pending_assessments": ["flight_graph"]},
            "input_gaps": ["飞行评估流程执行失败，无法生成评估结论。"],
        }
    return {
        "confirmed": True,
        "pending_stage": "completed",
        "flight_result": result,
        "assistant_response": _format_flight_result(result),
    }


def cancelled_node(_: IntentState) -> dict[str, Any]:
    return {
        "cancelled": True,
        "confirmed": False,
        "pending_stage": "cancelled",
        "assistant_response": "本次飞行任务信息收集已取消，未启动风险评估。",
    }


def build_main_graph(
    classifier: Any,
    extractor: Any = None,
    checkpointer: Any = None,
    flight_executor: Any = None,
):
    """Build chat routing and resumable flight intake; never runs risk assessment."""
    builder = StateGraph(IntentState)
    builder.add_node("classify_intent", lambda state: classify_intent_node(state, classifier))
    builder.add_node("reset_turn", reset_turn_node)
    builder.add_node("open_question", open_question_node)
    builder.add_node(
        "extract_flight",
        lambda state: extract_and_validate_flight_task(state, extractor)
        if extractor is not None
        else {
            "route": "flight_task",
            "assistant_response": "飞行任务参数提取器尚未配置；当前不会启动风险评估。",
            "missing_fields": ["execution_time", "uav_model", "mission_type", "battery_percent"],
            "validation_errors": [],
        },
    )
    builder.add_node("ask_missing", ask_missing_node)
    builder.add_node("confirm_flight", confirm_flight_node)
    builder.add_node("ask_modification", ask_modification_node)
    builder.add_node("wait_for_modification", wait_for_modification_node)
    builder.add_node("apply_correction", apply_confirmation_correction)
    builder.add_node("confirmed", confirmed_node)
    if flight_executor is not None:
        builder.add_node(
            "execute_flight",
            lambda state: execute_confirmed_flight_node(state, flight_executor),
        )
    builder.add_node("cancelled", cancelled_node)
    builder.add_node("clarify", clarify_intent_node)

    builder.add_edge(START, "reset_turn")
    builder.add_edge("reset_turn", "classify_intent")
    builder.add_conditional_edges(
        "classify_intent",
        lambda state: state.get("intent", "ambiguous"),
        {
            "open_question": "open_question",
            "flight_task": "extract_flight",
            "ambiguous": "clarify",
        },
    )
    builder.add_conditional_edges(
        "extract_flight",
        _route_intake,
        {"ask_missing": "ask_missing", "confirm": "confirm_flight"},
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
