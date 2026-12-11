"""Tools available to the assistant while the drone decision pipeline is built."""

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

from src.tools.amap.flight_weather_threshold import check_weather_thresholds
from src.tools.amap.weather import WeatherError, WeatherTool
from src.utils.logger import logger
from src.utils.sanitize import sanitize_tool_output


class CityInput(BaseModel):
    city: str = Field(description="准确城市名称、和风 Location ID 或经度,纬度；具体农场等场所请提供经纬度")


class ForecastInput(CityInput):
    work_start: str | None = Field(default=None, description="可选，作业开始时间，地点当地时间 YYYY-MM-DDTHH:00")
    work_end: str | None = Field(default=None, description="可选，作业结束时间，地点当地时间 YYYY-MM-DDTHH:00")


class WeatherThresholdInput(BaseModel):
    average_wind_speed_ms: float | None = Field(default=None, description="用户提供的平均风速，单位 m/s")
    temperature_c: float | None = Field(default=None, description="用户提供的气温，单位摄氏度")
    humidity_percent: float | None = Field(default=None, description="用户提供的相对湿度，单位百分比")
    visibility_km: float | None = Field(default=None, description="用户提供的能见度，单位 km")
    work_period_rainfall_mm_per_hour: float | None = Field(default=None, description="作业时段小时降雨量，单位 mm/h")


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


def _forecast_func(city: str, work_start: str | None = None, work_end: str | None = None) -> str:
    try:
        data = WeatherTool.get_weather_forecast(city, work_start=work_start, work_end=work_end)
        if data:
            return sanitize_tool_output(WeatherTool.format_forecast_info(data))
    except WeatherError as exc:
        return sanitize_tool_output(str(exc))
    except Exception as exc:
        logger.error("天气预报查询失败: %s", exc, exc_info=True)
    return "暂时无法获取该地点的天气预报。"


def _weather_threshold_func(
    average_wind_speed_ms: float | None = None,
    temperature_c: float | None = None,
    humidity_percent: float | None = None,
    visibility_km: float | None = None,
    work_period_rainfall_mm_per_hour: float | None = None,
) -> str:
    return sanitize_tool_output(check_weather_thresholds(
        average_wind_speed_ms=average_wind_speed_ms,
        temperature_c=temperature_c,
        humidity_percent=humidity_percent,
        visibility_km=visibility_km,
        work_period_rainfall_mm_per_hour=work_period_rainfall_mm_per_hour,
    ))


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
            description="查询指定城市或坐标未来三天天气。若用户给出作业时间，传入地点当地时间 YYYY-MM-DDTHH:00 的 work_start/work_end，以按该时段检查降雨阈值。天气数据不能单独作为官方飞行许可。",
            args_schema=ForecastInput,
        ),
        StructuredTool.from_function(
            func=_weather_threshold_func,
            name="检查气象阈值",
            description="当用户直接提供气象数值时必须调用。字段依次为平均风速m/s、气温℃、湿度%、能见度km、作业时段小时降雨mm/h；未提供字段留空，工具会明确标为无法查询。必须逐字保留结果中的触发项、无法查询项和结论，不得把未触发阈值说成获准起飞。",
            args_schema=WeatherThresholdInput,
        ),
    ]
