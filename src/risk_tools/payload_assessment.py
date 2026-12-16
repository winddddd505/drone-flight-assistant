"""按项目规则评估无人机载荷利用率。"""

import math
from typing import Any

MAX_PAYLOADS_G = {"DJI M4T": 200.0, "DJI M350 RTK": 2700.0, "DJI M400": 6000.0}
DISCLAIMER = "本结果仅用于项目载荷评估，不代表飞行许可或整体飞行安全结论。"


def run(data: dict[str, Any]) -> dict[str, Any]:
    """从 StateGraph 的任务参数读取载荷重量（克）。"""
    task = data.get("task_params", {})
    model = data.get("uav_params", {}).get("model") or task.get("drone_model")
    raw_weight = task.get("payload_weight_g")
    if not isinstance(model, str) or model.strip() not in MAX_PAYLOADS_G:
        return _unavailable("缺少无人机型号或型号不受支持。")
    if raw_weight is None:
        return _unavailable("缺少载荷重量，无法评估。")
    if isinstance(raw_weight, bool):
        return _unavailable("载荷重量必须是有效数字（单位为克）。")
    try:
        weight = float(raw_weight)
    except (TypeError, ValueError, OverflowError):
        return _unavailable("载荷重量必须是有效数字（单位为克）。")
    if not math.isfinite(weight) or weight < 0:
        return _unavailable("载荷重量必须是有限的非负数。")
    model = model.strip()
    maximum = MAX_PAYLOADS_G[model]
    utilization = weight / maximum * 100
    if not math.isfinite(utilization):
        return _unavailable("载荷利用率超出可计算范围。")

    if utilization <= 50:
        level, description = "低风险", "载荷利用率不超过 50%。"
    elif utilization <= 70:
        level, description = "中风险", "载荷利用率大于 50% 且不超过 70%。"
    elif utilization <= 100:
        level, description = "高风险", "载荷利用率大于 70% 且不超过 100%，需复核。"
    else:
        level, description = "硬性不满足", "实际载荷超过项目规则设定的最大载荷。"

    return {
        "status": "success",
        "drone_model": model,
        "scenario": task.get("scenario") or task.get("application_scenario"),
        "actual_weight_g": weight,
        "max_payload_g": maximum,
        "utilization_percent": round(utilization, 2),
        "risk_level": level,
        "risk_score": None,
        "description": description,
        "reasons": [description],
        "disclaimer": DISCLAIMER,
    }


def _unavailable(reason: str) -> dict[str, Any]:
    return {
        "status": "error",
        "risk_level": None,
        "risk_score": None,
        "reasons": [reason],
        "disclaimer": DISCLAIMER,
    }
