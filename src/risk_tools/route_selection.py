"""展示能耗风险评估模块已作出的航线选择结论。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

_SUITABILITY_BY_RISK = {
    "低风险": "能满足当前飞行任务",
    "中风险": "能满足当前飞行任务",
    "高风险": "可能不满足当前飞行任务",
}
_ASSESSMENT_BY_ROUTE = {"R1": "r1_assessment", "R3": "r3_assessment"}


def select_route(original: Mapping[str, Any]) -> dict[str, Any]:
    """根据能耗节点的结果整理航线结论。"""
    if not isinstance(original, Mapping):
        raise RuntimeError("能耗风险评估返回异常：结果应为映射。")
    for field in ("recommended_route", "prohibited"):
        if field not in original:
            raise RuntimeError(f"能耗风险评估返回缺少字段：{field}。")

    route = original["recommended_route"]
    prohibited = original["prohibited"]
    if route is not None and route not in ("R1", "R3"):
        raise RuntimeError("能耗风险评估返回无效的推荐航线。")
    if not isinstance(prohibited, bool):
        raise RuntimeError("能耗风险评估返回无效的 prohibited 字段。")

    flight_allowed = not prohibited and route is not None
    if flight_allowed:
        assessment_key = _ASSESSMENT_BY_ROUTE[route]
        assessment = original.get(assessment_key)
        if not isinstance(assessment, Mapping):
            raise RuntimeError(f"能耗风险评估缺少有效的 {route} 航线评估。")
        risk_level = assessment.get("risk_level")
        if not isinstance(risk_level, str) or risk_level not in _SUITABILITY_BY_RISK:
            raise RuntimeError(f"能耗风险评估返回无效的 {assessment_key}.risk_level。")
        selected_route = route
        suitability = _SUITABILITY_BY_RISK[risk_level]
    else:
        selected_route = "禁止航行"
        risk_level = "达到强制禁飞条件"
        suitability = "不能满足当前飞行任务（强制禁飞）"

    return {
        "selected_route": selected_route,
        "risk_level": risk_level,
        "flight_suitability": suitability,
        "flight_allowed": flight_allowed,
        "original_energy_result": original,
    }


def run(data: dict[str, Any]) -> dict[str, Any]:
    """复用能耗节点结果并提供 StateGraph 的航线字段。"""
    energy = data.get("energy_result", {})
    if energy.get("status") != "success":
        return {
            "status": "error", "all_routes": [], "best_route": None,
            "risk_score": None, "reasons": ["缺少有效的能耗评估结果。"],
        }
    original = {key: value for key, value in energy.items() if key not in ("energy_status", "route_source")}
    original["status"] = energy["energy_status"]
    result = select_route(original)
    assessments = [energy[key] for key in ("r1_assessment", "r3_assessment") if energy.get(key)]
    selected = result["selected_route"]
    best = next((row for row in assessments if row["route"] == selected), None)
    return {
        **result, "status": "success", "all_routes": assessments, "best_route": best,
        "route_source": "预设航线",
    }
