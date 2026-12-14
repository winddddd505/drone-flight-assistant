"""基于固定参考表评估无人机对应用场景的任务适配度。"""
from __future__ import annotations

from typing import Any

SUITABILITY_TABLE: dict[str, dict[str, int]] = {
    "场区测绘": {"DJI M4T": 60, "DJI M350 RTK": 92, "DJI M400": 78},
    "农业植保": {"DJI M4T": 0, "DJI M350 RTK": 55, "DJI M400": 55},
    "光伏组件与阵列运行巡检": {
        "DJI M4T": 92,
        "DJI M350 RTK": 93,
        "DJI M400": 92,
    },
}

SUPPORTED_DRONES = ("DJI M4T", "DJI M350 RTK", "DJI M400")
SUPPORTED_SCENARIOS = tuple(SUITABILITY_TABLE)
DESCRIPTIONS = {
    "高适配": "该无人机对当前应用场景具有较高适配度。",
    "中适配": "该无人机对当前应用场景具有一定适配度。",
    "低适配": "该无人机对当前应用场景的适配度较低。",
    "硬性约束": "根据当前项目设定，该无人机不推荐用于此应用场景。",
}
HIGH_SUITABILITY_NOTE = "该适配度为固定参考值，实际任务仍需核实设备配置、载荷和作业条件。"
DISCLAIMER = "适配度评估不代表飞行许可、空域审批或实际作业安全认证。"


class SuitabilityError(ValueError):
    """输入的无人机型号或应用场景不合法。"""


def _validate_text(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SuitabilityError(f"{field_name}不能为空")
    return value.strip()


def get_suitability(drone_model: str, scenario: str) -> int:
    """查询固定适配度百分比。"""
    drone_model = _validate_text(drone_model, "无人机型号")
    scenario = _validate_text(scenario, "应用场景")
    if drone_model not in SUPPORTED_DRONES:
        raise SuitabilityError(
            f"不支持的无人机型号：{drone_model}。可选：{'、'.join(SUPPORTED_DRONES)}"
        )
    if scenario not in SUITABILITY_TABLE:
        raise SuitabilityError(
            f"不支持的应用场景：{scenario}。可选：{'、'.join(SUPPORTED_SCENARIOS)}"
        )
    return SUITABILITY_TABLE[scenario][drone_model]


def get_suitability_level(suitability: int) -> str:
    """根据固定适配度返回适配等级。"""
    if isinstance(suitability, bool) or not isinstance(suitability, int):
        raise SuitabilityError("适配度必须是整数")
    if not 0 <= suitability <= 100:
        raise SuitabilityError("适配度必须在0到100之间")
    if suitability == 0:
        return "硬性约束"
    if suitability >= 85:
        return "高适配"
    if suitability >= 70:
        return "中适配"
    if suitability >= 40:
        return "低适配"
    raise SuitabilityError("固定适配度表中不应出现1%到39%的数值")


def evaluate_task(drone_model: str, scenario: str) -> dict[str, Any]:
    """按固定表评估指定机型和应用场景。"""
    drone_model = _validate_text(drone_model, "无人机型号")
    scenario = _validate_text(scenario, "应用场景")
    suitability = get_suitability(drone_model, scenario)
    level = get_suitability_level(suitability)
    description = DESCRIPTIONS[level]
    if level == "高适配":
        description += HIGH_SUITABILITY_NOTE
    return {
        "drone_model": drone_model,
        "scenario": scenario,
        "suitability": suitability,
        "suitability_level": level,
        "description": description,
        "disclaimer": DISCLAIMER,
    }


def run(data: dict[str, Any]) -> dict[str, Any]:
    """StateGraph 入口，读取机型和场景并返回任务适配度结果。"""
    if not isinstance(data, dict):
        return {"status": "error", "reasons": ["评估输入必须是字典"]}
    uav = data.get("uav_params", {})
    task = data.get("task_params", {})
    if not isinstance(uav, dict) or not isinstance(task, dict):
        return {"status": "error", "reasons": ["无人机参数和任务参数必须是字典"]}
    drone_model = uav.get("model") or task.get("drone_model")
    scenario = task.get("scenario") or task.get("application_scenario")
    try:
        result = evaluate_task(drone_model, scenario)
    except SuitabilityError as exc:
        return {"status": "error", "reasons": [str(exc)], "disclaimer": DISCLAIMER}
    return {"status": "success", **result}
