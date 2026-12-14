"""StateGraph nodes that adapt shared state to independent assessment scripts."""
from __future__ import annotations

from typing import Any

from src.risk_tools import (
    comprehensive_assessment,
    energy_assessment,
    micro_weather_assessment,
    payload_assessment,
    route_selection,
    task_assessment,
    weather_assessment,
)
from src.workflows.flight_state import FlightState


def initialize_node(state: FlightState) -> dict[str, Any]:
    return {"status": "running", "errors": list(state.get("errors", []))}


def _run_tool(
    state: FlightState,
    tool: Any,
    output_key: str,
    inputs: dict[str, Any],
    label: str,
) -> dict[str, Any]:
    try:
        result = tool.run(inputs)
        if not isinstance(result, dict) or "status" not in result:
            raise TypeError("评估脚本必须返回含 status 字段的字典")
    except Exception as exc:
        result = {
            "status": "error",
            "risk_level": None,
            "risk_score": None,
            "reasons": [f"{label}节点执行失败：{type(exc).__name__}"],
            "test_mode": False,
        }
        return {
            output_key: result,
            "errors": [*state.get("errors", []), f"{label}节点执行失败"],
        }
    return {output_key: result}


def weather_node(state: FlightState) -> dict[str, Any]:
    uav = state.get("uav_params", {})
    model = uav.get("model")
    weather_model_names = {
        "DJI M4T": "M4T",
        "DJI M350 RTK": "M350 RTK",
        "DJI M400": "M400",
    }
    return _run_tool(state, weather_assessment, "weather_risk", {
        "weather_data": state.get("weather_data", {}),
        "uav_params": {**uav, "model": weather_model_names.get(model, model)},
        "task_params": state.get("task_params", {}),
    }, "气象评估")


def micro_weather_node(state: FlightState) -> dict[str, Any]:
    return _run_tool(state, micro_weather_assessment, "micro_weather_risk", {
        "sensor_data": state.get("sensor_data", {}),
        "task_params": state.get("task_params", {}),
    }, "微气象评估")


def payload_node(state: FlightState) -> dict[str, Any]:
    return _run_tool(state, payload_assessment, "payload_risk", {
        "uav_params": state.get("uav_params", {}),
        "task_params": state.get("task_params", {}),
    }, "载荷评估")


def energy_node(state: FlightState) -> dict[str, Any]:
    return _run_tool(state, energy_assessment, "energy_result", {
        "uav_params": state.get("uav_params", {}),
        "uav_status": state.get("uav_status", {}),
        "task_params": state.get("task_params", {}),
        "weather_data": state.get("weather_data", {}),
    }, "能耗评估")


def task_node(state: FlightState) -> dict[str, Any]:
    return _run_tool(state, task_assessment, "task_risk", {
        "uav_params": state.get("uav_params", {}),
        "task_params": state.get("task_params", {}),
    }, "任务评估")


def comprehensive_node(state: FlightState) -> dict[str, Any]:
    return _run_tool(state, comprehensive_assessment, "comprehensive_risk", {
        "weather_risk": state.get("weather_risk", {}),
        "micro_weather_risk": state.get("micro_weather_risk", {}),
        "payload_risk": state.get("payload_risk", {}),
        "energy_result": state.get("energy_result", {}),
        "task_risk": state.get("task_risk", {}),
    }, "综合风险评估")


def route_node(state: FlightState) -> dict[str, Any]:
    outputs = _run_tool(state, route_selection, "route_selection", {
        "task_params": state.get("task_params", {}),
        "route_candidates": state.get("route_candidates", []),
        "comprehensive_risk": state.get("comprehensive_risk", {}),
        "energy_result": state.get("energy_result", {}),
    }, "航线选择")
    result = outputs["route_selection"]
    outputs.update({
        "route_results": result.get("all_routes", []),
        "recommended_route": result.get("best_route"),
    })
    return outputs


def report_node(state: FlightState) -> dict[str, Any]:
    result_fields = (
        "weather_risk", "micro_weather_risk", "payload_risk", "energy_result",
        "task_risk", "comprehensive_risk", "route_selection",
    )
    pending = [
        field for field in result_fields
        if state.get(field, {}).get("status") != "success"
    ]
    status = "completed" if not pending and not state.get("errors") else "incomplete"
    report = {
        "status": status,
        "pending_assessments": pending,
        "errors": list(state.get("errors", [])),
        "message": (
            "所有已配置的评估步骤均完成。"
            if status == "completed"
            else "工作流已运行，但部分评估工具尚未实现或执行失败；未生成完整风险结论。"
        ),
    }
    return {"status": status, "final_report": report}
