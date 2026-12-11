"""Rule-based weather threshold checks for the drone flight checklist."""
from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import Any


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _bounded_number(value: Any, minimum: float | None = None, maximum: float | None = None) -> float | None:
    number = _number(value)
    if number is None or (minimum is not None and number < minimum) or (maximum is not None and number > maximum):
        return None
    return number


def _report(triggers: list[str], missing: list[str], context: str = '') -> str:
    if triggers:
        status = '按设定阈值禁止起飞'
    elif missing:
        status = '无法完成判断'
    else:
        status = '本次数据未触发已配置阈值（不等于飞行许可）'
    lines = [
        '【气象阈值检查开始】', '结果：' + status,
        '触发项：' + ('；'.join(triggers) if triggers else '无'),
        '无法查询：' + ('；'.join(missing) if missing else '无'),
    ]
    if context:
        lines.append('评估范围：' + context)
    lines.extend([
        '规则来源：用户提供的气象阈值；不是官方禁飞结论或飞行许可。',
        '【气象阈值检查结束】',
    ])
    return '\n'.join(lines)


def check_weather_thresholds(
    average_wind_speed_ms: Any = None,
    temperature_c: Any = None,
    humidity_percent: Any = None,
    visibility_km: Any = None,
    work_period_rainfall_mm_per_hour: Any = None,
) -> str:
    """Check user-supplied values; absent or invalid values remain unknown."""
    values = {
        'average_wind_speed_ms': _bounded_number(average_wind_speed_ms, 0),
        'temperature_c': _bounded_number(temperature_c, -100, 100),
        'humidity_percent': _bounded_number(humidity_percent, 0, 100),
        'visibility_km': _bounded_number(visibility_km, 0),
        'work_period_rainfall_mm_per_hour': _bounded_number(work_period_rainfall_mm_per_hour, 0),
    }
    triggers = []
    missing = []
    wind = values['average_wind_speed_ms']
    if wind is None:
        missing.append('平均风速')
    elif wind >= 12:
        triggers.append(f'平均风速 {wind:g} m/s ≥ 12 m/s')
    temperature = values['temperature_c']
    if temperature is None:
        missing.append('气温')
    elif temperature < -20 or temperature > 50:
        triggers.append(f'气温 {temperature:g}℃ 超出 [-20, 50]℃ 范围')
    humidity = values['humidity_percent']
    if humidity is None:
        missing.append('湿度')
    elif humidity >= 95:
        triggers.append(f'湿度 {humidity:g}% ≥ 95%')
    visibility = values['visibility_km']
    if visibility is None:
        missing.append('能见度')
    elif visibility < 5:
        triggers.append(f'能见度 {visibility:g} km < 5 km')
    rainfall = values['work_period_rainfall_mm_per_hour']
    if rainfall is None:
        missing.append('作业时段降雨量')
    elif rainfall > 0:
        triggers.append(f'作业时段降雨量 {rainfall:g} mm/h > 0 mm/h')
    return _report(triggers, missing, '用户提供的气象数据')


def check_live_thresholds(live: dict[str, Any]) -> str:
    """Check current observations; past-hour rain is not treated as work-period rain."""
    wind_kmh = _bounded_number(live.get('windspeed'), 0)
    return check_weather_thresholds(
        average_wind_speed_ms=wind_kmh / 3.6 if wind_kmh is not None else None,
        temperature_c=live.get('temperature'),
        humidity_percent=live.get('humidity'),
        visibility_km=live.get('visibility'),
        work_period_rainfall_mm_per_hour=None,
    ).replace('用户提供的气象数据', '和风天气当前观测')


