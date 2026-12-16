"""Standalone drone comprehensive risk assessment (standard-library only).

Run ``python comprehensive_risk.py input.json`` or add ``--format json``.
The scoring rules are an internal reference model, not flight authorization.
"""
from __future__ import annotations

import math
from collections.abc import Mapping
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

DRONE_MODELS = ("M350 RTK", "M400", "M4T")
WEIGHTS = {"weather": 0.30, "energy": 0.30, "payload": 0.20, "task_adaptation": 0.20}
SEVERITY = {"wind_speed": 5, "visibility": 4, "rainfall": 3, "temperature": 2, "humidity": 1}
WEATHER_LABELS = {
    "wind_speed": "平均风速", "temperature": "气温", "humidity": "相对湿度",
    "visibility": "能见度", "rainfall": "降雨量",
}
WEATHER_UNITS = {
    "wind_speed": "m/s", "temperature": "℃", "humidity": "%",
    "visibility": "km", "rainfall": "mm/h",
}
REQUIRED_WEATHER = tuple(WEATHER_LABELS)
DISCLAIMER = "本结果依据本脚本内置标准计算，不是飞行许可、空域审批或实际作业安全认证。"


class InputError(ValueError):
    """Input is malformed, missing, or outside the physical input domain."""


class UndefinedRule(ValueError):  # noqa: N818 - 沿用原版评分脚本的异常名
    """The supplied value is outside a range defined by the supplied rules."""


def _number(value: Any, name: str, *, minimum: float | None = None,
            maximum: float | None = None) -> float:
    if value is None or isinstance(value, bool):
        raise InputError(f"{name}缺失或不是有效数字")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise InputError(f"{name}必须是有效数字") from None
    if not math.isfinite(number):
        raise InputError(f"{name}必须是有限数字")
    if minimum is not None and number < minimum:
        raise InputError(f"{name}不能小于 {minimum:g}")
    if maximum is not None and number > maximum:
        raise InputError(f"{name}不能大于 {maximum:g}")
    return number


