"""Tests for the limited weather tools retained in the drone prototype."""

from unittest.mock import patch

from langchain_core.tools import StructuredTool

from src.tools import get_assistant_tools


def _tool_by_name(name):
    return next(tool for tool in get_assistant_tools() if tool.name == name)


def test_tool_registry_contains_only_weather_tools():
    tools = get_assistant_tools()
    assert len(tools) == 2
    assert all(isinstance(tool, StructuredTool) for tool in tools)
    assert {tool.name for tool in tools} == {"查询实时天气", "查询天气预报"}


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