def check_forecast_thresholds(
    hourly: list[dict[str, Any]], work_start: str | None = None, work_end: str | None = None
) -> str:
    """Check hourly forecast values, converting QWeather wind km/h to m/s."""
    records = [item for item in hourly if isinstance(item, dict)]
    missing = []
    triggers = []
    context = '和风天气返回的未来24小时逐小时预报（未指定作业时段）'
    start = end = None
    if work_start or work_end:
        try:
            if not work_start or not work_end:
                raise ValueError
            start = datetime.fromisoformat(work_start).replace(tzinfo=None)
            end = datetime.fromisoformat(work_end).replace(tzinfo=None)
            if start.minute or start.second or start.microsecond or end.minute or end.second or end.microsecond:
                raise ValueError
            if end <= start:
                raise ValueError
        except (TypeError, ValueError):
            return _report([], [
                '作业时段格式无效；请使用地点当地时间 YYYY-MM-DDTHH:00，且结束时间晚于开始时间',
                '平均风速（无法匹配作业时段）', '气温（无法匹配作业时段）',
                '湿度（无法匹配作业时段）', '能见度（无法匹配作业时段）',
                '作业时段降雨量（无法匹配作业时段）',
            ], '无法解析作业时段')
        context = f'{start.isoformat()} 至 {end.isoformat()}（地点当地时间）'
        by_time = {}
        for item in records:
            try:
                timestamp = datetime.fromisoformat(str(item.get('time', '')).replace('Z', '+00:00'))
                by_time[timestamp.replace(tzinfo=None)] = item
            except ValueError:
                continue
        selected = []
        cursor = start
        while cursor < end:
            record = by_time.get(cursor)
            if record is not None:
                selected.append(record)
            cursor += timedelta(hours=1)
        if len(selected) != int((end - start).total_seconds() // 3600):
            missing.append('作业时段逐小时预报覆盖不完整')
        records = selected

    if not records:
        missing.extend(name for name in ('平均风速', '气温', '湿度', '能见度') if name not in missing)
    else:
        wind_values = [_bounded_number(item.get('windspeed'), 0) for item in records]
        temp_values = [_bounded_number(item.get('temperature'), -100, 100) for item in records]
        humidity_values = [_bounded_number(item.get('humidity'), 0, 100) for item in records]
        visibility_values = [_bounded_number(item.get('visibility'), 0) for item in records]
        if any(value is None for value in wind_values):
            missing.append('平均风速（逐小时预报缺少有效风速）')
        else:
            average_wind_ms = sum(value for value in wind_values if value is not None) / len(wind_values) / 3.6
            if average_wind_ms >= 12:
                triggers.append(f'预报平均风速 {average_wind_ms:.1f} m/s ≥ 12 m/s（接口值由 km/h 换算）')
        valid_temps = [value for value in temp_values if value is not None]
        if len(valid_temps) != len(temp_values):
            missing.append('气温（逐小时预报缺少有效气温）')
        if valid_temps and (min(valid_temps) < -20 or max(valid_temps) > 50):
            triggers.append(f'预报气温范围 {min(valid_temps):g} 至 {max(valid_temps):g}℃ 超出阈值')
        valid_humidity = [value for value in humidity_values if value is not None]
        if len(valid_humidity) != len(humidity_values):
            missing.append('湿度（逐小时预报缺少有效湿度）')
        if valid_humidity and max(valid_humidity) >= 95:
            triggers.append(f'预报湿度最高 {max(valid_humidity):g}% ≥ 95%')
        valid_visibility = [value for value in visibility_values if value is not None]
        if len(valid_visibility) != len(visibility_values):
            missing.append('能见度（逐小时预报缺少有效能见度）')
        if valid_visibility and min(valid_visibility) < 5:
            triggers.append(f'预报能见度最低 {min(valid_visibility):g} km < 5 km')

    if start is None or end is None:
        missing.append('作业时段降雨量（未提供作业起止时间）')
    else:
        rain_values = [_bounded_number(item.get('precip'), 0) for item in records]
        valid_rain = [value for value in rain_values if value is not None]
        if len(valid_rain) != len(rain_values):
            missing.append('作业时段降雨量（逐小时预报缺失或不完整）')
        if valid_rain and max(valid_rain) > 0:
            triggers.append(f'作业时段预报小时降雨最高 {max(valid_rain):g} mm/h > 0 mm/h')
    return _report(triggers, missing, context)
