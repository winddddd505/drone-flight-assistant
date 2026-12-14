"""基于项目气象矩阵的结构化评估，不访问网络。"""
from __future__ import annotations

import math
import re
from bisect import bisect_left, bisect_right
from datetime import datetime, timedelta
from statistics import mean
from typing import Any

DRONE_MODELS = ("M350 RTK", "M4T", "M400")
METRICS = {
    "平均风速": ("m/s", 5, 0, None, "≥ 12 m/s"),
    "气温": ("℃", 2, -100, 100, "＜ -20℃ 或 ＞ 50℃"),
    "相对湿度": ("%", 1, 0, 100, "≥ 95%"),
    "能见度": ("km", 4, 0, None, "＜ 5 km"),
    "降雨量": ("mm/h", 3, 0, None, "＞ 0 mm/h"),
}
DISCLAIMER = "仅依据项目气象规则和所给数据，不是官方禁飞判定或飞行许可。"


class AssessmentError(ValueError):
    """输入不足或无效。"""


def _number(value: Any, metric: str) -> float:
    _, _, lower, upper, _ = METRICS[metric]
    try:
        if isinstance(value, bool):
            raise ValueError
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        raise AssessmentError(f"{metric}缺失或不是有效数值") from None
    if not math.isfinite(number) or number < lower or (upper is not None and number > upper):
        raise AssessmentError(f"{metric}超出有效范围")
    return number