def _round_half_up(value: float | Decimal) -> int:
    return int(Decimal(str(value)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _risk_level(score: int | float | None) -> str:
    if score is None:
        return "无法评估"
    if score <= 3:
        return "低风险"
    if score <= 6:
        return "中风险"
    return "高风险"


def _single_risk_level(score: int | None) -> str:
    if score is None:
        return "未评分（超出评分区间）"
    if score <= 6:
        return "低风险"
    if score <= 12:
        return "中风险"
    return "高风险"


def _weather_likelihood(metric: str, value: float, model: str) -> tuple[int | None, str]:
    """Return likelihood and its matched interval, or None when not specified."""
    if metric == "wind_speed":
        ranges = ((0, 6, 1, "0≤x＜6"), (6, 8, 2, "6≤x＜8"),
                  (8, 10, 3, "8≤x＜10"), (10, 11, 4, "10≤x＜11"),
                  (11, 12, 5, "11≤x＜12"))
        for low, high, score, label in ranges:
            if low <= value < high:
                return score, label
        return None, "x≥12，达到强制禁飞阈值且无评分区间"
    if metric == "temperature":
        # Ordered as disjoint bands to preserve every closed/open endpoint.
        bands = ((-5, 35, True, True, 1, "-5≤x≤35"),
                 (-10, -5, True, False, 2, "-10≤x＜-5"),
                 (35, 40, False, True, 2, "35＜x≤40"),
                 (-15, -10, True, False, 3, "-15≤x＜-10"),
                 (40, 45, False, True, 3, "40＜x≤45"),
                 (-18, -15, True, False, 4, "-18≤x＜-15"),
                 (45, 48, False, True, 4, "45＜x≤48"),
                 (-20, -18, True, False, 5, "-20≤x＜-18"),
                 (48, 50, False, True, 5, "48＜x≤50"))
        for low, high, include_low, include_high, score, label in bands:
            lower_ok = value >= low if include_low else value > low
            upper_ok = value <= high if include_high else value < high
            if lower_ok and upper_ok:
                return score, label
        return None, "x＜-20 或 x＞50，达到强制禁飞阈值且无评分区间"
    if metric == "humidity":
        ranges = ((0, 60, 1, "0≤x＜60"), (60, 70, 2, "60≤x＜70"),
                  (70, 80, 3, "70≤x＜80"), (80, 90, 4, "80≤x＜90"),
                  (90, 95, 5, "90≤x＜95"))
        for low, high, score, label in ranges:
            if low <= value < high:
                return score, label
        return None, "x≥95，达到强制禁飞阈值且无评分区间"
    if metric == "visibility":
        ranges = ((15, math.inf, 1, "x≥15"), (12, 15, 2, "12≤x＜15"),
                  (9, 12, 3, "9≤x＜12"), (7, 9, 4, "7≤x＜9"),
                  (5, 7, 5, "5≤x＜7"))
        for low, high, score, label in ranges:
            if low <= value < high:
                return score, label
        return None, "x＜5，达到强制禁飞阈值且无评分区间"
    if metric == "rainfall":
        if model == "M4T":
            if value == 0:
                return 1, "x=0（M4T降雨不计入综合值）"
            return None, "x＞0，M4T强制禁飞；降雨不参与综合风险值"
        ranges = ((0, 4, 1, "0≤x＜4"), (4, 8, 2, "4≤x＜8"),
                  (8, 12, 3, "8≤x＜12"), (12, 14, 4, "12≤x＜14"),
                  (14, 16, 5, "14≤x≤16"))
        for low, high, score, label in ranges:
            if low <= value < high or (high == 16 and value == 16):
                return score, label
        return None, "x＞16，超出评分区间且达到强制禁飞阈值"
    raise ValueError(f"不支持的气象指标：{metric}")


def _weather_no_fly(metric: str, value: float, model: str) -> str | None:
    label, unit = WEATHER_LABELS[metric], WEATHER_UNITS[metric]
    if metric == "wind_speed" and value >= 12:
        return f"{label} {value:g}{unit} ≥ 12{unit}"
    if metric == "temperature" and (value < -20 or value > 50):
        return f"{label} {value:g}{unit} 超出[-20, 50]℃"
    if metric == "humidity" and value >= 95:
        return f"{label} {value:g}{unit} ≥ 95%"
    if metric == "visibility" and value < 5:
        return f"{label} {value:g}{unit} ＜ 5{unit}"
    rain_limit = 0 if model == "M4T" else 16
    if metric == "rainfall" and value > rain_limit:
        limit_text = ">0" if model == "M4T" else ">16"
        return f"{label} {value:g}{unit} {limit_text}{unit}（{model}标准）"
    return None


def _partial_weather_no_fly(model: str, weather: dict[str, Any]) -> list[str]:
    """Keep confirmed no-fly triggers even if a different weather field is bad/missing."""
    bounds = {"wind_speed": (0, None), "temperature": (None, None),
              "humidity": (0, 100), "visibility": (0, None), "rainfall": (0, None)}
    reasons = []
    for key in REQUIRED_WEATHER:
        if key not in weather:
            continue
        low, high = bounds[key]
        try:
            value = _number(weather[key], f"weather.{key}", minimum=low, maximum=high)
        except InputError:
            continue
        reason = _weather_no_fly(key, value, model)
        if reason:
            reasons.append(reason)
    return reasons


def _normalize_weather(index: float) -> int:
    x = Decimal(str(index))
    if x < 0 or x > 100:
        raise UndefinedRule("气象综合风险指数必须在0%到100%之间")
    if x <= 33:
        raw = Decimal(1) + Decimal(2) * x / Decimal(33)
    elif x <= 66:
        raw = Decimal(4) + Decimal(2) * (x - Decimal(33)) / Decimal(33)
    else:
        raw = Decimal(7) + Decimal(3) * (x - Decimal(66)) / Decimal(34)
    return _round_half_up(raw)


def _weather_assessment(model: str, weather: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    bounds = {"wind_speed": (0, None), "temperature": (None, None),
              "humidity": (0, 100), "visibility": (0, None), "rainfall": (0, None)}
    values: dict[str, float] = {}
    for key in REQUIRED_WEATHER:
        low, high = bounds[key]
        values[key] = _number(weather.get(key), f"weather.{key}", minimum=low, maximum=high)

    reasons = [reason for key, value in values.items()
               if (reason := _weather_no_fly(key, value, model)) is not None]
    items, included_scores = [], []
    score_complete = True
    for key in REQUIRED_WEATHER:
        value = values[key]
        likelihood, interval = _weather_likelihood(key, value, model)
        severity = SEVERITY[key]
        score = likelihood * severity if likelihood is not None else None
        included = not (model == "M4T" and key == "rainfall")
        if included:
            if score is None:
                score_complete = False
            else:
                included_scores.append(score)
        items.append({
            "metric": key, "label": WEATHER_LABELS[key], "value": value,
            "unit": WEATHER_UNITS[key], "likelihood": likelihood,
            "severity": severity, "risk_score": score,
            "risk_level": _single_risk_level(score), "matched_interval": interval,
            "forced_no_fly": _weather_no_fly(key, value, model) is not None,
            "included_in_total": included,
        })
    max_total = 60 if model == "M4T" else 75
    score_sum = sum(included_scores) if score_complete else None
    index = score_sum / max_total * 100 if score_sum is not None else None
    level = ("低风险" if index is not None and index <= 33 else
             "中风险" if index is not None and index <= 66 else
             "高风险" if index is not None else "无法评估（存在未定义评分区间）")
    return ({
        "drone_model": model,
        "evaluation_standard": "标准二" if model == "M4T" else "标准一",
        "metrics": items, "risk_score_sum": score_sum,
        "maximum_risk_score": max_total, "risk_index_percent": index,
        "risk_level": level,
        "standardized_risk_score": _normalize_weather(index) if index is not None else None,
        "risk_index_complete": score_complete,
    }, reasons)


# 航线选择由独立的“航线选择.py”模块完成。
# 本综合风险脚本不导入能耗模块、不计算航线，也不自行选择 R1/R3；
# 它只接收 route_selection 模块的完整返回对象，并适配其原始能耗评估结果。

def _adapt_route_selection_result(route_selection: dict[str, Any]) -> dict[str, Any]:
    """适配独立航线选择模块结果，不重复执行能耗评估或航线选择。"""
    if not isinstance(route_selection, dict):
        raise InputError("缺少 route_selection 对象；请先运行独立航线选择模块")
    original = route_selection.get("original_energy_result")
    if not isinstance(original, dict):
        raise InputError("route_selection.original_energy_result 缺失或格式无效")
    inputs = original.get("inputs")
    if not isinstance(inputs, dict):
        raise InputError("航线选择结果缺少原始能耗输入信息")
    for key in ("scenario", "battery_percent", "drone_model"):
        if key not in inputs:
            raise InputError(f"航线选择结果缺少原始能耗字段：{key}")
    selected_route = route_selection.get("selected_route")
    if selected_route not in ("R1", "R3", "禁止航行"):
        raise InputError("route_selection.selected_route 必须为 R1、R3 或禁止航行")
    if not isinstance(route_selection.get("flight_allowed"), bool):
        raise InputError("route_selection.flight_allowed 必须为布尔值")
    if route_selection["flight_allowed"] and selected_route != original.get("recommended_route"):
        raise InputError("航线选择模块的 selected_route 与能耗原始结果的 recommended_route 不一致")
    if not route_selection["flight_allowed"] and selected_route != "禁止航行":
        raise InputError("航线选择模块判定不可执行时，selected_route 必须为禁止航行")

    # 选中路线的能耗占用率以能耗原始结果中的推荐路线为准。
    # “禁止航行”是执行结论，不会抹掉此前实际评估过的 R1/R3 数据。
    evaluated_route = original.get("recommended_route")
    assessment_key = {"R1": "r1_assessment", "R3": "r3_assessment"}.get(evaluated_route)
    selected_assessment = original.get(assessment_key) if assessment_key else None
    occupancy = selected_assessment.get("risk_percent") if isinstance(selected_assessment, dict) else None
    risk_level = selected_assessment.get("risk_level") if isinstance(selected_assessment, dict) else "无法评估"
    battery = _number(inputs.get("battery_percent"), "route_selection.original_energy_result.inputs.battery_percent",
                      minimum=0, maximum=100)

    result = dict(original)
    result.update({
        "selected_route": selected_route,
        "recommended_route": selected_route,
        "evaluated_route": evaluated_route,
        "route_selection_risk_level": route_selection.get("risk_level"),
        "flight_suitability": route_selection.get("flight_suitability"),
        "flight_allowed": route_selection["flight_allowed"],
        "route_occupancy_percent": occupancy,
        "risk_level": risk_level,
        "standardized_risk_score": None,
        "rule_notes": [
            "最终航线结论由独立航线选择模块提供。",
            "综合风险模块仅读取该模块携带的原始能耗评估结果，不重新计算航线或选择 R1/R3。",
        ],
    })
    if battery <= 20:
        result["forced_no_fly_reason"] = "当前电池电量小于或等于20%"
    if occupancy is not None:
        try:
            result["standardized_risk_score"] = _normalize_energy(occupancy)
        except UndefinedRule as exc:
            result["rule_note"] = str(exc)
    return result

def _normalize_energy(occupancy: float) -> int:
    x = Decimal(str(occupancy))
    if x < 0:
        raise InputError("energy.route_occupancy不能为负数")
    if x <= 50:
        raw = Decimal(1) + Decimal(2) * x / Decimal(50)
    elif x <= 80:
        raw = Decimal(4) + Decimal(2) * (x - Decimal(50)) / Decimal(30)
    elif x < 100:
        raw = Decimal(7) + Decimal(3) * (x - Decimal(80)) / Decimal(20)
    else:
        raise UndefinedRule(f"航程占用比例 K={occupancy:g}%：K≥100%的标准未定义")
    return _round_half_up(raw)


def _normalize_payload(utilization: float) -> int:
    x = Decimal(str(utilization))
    if x < 0:
        raise InputError("payload.load_utilization不能为负数")
    if x <= 50:
        raw = Decimal(1) + Decimal(2) * x / Decimal(50)
    elif x <= 70:
        raw = Decimal(4) + Decimal(2) * (x - Decimal(50)) / Decimal(20)
    elif x <= 100:
        raw = Decimal(7) + Decimal(3) * (x - Decimal(70)) / Decimal(30)
    else:
        raise UndefinedRule(f"载荷利用率={utilization:g}%：超过100%的标准未定义")
    return _round_half_up(raw)


def _normalize_task_adaptation(score: int | float) -> int:
    x = Decimal(str(score))
    if x < 40:
        raise UndefinedRule(f"任务适配度={score}：低于40分的风险标准未定义")
    if x > 100:
        raise UndefinedRule(f"任务适配度={score}：高于100分的风险标准未定义")
    if x <= 69:
        raw = Decimal(10) - Decimal(3) * (x - Decimal(40)) / Decimal(29)
    elif 70 <= x <= 84:
        raw = Decimal(6) - Decimal(2) * (x - Decimal(70)) / Decimal(14)
    elif x >= 85:
        raw = Decimal(3) - Decimal(2) * (x - Decimal(85)) / Decimal(15)
    else:
        raise UndefinedRule(f"任务适配度={score}：69至70或84至85之间的标准未定义")
    return _round_half_up(raw)


def _base_result(input_data: Any, model: Any, status: str,
                 reasons: list[str]) -> dict[str, Any]:
    return {
        "input_data": input_data, "drone_model": model,
        "weather_assessment": None, "micro_weather_assessment": input_data.get("micro_weather") if isinstance(input_data, dict) else None,
        "energy_assessment": None, "route_selection": input_data.get("route_selection") if isinstance(input_data, dict) else None,
        "module_results": {},
        "comprehensive_risk": {
            "risk_score": None, "risk_level": "无法评估",
            "final_status": "评估不完整", "risk_nature": "数据不足或规则未定义",
            "weighted_contributions": {},
        },
        "forced_no_fly": False, "forced_no_fly_reasons": [],
        "assessment_status": status,
        "evaluation_standard": {
            "weather": "标准二" if model == "M4T" else
                       "标准一" if model in DRONE_MODELS else None,
            "module_weights": WEIGHTS.copy(),
        },
        "reasons": reasons, "disclaimer": DISCLAIMER,
    }


def evaluate_risk(input_data: Any) -> dict[str, Any]:
    """Evaluate input and return a single object for both report and JSON output."""
    if not isinstance(input_data, dict):
        return _base_result(input_data, None, "评估不完整", ["输入根节点必须是 JSON 对象"])
    model = input_data.get("drone_model")
    if model not in DRONE_MODELS:
        return _base_result(input_data, model, "评估不完整", [
            "drone_model必须为 M350 RTK、M400 或 M4T",
        ])
    for section in ("weather", "payload", "task_adaptation"):
        if not isinstance(input_data.get(section), dict):
            return _base_result(input_data, model, "评估不完整", [f"缺少对象字段：{section}"])
    weather = input_data["weather"]
    missing = [f"weather.{key}" for key in REQUIRED_WEATHER if key not in weather]
    if not isinstance(input_data.get("route_selection"), dict):
        missing.append("route_selection（航线选择模块完整返回结果）")
    for section, field in (("payload", "load_utilization"), ("task_adaptation", "score")):
        if field not in input_data[section]:
            missing.append(f"{section}.{field}")
    if missing:
        partial_forced = _partial_weather_no_fly(model, weather)
        result = _base_result(input_data, model, "评估不完整", ["缺少必需数据：" + "、".join(missing)])
        result["forced_no_fly_reasons"] = partial_forced
        result["forced_no_fly"] = bool(partial_forced)
        if partial_forced:
            result["assessment_status"] = "强制禁飞（气象数据不完整）"
            result["comprehensive_risk"].update({
                "risk_level": "高风险", "final_status": "强制禁止飞行", "risk_nature": "强制禁飞",
            })
        return result

    weather_result = None
    energy_result = None
    no_fly_reasons: list[str] = []
    try:
        weather_result, no_fly_reasons = _weather_assessment(model, weather)
        energy_result = _adapt_route_selection_result(input_data["route_selection"])
        load_utilization = _number(input_data["payload"]["load_utilization"],
                                   "payload.load_utilization", minimum=0)
        raw_task_score = _number(input_data["task_adaptation"]["score"],
                                 "task_adaptation.score")
    except InputError as exc:
        result = _base_result(input_data, model, "评估不完整", [str(exc)])
        no_fly_reasons = no_fly_reasons or _partial_weather_no_fly(model, weather)
        result["weather_assessment"] = weather_result
        result["energy_assessment"] = energy_result
        result["forced_no_fly_reasons"] = no_fly_reasons
        result["forced_no_fly"] = bool(no_fly_reasons)
        if no_fly_reasons:
            result["assessment_status"] = "强制禁飞（其他数据不完整）"
            result["comprehensive_risk"].update({
                "risk_level": "高风险", "final_status": "强制禁止飞行", "risk_nature": "强制禁飞",
            })
        return result

    modules: dict[str, dict[str, Any]] = {}
    undefined: list[str] = []
    if energy_result.get("forced_no_fly_reason"):
        no_fly_reasons.append(energy_result["forced_no_fly_reason"])
    if energy_result["standardized_risk_score"] is None:
        undefined.append(energy_result.get("rule_note", energy_result["message"]))
        modules["energy"] = {
            "raw_value": energy_result["route_occupancy_percent"], "unit": "%",
            "standardized_risk_score": None, "risk_level": energy_result["risk_level"],
            "weight": WEIGHTS["energy"], "weighted_contribution": None,
            "rule_note": energy_result.get("rule_note", energy_result["message"]),
        }
    else:
        modules["energy"] = {
            "raw_value": energy_result["route_occupancy_percent"], "unit": "%",
            "standardized_risk_score": energy_result["standardized_risk_score"],
            "risk_level": _risk_level(energy_result["standardized_risk_score"]),
            "weight": WEIGHTS["energy"], "weighted_contribution": None,
        }
    for name, value, normalizer, unit in (
        ("payload", load_utilization, _normalize_payload, "%"),
        ("task_adaptation", raw_task_score, _normalize_task_adaptation, "分"),
    ):
        try:
            normalized = normalizer(value)
            modules[name] = {"raw_value": value, "unit": unit,
                             "standardized_risk_score": normalized,
                             "risk_level": _risk_level(normalized), "weight": WEIGHTS[name],
                             "weighted_contribution": None}
        except UndefinedRule as exc:
            undefined.append(str(exc))
            modules[name] = {"raw_value": value, "unit": unit,
                             "standardized_risk_score": None,
                             "risk_level": "规则未定义", "weight": WEIGHTS[name],
                             "weighted_contribution": None, "rule_note": str(exc)}
    weather_score = weather_result["standardized_risk_score"]
    if weather_score is None:
        undefined.append("气象评分区间未覆盖全部参与综合计算的指标")
    modules["weather"] = {
        "raw_value": weather_result["risk_index_percent"], "unit": "%",
        "standardized_risk_score": weather_score,
        "risk_level": _risk_level(weather_score), "weight": WEIGHTS["weather"],
        "weighted_contribution": None,
    }

    forced = bool(no_fly_reasons)
    scores_complete = not undefined and all(
        item["standardized_risk_score"] is not None for item in modules.values()
    )
    contributions: dict[str, float] = {}
    total: float | None = None
    if scores_complete:
        for name, item in modules.items():
            contribution = item["standardized_risk_score"] * item["weight"]
            item["weighted_contribution"] = contribution
            contributions[name] = contribution
        total = sum(contributions.values())

    result = _base_result(input_data, model, "评估完成", [])
    result["weather_assessment"] = weather_result
    result["energy_assessment"] = energy_result
    result["module_results"] = modules
    result["forced_no_fly"] = forced
    result["forced_no_fly_reasons"] = no_fly_reasons
    if forced:
        risk_level, final_status, risk_nature = "高风险", "强制禁止飞行", "强制禁飞"
        result["assessment_status"] = "强制禁飞"
    elif not scores_complete:
        risk_level, final_status, risk_nature = "无法评估", "评估不完整：存在未定义规则", "规则未定义"
        result["assessment_status"] = "规则未定义"
        result["reasons"] = undefined
    else:
        risk_level = _risk_level(total)
        if energy_result["prohibited"]:
            final_status = "不建议飞行"
            risk_nature = "能耗航程限制"
        else:
            final_status = "不建议飞行" if risk_level == "高风险" else "风险评估完成"
            risk_nature = "普通风险"
    result["comprehensive_risk"] = {
        "risk_score": total, "risk_level": risk_level,
        "final_status": final_status, "risk_nature": risk_nature,
        "weighted_contributions": contributions,
    }
    return result


def _fmt(value: Any, digits: int = 2) -> str:
    if value is None:
        return "无法计算"
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, (int, float)):
        return f"{value:.{digits}f}".rstrip("0").rstrip(".")
    return str(value)


def _weather_summary(result: Mapping[str, Any]) -> str:
    weather = result.get("weather_assessment")
    if not isinstance(weather, Mapping):
        return "气象评估数据不完整，暂无法给出气象风险结论"
    level = weather.get("risk_level", "未评估")
    score = weather.get("standardized_risk_score")
    metrics = weather.get("metrics") or []
    abnormal = []
    for item in metrics:
        if not isinstance(item, Mapping):
            continue
        item_level = item.get("risk_level")
        if item_level not in (None, "低风险"):
            abnormal.append(f"{item.get('label', item.get('metric', '指标'))}{item_level}")
    detail = "、".join(abnormal) if abnormal else "各项指标未见明显异常"
    score_text = f"，标准化风险分值{_fmt(score)}" if score is not None else ""
    return f"气象{level}{score_text}，主要表现为{detail}"


def _micro_weather_summary(result: Mapping[str, Any]) -> str:
    micro = result.get("micro_weather_assessment")
    if micro is None:
        return "微气象数据未提供，暂无法评估"
    if isinstance(micro, Mapping):
        level = micro.get("risk_level") or micro.get("overall_risk_level")
        score = micro.get("risk_score")
        if level:
            suffix = f"（风险分值{_fmt(score)}）" if score is not None else ""
            return f"微气象{level}{suffix}"
        return "微气象评估结果已接收，但缺少风险等级字段"
    return f"微气象评估结果：{str(micro)}"


def _payload_summary(result: Mapping[str, Any], payload: Mapping[str, Any]) -> str:
    if payload.get("status") == "success":
        return (
            f"载荷分项为{payload['risk_level']}（载荷利用率 {_fmt(payload['utilization_percent'])}%），"
            f"实际载荷 {_fmt(payload['actual_weight_g'])} 克，项目设定上限 {_fmt(payload['max_payload_g'])} 克"
        )
    if payload.get("status") == "error":
        return "载荷无法评估" + ("，" + "、".join(payload["reasons"]) if payload.get("reasons") else "")
    item = (result.get("module_results") or {}).get("payload") or {}
    level = item.get("risk_level", "未评估")
    raw = item.get("raw_value")
    if raw is None:
        return f"载荷{level}"
    return f"载荷{level}（载荷利用率{_fmt(raw)}%）"


def _task_summary(result: Mapping[str, Any]) -> str:
    task = (result.get("input_data") or {}).get("task_adaptation") or {}
    score = task.get("score")
    if score is None:
        return "任务适配度数据未提供"
    return f"任务适配度为{_fmt(score)}%"


def _route_and_energy(result: Mapping[str, Any]) -> tuple[str, str]:
    route_selection = result.get("route_selection") or {}
    energy = result.get("energy_assessment") or route_selection.get("original_energy_result") or {}
    selected = route_selection.get("selected_route") or energy.get("selected_route") or "未确定"
    route_text = (
        f"能耗分项筛选结果为 {selected}（预设航线）"
        if selected in ("R1", "R3") else f"能耗分项航线结果为{selected}"
    )

    inputs = energy.get("inputs") or {}
    battery = inputs.get("battery_percent")
    safe_distance = energy.get("safe_distance_km")
    details = []
    if battery is not None:
        details.append(f"当前电量为{_fmt(battery)}%")
    if safe_distance is not None:
        details.append(f"安全可用航程为{_fmt(safe_distance, 3)} km")
    elif battery is not None and float(battery) <= 20:
        details.append("当前电量不高于20%，未进行航程计算")

    for key in ("r1_assessment", "r3_assessment"):
        assessment = energy.get(key)
        if isinstance(assessment, Mapping):
            route = assessment.get("route") or ("R1" if key.startswith("r1") else "R3")
            occupancy = assessment.get("risk_percent")
            level = assessment.get("risk_level", "未评估")
            if occupancy is not None:
                details.append(f"{route}航线占用率{_fmt(occupancy)}%，判定为{level}")
            else:
                details.append(f"{route}航线风险等级为{level}")

    if energy:
        triggered = bool(energy.get("r3_triggered"))
        details.append("R1触发备用航线复评" if triggered else "未触发R3备用航线复评")
    reasons = energy.get("r3_trigger_reasons") or []
    if reasons:
        details.append("R3复评原因：" + "、".join(str(x) for x in reasons))
    if not details:
        details.append("能耗评估详情不完整")
    return route_text, "；".join(details)


def format_two_paragraphs(
    result: Mapping[str, Any], *, payload: Mapping[str, Any] | None = None
) -> str:
    """按模板严格生成两个段落，所有数值均来自上游结构化结果。"""
    comp = result.get("comprehensive_risk") or {}
    level = comp.get("risk_level", "无法评估")
    score = comp.get("risk_score")
    score_text = _fmt(score)
    final_status = comp.get("final_status", "评估不完整")
    forced = bool(result.get("forced_no_fly")) or final_status == "强制禁止飞行"
    route_text, energy_text = _route_and_energy(result)
    payload_text = _payload_summary(result, payload or {})
    energy_text = f"{route_text}，{energy_text}"

    if forced:
        paragraph1 = (
            f"评估结论：强制禁飞（触发项目硬性条件）。综合风险等级为{level}，"
            f"综合风险值为{score_text}。"
        )
    else:
        paragraph1 = (
            f"评估结论：综合风险为{level}，综合风险值为{score_text}。"
        )
        if final_status == "不建议飞行" or level == "高风险":
            paragraph1 += "当前不建议执行本次飞行任务。"
        elif level == "中风险":
            paragraph1 += "当前任务需落实风险控制措施后再进行飞前复核。"
        elif level == "低风险":
            paragraph1 += "各项已提供的评估未显示需要立即阻止任务的风险。"
        else:
            paragraph1 += "当前评估数据或规则不完整，暂不能形成执行建议。"

    reasons = result.get("forced_no_fly_reasons") or []
    if forced:
        reason_text = "；".join(str(x) for x in reasons) if reasons else "触发硬性禁飞条件"
        paragraph2 = f"原因分析：{reason_text}。"
        extra = "；".join((
            _weather_summary(result), _micro_weather_summary(result),
            payload_text, _task_summary(result), energy_text,
        ))
        paragraph2 += f"相关评估信息为：{extra}。"
    else:
        paragraph2 = "原因分析：" + "；".join((
            _weather_summary(result), _micro_weather_summary(result),
            payload_text, _task_summary(result),
            "能耗与航线评估详情为：" + energy_text,
        )) + "。"
        if level == "低风险":
            paragraph2 += "在输入数据准确、现场条件未发生变化且其他飞前检查合格的前提下，可继续按既定流程核验；本结论不等同于飞行许可。"
        elif level == "中风险":
            paragraph2 += "当前存在需要关注的风险因素，建议落实相应控制措施并在起飞前复核。"
        elif level == "高风险":
            paragraph2 += "总体风险偏高，建议暂缓执行，调整任务条件后重新评估。"

    if result.get("reasons"):
        details = "；".join(result["reasons"])
        for field, label in WEATHER_LABELS.items():
            details = details.replace(f"weather.{field}", label)
        paragraph2 += "评估详情：" + details + "。"
    return paragraph1 + "\n\n" + paragraph2

# StateGraph 使用项目字段名，评分逻辑仍使用原脚本的输入结构。
_PROJECT_WEATHER_FIELDS = {
    "平均风速": "wind_speed", "气温": "temperature", "相对湿度": "humidity",
    "能见度": "visibility", "降雨量": "rainfall",
}
_MODEL_NAMES = {"DJI M4T": "M4T", "DJI M350 RTK": "M350 RTK", "DJI M400": "M400"}


def run(data: dict[str, Any]) -> dict[str, Any]:
    """从工作流获取已确认的气象和分项结果，调用原版综合规则。"""
    uav = data.get("uav_params", {})
    task = data.get("task_risk", {})
    model = uav.get("model") or task.get("drone_model")
    weather = data.get("weather_data", {})
    payload = data.get("payload_risk", {})
    route = data.get("route_selection", {})
    micro = data.get("micro_weather_risk", {})
    model = _MODEL_NAMES.get(model, model)
    weather_values = {
        field: weather[name] for name, field in _PROJECT_WEATHER_FIELDS.items() if name in weather
    }
    if temperatures := weather.get("气温范围"):
        # 保留原版综合规则的单值入口，按同一矩阵取两端温度中风险较高的一端。
        weather_values["temperature"] = max(
            temperatures, key=lambda value: _weather_likelihood("temperature", value, model)[0] or 6
        )
    inputs = {
        "drone_model": model,
        "weather": weather_values,
        "payload": {"load_utilization": payload["utilization_percent"]}
        if payload.get("status") == "success" else {},
        "task_adaptation": {"score": task["suitability"]}
        if task.get("status") == "success" else {},
    }
    if route.get("status") == "success":
        inputs["route_selection"] = route
    if micro.get("status") == "success":
        inputs["micro_weather"] = micro

    result = evaluate_risk(inputs)
    scored = result["comprehensive_risk"]["risk_score"] is not None
    result["status"] = "success" if scored or result["forced_no_fly"] else "error"
    return result
