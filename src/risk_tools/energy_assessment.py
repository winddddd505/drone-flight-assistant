"""无人机能耗风险评估；确定性计算，不依赖大语言模型或外部服务。"""
from __future__ import annotations

import math
from typing import Any

MAX_FLIGHT_DISTANCE_KM = {
    "M4T": 35.0,
    "M350 RTK": 26.0,
    "M400": 49.0,
}

# 按场景分别保留映射，源数据中的米数已统一换算为 km。
ROUTE_DISTANCES_KM = {
    "测绘": {"excel_scene": "测绘", "R1": 0.730, "R3": 0.295},
    "农业植保": {"excel_scene": "植保", "R1": 0.797, "R3": 0.299},
    "光伏巡检": {"excel_scene": "巡检", "R1": 0.540, "R3": 0.215},
}

RESERVE_BATTERY_PERCENT = 20.0
SAFETY_FORMULA_DENOMINATOR = 110.0


def _validate_inputs(drone_model: Any, scenario: Any, battery_percent: Any) -> float:
    """校验三个用户输入；错误时抛出带有明确原因的 ValueError。"""
    if not isinstance(drone_model, str) or not drone_model.strip():
        raise ValueError("无人机型号不能为空。")
    if drone_model not in MAX_FLIGHT_DISTANCE_KM:
        raise ValueError("不支持的无人机型号；可选：M4T、M350 RTK、M400。")

    if not isinstance(scenario, str) or not scenario.strip():
        raise ValueError("应用场景不能为空。")
    if scenario not in ROUTE_DISTANCES_KM:
        raise ValueError("不支持的应用场景；可选：测绘、农业植保、光伏巡检。")

    if battery_percent is None or isinstance(battery_percent, bool):
        raise ValueError("当前电池电量必须是 0% 至 100% 之间的数字。")
    try:
        battery = float(battery_percent)
    except (TypeError, ValueError):
        raise ValueError("当前电池电量必须是 0% 至 100% 之间的数字。") from None
    if not math.isfinite(battery):
        raise ValueError("当前电池电量必须是有限数字。")
    if battery < 0 or battery > 100:
        raise ValueError("当前电池电量超出范围；必须在 0% 至 100% 之间。")
    return battery


def calculate_safe_distance(max_distance_km: float, battery_percent: float) -> float:
    """按方案公式计算总任务可用航程，不重复扣除返航储备。"""
    # 按用户确认的能耗安全系数 1.1 使用分母 110。
    return max_distance_km * (battery_percent - RESERVE_BATTERY_PERCENT) / SAFETY_FORMULA_DENOMINATOR


def calculate_risk_percent(route_distance_km: float, safe_distance_km: float) -> float:
    """返回航程占用比例（百分数）。"""
    if safe_distance_km <= 0:
        raise ValueError("安全可用航程必须大于 0 才能计算风险比例。")
    return route_distance_km / safe_distance_km * 100.0


def classify_risk(risk_percent: float) -> str:
    """集中定义风险阈值；K >= 100% 归类为航程超限。"""
    if risk_percent < 0:
        raise ValueError("风险百分比不能小于 0。")
    if risk_percent <= 50.0:
        return "低风险"
    if risk_percent <= 80.0:
        return "中风险"
    # K >= 100% 时归类为航程超限。
    if risk_percent < 100.0:
        return "高风险"
    return "航程超限"


def assess_route(route_name: str, route_distance_km: float, safe_distance_km: float) -> dict[str, Any]:
    """计算单条航线的风险与是否满足硬性安全航程要求。"""
    risk_percent = calculate_risk_percent(route_distance_km, safe_distance_km)
    return {
        "route": route_name,
        "distance_km": route_distance_km,
        "risk_percent": risk_percent,
        "risk_percent_display": round(risk_percent, 2),
        "risk_level": classify_risk(risk_percent),
        "meets_safe_range": risk_percent < 100.0,
        # 高风险航线（K > 80%）不作为可执行航线；K >= 100% 同时属于航程超限。
        "prohibited": risk_percent > 80.0,
    }