def _work_period(start, end):
    if start is None and end is None:
        return None
    times = (start, end)
    if not all(isinstance(t, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:00", t) for t in times):
        raise AssessmentError("请同时提供地点当地的整点起止时间 YYYY-MM-DDTHH:00")
    try:
        start_time, end_time = (datetime.fromisoformat(t) for t in times)
    except ValueError:
        raise AssessmentError("作业日期或时间无效") from None
    if end_time <= start_time:
        raise AssessmentError("作业结束时间必须晚于开始时间")
    return start_time, end_time


def _hourly_metrics(rows, period):
    if period is None:
        raise AssessmentError("使用逐小时预报必须提供作业开始和结束时间")
    if not isinstance(rows, list) or not rows:
        raise AssessmentError("没有可用的逐小时预报")
    start, end = period
    hours = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            time = datetime.fromisoformat(str(row.get("time", "")).replace("Z", "+00:00"))
        except ValueError:
            continue
        time = time.replace(tzinfo=None)
        if start <= time < end and time == time.replace(minute=0, second=0, microsecond=0):
            if time in hours:
                raise AssessmentError(f"{time:%Y-%m-%dT%H:%M} 存在重复预报")
            hours[time] = row
    if len(hours) * timedelta(hours=1) != end - start:
        raise AssessmentError("逐小时预报覆盖不完整，无法评估该作业时段")

    def values(field, metric):
        return [_number(row.get(field), metric) for row in hours.values()]

    temperatures = values("temperature", "气温")
    return {
        "平均风速": mean(values("windspeed", "平均风速")) / 3.6,
        "气温": [min(temperatures), max(temperatures)],
        "相对湿度": max(values("humidity", "相对湿度")),
        "能见度": min(values("visibility", "能见度")),
        "降雨量": max(values("precip", "降雨量")),
    }


def _score(metric: str, value: float) -> tuple[int, bool]:
    if metric == "平均风速":
        return 1 + bisect_right((6, 8, 10, 11), value), value >= 12
    if metric == "气温":
        low = 5 - bisect_right((-18, -15, -10, -5), value)
        high = 1 + bisect_left((35, 40, 45, 48), value)
        return max(low, high), value < -20 or value > 50
    if metric == "相对湿度":
        return 1 + bisect_right((60, 70, 80, 90), value), value >= 95
    if metric == "能见度":
        return 5 - bisect_right((7, 9, 12, 15), value), value < 5
    return 1 + bisect_left((0, 0.1, 0.5, 1), value), value > 0


def _risk_level(score: int) -> str:
    return "低风险" if score <= 6 else "中风险" if score <= 12 else "高风险"


def run(data: dict[str, Any]) -> dict[str, Any]:
    """接收 weather_data 和 task_params；返回可直接保存到 weather_risk 的字典。"""
    try:
        return _assess(data)
    except AssessmentError as exc:
        return {
            "status": "error", "reasons": [str(exc)], "test_mode": False,
            "data_complete": False, "risk_level": None, "risk_score": None,
            "hard_no_fly_triggered": None, "hard_no_fly_checks": {}, "disclaimer": DISCLAIMER,
        }


def assess_weather_risk(weather_data: dict[str, Any], drone_model: str = "M350 RTK",
                        city: str | None = None, work_start: str | None = None,
                        work_end: str | None = None) -> dict[str, Any]:
    """Direct assessment entry point for tests and the interactive terminal demo."""
    return _assess({
        "weather_data": weather_data,
        "uav_params": {"model": drone_model},
        "task_params": {"drone_model": drone_model, "city": city,
                         "work_start": work_start, "work_end": work_end},
    })


def _assess(data: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise AssessmentError("评估输入必须是字典")
    weather, task = (data.get(key, {}) for key in ("weather_data", "task_params"))
    if not isinstance(weather, dict) or not isinstance(task, dict):
        raise AssessmentError("天气数据和任务参数必须是字典")
    uav = data.get("uav_params", {})
    if not isinstance(uav, dict):
        raise AssessmentError("无人机参数必须是字典")
    drone = uav.get("model") or task.get("drone_model")
    if drone not in DRONE_MODELS:
        raise AssessmentError(f"请选择机型：{'、'.join(DRONE_MODELS)}")
    start, end = task.get("work_start"), task.get("work_end")
    period = _work_period(start, end)
    forecast = weather
    if "forecasts" in weather:
        records = weather["forecasts"]
        if not isinstance(records, list) or not records or not isinstance(records[0], dict):
            raise AssessmentError("天气工具未返回有效预报")
        forecast = records[0]
        if "hourly" not in forecast:
            raise AssessmentError("天气工具未返回逐小时预报")
    if "hourly" in forecast:
        values = _hourly_metrics(forecast["hourly"], period)
        source = weather.get("source", "逐小时预报")
    else:
        values = {metric: _number(weather.get(metric), metric) for metric in METRICS}
        source = "用户手动输入"
    metrics = []
    for metric, (unit, severity, _, _, threshold) in METRICS.items():
        value = values[metric]
        samples = value if isinstance(value, list) else [value]
        details = [_score(metric, n) for n in samples]
        likelihood = max(item[0] for item in details)
        score = likelihood * severity
        metrics.append({
            "metric": metric, "value": value, "unit": unit, "threshold": threshold,
            "likelihood": likelihood, "severity": severity, "risk_score": score,
            "risk_level": _risk_level(score), "hard_no_fly": any(item[1] for item in details),
        })
    highest = max(item["risk_score"] for item in metrics)
    triggers = [item["metric"] for item in metrics if item["hard_no_fly"]]
    checks = {
        item["metric"]: {
            "triggered": item["hard_no_fly"], "value": item["value"],
            "unit": item["unit"], "threshold": item["threshold"],
        }
        for item in metrics
    }
    if triggers:
        decision = "触发项目硬性气象阈值：建议暂停作业。"
    elif _risk_level(highest) == "高风险":
        decision = "未触发硬性阈值，但单项气象风险较高，建议暂停并复核。"
    else:
        decision = "未触发硬性气象阈值；请继续核对现场天气和其他飞前条件。"
    return {
        "status": "success", "test_mode": False, "data_complete": True,
        "drone_model": drone, "city": task.get("city") or forecast.get("city"),
        "work_period": {"start": start, "end": end} if period else None,
        "weather_source": source, "metrics": metrics, "risk_score": highest,
        "risk_level": _risk_level(highest), "hard_no_fly_triggered": bool(triggers),
        "hard_no_fly_checks": checks,
        "reasons": triggers, "decision": decision, "disclaimer": DISCLAIMER,
        "aggregation_note": "总览展示最高单项分数，不是综合风险评分。",
    }
