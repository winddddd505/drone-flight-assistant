"""Tools available to the assistant while the drone decision pipeline is built."""

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

from src.tools.amap.weather import WeatherError, WeatherTool
from src.utils.logger import logger
from src.utils.sanitize import sanitize_tool_output


class CityInput(BaseModel):
    city: str = Field(description="准确城市名称、和风 Location ID 或经度,纬度；具体农场等场所请提供经纬度")


def _weather_func(city: str) -> str:
    try:
        data = WeatherTool.get_weather(city)
        if data:
            return sanitize_tool_output(WeatherTool.format_weather_info(data))
    except WeatherError as exc:
        return sanitize_tool_output(str(exc))
    except Exception as exc:
        logger.error("天气查询失败: %s", exc, exc_info=True)
    return "暂时无法获取该地点的天气信息。"


def _forecast_func(city: str) -> str:
    try:
        data = WeatherTool.get_weather_forecast(city)
        if data:
            return sanitize_tool_output(WeatherTool.format_forecast_info(data))
    except WeatherError as exc:
        return sanitize_tool_output(str(exc))
    except Exception as exc:
        logger.error("天气预报查询失败: %s", exc, exc_info=True)
    return "暂时无法获取该地点的天气预报。"


def get_assistant_tools() -> list:
    """Return the non-travel tools retained for the drone-agent prototype."""
    return [
        StructuredTool.from_function(
            func=_weather_func,
            name="查询实时天气",
            description="查询指定城市或坐标的实时天气。天气数据不能单独作为无人机可飞许可。",
            args_schema=CityInput,
        ),
        StructuredTool.from_function(
            func=_forecast_func,
            name="查询天气预报",
            description="查询指定城市或坐标未来三天天气。天气数据不能单独作为无人机可飞许可。",
            args_schema=CityInput,
        ),
    ]
