"""Tests for the limited weather tools retained in the drone prototype."""

from unittest.mock import patch

from langchain_core.tools import StructuredTool

from src.tools import get_assistant_tools


def _tool_by_name(name):
    return next(tool for tool in get_assistant_tools() if tool.name == name)


def test_tool_registry_contains_weather_and_threshold_tools():
    tools = get_assistant_tools()
    assert len(tools) == 3
    assert all(isinstance(tool, StructuredTool) for tool in tools)
    assert {tool.name for tool in tools} == {"查询实时天气", "查询天气预报", "检查气象阈值"}


def test_weather_tool_success():
    with patch("src.tools.amap.weather.WeatherTool.get_weather") as weather, patch(
        "src.tools.amap.weather.WeatherTool.format_weather_info", return_value="北京晴"
    ):
        weather.return_value = {"lives": [{"city": "北京"}]}
        assert "北京晴" in _tool_by_name("查询实时天气").func(city="北京")


def test_weather_tool_failure_is_safe():
    with patch(
        "src.tools.amap.weather.WeatherTool.get_weather",
        side_effect=RuntimeError("secret-key-should-not-leak"),
    ):
        result = _tool_by_name("查询实时天气").func(city="北京")
    assert "secret-key" not in result
    assert "暂时无法获取" in result


def test_manual_threshold_tool_reports_trigger_and_missing_fields():
    result = _tool_by_name("检查气象阈值").invoke({
        "average_wind_speed_ms": 12,
        "temperature_c": 20,
    })
    assert "按设定阈值禁止起飞" in result
    assert "平均风速 12 m/s" in result
    assert "无法查询：湿度；能见度；作业时段降雨量" in result


def test_forecast_tool_accepts_work_period():
    with patch("src.tools.amap.weather.WeatherTool.get_weather_forecast") as weather, patch(
        "src.tools.amap.weather.WeatherTool.format_forecast_info", return_value="天气结果"
    ):
        weather.return_value = {"forecasts": [{"city": "北京", "casts": [{"date": "2026-12-11"}]}]}
        result = _tool_by_name("查询天气预报").invoke({
            "city": "北京", "work_start": "2026-12-11T10:00", "work_end": "2026-12-11T12:00"
        })
    assert result == "天气结果"
    weather.assert_called_once_with("北京", work_start="2026-12-11T10:00", work_end="2026-12-11T12:00")