def evaluate_energy_risk(drone_model: Any, scenario: Any, battery_percent: Any) -> dict[str, Any]:
    """评估 R1，并按 OR 触发条件决定是否重新评估 R3。"""
    battery = _validate_inputs(drone_model, scenario, battery_percent)
    original_battery: Any = battery_percent
    try:
        original_battery = float(battery_percent)
    except (TypeError, ValueError):
        pass

    result: dict[str, Any] = {
        "inputs": {
            "drone_model": drone_model,
            "scenario": scenario,
            "battery_percent": original_battery,
        },
        "max_flight_distance_km": MAX_FLIGHT_DISTANCE_KM[drone_model],
        "scenario_mapping": dict(ROUTE_DISTANCES_KM[scenario]),
        "reserve_battery_percent": RESERVE_BATTERY_PERCENT,
        "safety_formula_denominator": SAFETY_FORMULA_DENOMINATOR,
        "safe_distance_km": None,
        "r1_assessment": None,
        "r3_assessment": None,
        "r3_triggered": False,
        "r3_trigger_reasons": [],
        "recommended_route": None,
        "meets_safe_range": False,
        "prohibited": True,
        "status": "禁止起飞",
        "message": "",
        "rule_notes": [
            "安全航程公式分母为 110，对应能耗安全系数 1.1。",
            "K >= 100% 时判定航程超限、不满足安全航程要求并禁止执行。",
            "高风险（K > 80%）航线也禁止执行；R1 高风险会触发 R3，R3 仍高风险时任务禁止执行。",
        ],
    }

    if battery <= RESERVE_BATTERY_PERCENT:
        result["message"] = "当前电量小于或等于 20%，禁止起飞；未进行航线风险计算。"
        return result

    safe_distance = calculate_safe_distance(MAX_FLIGHT_DISTANCE_KM[drone_model], battery)
    result["safe_distance_km"] = safe_distance
    r1_distance = ROUTE_DISTANCES_KM[scenario]["R1"]
    r1 = assess_route("R1", r1_distance, safe_distance)
    result["r1_assessment"] = r1

    trigger_reasons = []
    if r1["risk_percent"] > 80.0:
        trigger_reasons.append("R1 风险值大于 80%")
    if r1_distance >= safe_distance:
        trigger_reasons.append("R1 航线距离达到或超过安全可用航程")

    if trigger_reasons:
        r3 = assess_route("R3", ROUTE_DISTANCES_KM[scenario]["R3"], safe_distance)
        result.update({
            "r3_assessment": r3,
            "r3_triggered": True,
            "r3_trigger_reasons": trigger_reasons,
            "recommended_route": "R3",
            "meets_safe_range": r3["meets_safe_range"],
            "prohibited": r3["prohibited"],
            "status": (
                "禁止执行" if r3["prohibited"] else
                "可按风险提示评估执行"
            ),
            "message": (
                "R1 触发备用航线条件，但 R3 超过安全可用航程，任务不满足安全航程要求，禁止执行。"
                if r3["risk_percent"] >= 100.0 else
                "R1 触发备用航线条件，但 R3 仍为高风险（K > 80%），禁止执行。"
                if r3["risk_percent"] > 80.0 else
                "R1 触发备用航线条件，已重新评估 R3；请结合 R3 风险等级及电量提示判断。"
            ),
        })
    else:
        result.update({
            "recommended_route": "R1",
            "meets_safe_range": r1["meets_safe_range"],
            "prohibited": r1["prohibited"],
            "status": "禁止执行" if r1["prohibited"] else "可按风险提示评估执行",
            "message": (
                "R1 超过安全可用航程，禁止执行。"
                if r1["prohibited"] else
                "R1 为中风险，请注意电量。"
                if r1["risk_level"] == "中风险" else
                "R1 为低风险；本结果是航程风险计算，不等同于飞行许可。"
            ),
        })
    return result


_MODEL_NAMES = {"DJI M4T": "M4T", "DJI M350 RTK": "M350 RTK", "DJI M400": "M400"}
_SCENARIO_NAMES = {
    "场区测绘": "测绘",
    "光伏组件与阵列运行巡检": "光伏巡检",
    "巡检": "光伏巡检",
    "植保": "农业植保",
}


def run(data: dict[str, Any]) -> dict[str, Any]:
    """将已确认的任务参数映射到原版能耗计算。"""
    task = data.get("task_params", {})
    model = data.get("uav_params", {}).get("model") or task.get("drone_model")
    scenario = task.get("scenario") or task.get("mission_type")
    battery = data.get("uav_status", {}).get("battery_percent")
    try:
        result = evaluate_energy_risk(
            _MODEL_NAMES.get(model, model), _SCENARIO_NAMES.get(scenario, scenario), battery
        )
    except (TypeError, ValueError, OverflowError) as exc:
        return {"status": "error", "risk_score": None, "reasons": [str(exc)]}
    return {**result, "energy_status": result["status"], "status": "success", "route_source": "预设航线"}
