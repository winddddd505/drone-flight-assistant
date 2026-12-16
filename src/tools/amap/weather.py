"""和风天气适配器；保留原导入路径以兼容现有 API 和 Agent。"""
import asyncio
import hashlib
import math
import re
from datetime import date
from typing import Any

import requests

from src.config.settings import get_settings
from src.tools.amap.flight_weather_threshold import (
    check_forecast_thresholds,
    check_live_thresholds,
)
from src.utils.http import TTLCache, get_session


class WeatherError(RuntimeError):
    """可安全展示给用户的天气错误，不包含密钥或完整请求。"""


AmapWeatherError = WeatherError  # 兼容旧异常导入
_weather_cache = TTLCache()


def _place_name(name: str) -> str:
    return re.sub(r'[省市区县]$', '', name.strip())


def _location_parts(item: dict) -> list[str]:
    return list(dict.fromkeys(
        _place_name(str(item[key])) for key in ('adm1', 'adm2', 'name') if item.get(key)
    ))


def coordinate(text: str) -> str | None:
    """识别经度,纬度；不猜测地点或转换坐标系。"""
    if ',' not in text:
        return None
    try:
        lon, lat = map(float, text.split(','))
    except ValueError:
        raise WeatherError('坐标格式应为 经度,纬度，例如 116.41,39.92。') from None
    if not (math.isfinite(lon) and math.isfinite(lat) and -180 <= lon <= 180 and -90 <= lat <= 90):
        raise WeatherError('经纬度超出有效范围。')
    return f'{lon:.12g},{lat:.12g}'


class WeatherTool:
    @staticmethod
    def _request(path: str, params: dict) -> dict:
        settings = get_settings()
        host = settings.QWEATHER_API_HOST.strip().removeprefix('https://').rstrip('/')
        key = settings.QWEATHER_API_KEY.strip()
        if not key or not host:
            raise WeatherError('请在项目根目录 .env 中填写 QWEATHER_API_HOST 和 QWEATHER_API_KEY，然后重启服务。')
        if not re.fullmatch(r'(?:[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.qweatherapi\.com|(?:dev)?api\.qweather\.com)', host):
            raise WeatherError('QWEATHER_API_HOST 应填写和风控制台提供的 API Host 域名，不要填写接口路径。')
        cache_key = hashlib.sha256(repr((host, key, path, sorted(params.items()))).encode()).hexdigest()
        cached = _weather_cache.get(cache_key)
        if cached is not None:
            return cached
        try:
            response = get_session().get(
                f'https://{host}{path}', params=params,
                headers={'X-QW-Api-Key': key}, timeout=settings.HTTP_TIMEOUT,
                allow_redirects=False,
            )
            if response.status_code != 200:
                status = response.status_code
                hints = {401: '请检查 API Key 与 API Host 是否匹配', 403: '请检查凭据权限及订阅', 429: '请求频率或额度受限'}
                raise WeatherError(f'和风天气请求失败（HTTP {status}）：{hints.get(status, "请检查服务状态或接口权限")}。')
            data = response.json()
        except (requests.RequestException, ValueError):
            raise WeatherError('和风天气请求失败，请检查网络、API Host 或响应格式。') from None
        if not isinstance(data, dict) or str(data.get('code')) != '200':
            code = str(data.get('code', '未知')) if isinstance(data, dict) else '未知'
            hints = {'404': '未找到天气或地点，请补充省市区或附近镇街名称', '401': '认证失败，请检查 API Key', '403': '请检查接口权限', '429': '请求频率或额度受限'}
            raise WeatherError('和风天气接口错误：' + hints.get(code, '服务未返回成功数据，请检查配置和服务状态') + '。')
        _weather_cache.set(cache_key, data, ttl=min(settings.CACHE_TTL, 300))
        return data

    @classmethod
    def _location(cls, city: str) -> tuple[str, str]:
        city = city.strip()
        if not city:
            raise WeatherError('请提供城市、区县或附近镇街名称。')
        coord = coordinate(city)
        if coord:
            return coord, f'坐标 {coord} 附近'
        if re.fullmatch(r'\d{9,}', city):
            return city, f'和风 Location ID {city}'
        names = re.split(r'\s*[/／]\s*|(?<=[省市])(?=[^/／])', city)
        wanted = [_place_name(name) for name in names]
        data = cls._request(
            '/geo/v2/city/lookup', {'location': wanted[-1], 'lang': 'zh', 'number': 10}
        )
        locations = data.get('location')
        matches = {}
        candidate_ids = set()
        suggestions = []
        if isinstance(locations, list):
            for candidate in locations:
                if not isinstance(candidate, dict) or not candidate.get('id'):
                    continue
                candidate_ids.add(candidate['id'])
                parts = _location_parts(candidate)
                if parts:
                    suggestions.append('/'.join(parts))
                if parts[-len(wanted):] == wanted:
                    matches[candidate['id']] = candidate
        if len(matches) != 1:
            options = '、'.join(dict.fromkeys(suggestions))
            suffix = f'候选地点：{options}。' if options else ''
            if len(matches) > 1:
                raise WeatherError(f'找到多个同名地点，请补充省市区名称。{suffix}')
            if len(candidate_ids) > 1:
                raise WeatherError(f'找到多个候选地点，无法准确匹配，请补充省市区名称。{suffix}')
            raise WeatherError(
                f'未能准确匹配该地点，请补充省市区或附近镇街名称。{suffix}'
            )
        item = next(iter(matches.values()))
        label = '/'.join(str(item[k]) for k in ('adm1', 'adm2', 'name') if item.get(k))
        return item['id'], label + '（城市代表点）'

    @classmethod
    def get_weather(cls, city: str, extensions: str = 'base',
                    work_start: str | None = None, work_end: str | None = None) -> dict[str, Any]:
        location, label = cls._location(city)
        forecast = extensions == 'all'
        data = cls._request('/v7/weather/3d' if forecast else '/v7/weather/now',
                            {'location': location, 'lang': 'zh', 'unit': 'm'})
        if not forecast:
            now = data.get('now')
            if not isinstance(now, dict) or not now:
                raise WeatherError('和风天气未返回有效实时天气。')
            live = {
                'city': label, 'weather': now.get('text', '未知'),
                'temperature': now.get('temp', '未知'), 'winddirection': now.get('windDir', '未知'),
                'windpower': now.get('windScale', '未知'), 'humidity': now.get('humidity', '未知'),
                'reporttime': now.get('obsTime', '未知'), 'windspeed': now.get('windSpeed', '未知'),
                'precip': now.get('precip', '未知'), 'visibility': now.get('vis', '未知'),
            }
            live['threshold_report'] = check_live_thresholds(live)
            return {'status': '1', 'source': '和风天气', 'lives': [live]}
        daily = data.get('daily')
        if not isinstance(daily, list) or not daily:
            raise WeatherError('和风天气未返回有效预报。')
        casts = []
        for forecast_index, day in enumerate(daily):
            try:
                week = str(date.fromisoformat(day['fxDate']).isoweekday())
            except (KeyError, ValueError, TypeError):
                raise WeatherError('和风天气预报日期无效。') from None
            confidence = ('高' if forecast_index == 0 else
                          '中' if forecast_index == 1 else '低')
            casts.append({'date': day['fxDate'], 'week': week,
                          'dayweather': day.get('textDay', '未知'), 'nightweather': day.get('textNight', '未知'),
                          'daytemp': day.get('tempMax', '未知'), 'nighttemp': day.get('tempMin', '未知'),
                          'daywind': day.get('windDirDay', '未知'), 'daypower': day.get('windScaleDay', '未知'),
                          'confidence': confidence})
        hourly = []
        hourly_error = ''
        try:
            hourly_data = cls._request('/v7/weather/24h',
                                       {'location': location, 'lang': 'zh', 'unit': 'm'})
            records = hourly_data.get('hourly')
            if isinstance(records, list):
                for item in records:
                    if not isinstance(item, dict):
                        continue
                    hourly.append({
                        'time': item.get('fxTime', '未知'), 'weather': item.get('text', '未知'),
                        'temperature': item.get('temp', '未知'), 'humidity': item.get('humidity', '未知'),
                        'windspeed': item.get('windSpeed', '未知'), 'visibility': item.get('vis', '未知'),
                        'precip': item.get('precip', '未知'), 'gust': item.get('windGust', '暂无数据'),
                    })
            else:
                hourly_error = '和风天气未返回逐小时预报数据。'
        except WeatherError:
            hourly_error = '逐小时天气接口不可用或当前订阅无权限。'
        threshold_report = check_forecast_thresholds(hourly, work_start, work_end)
        return {'status': '1', 'source': '和风天气',
                'forecasts': [{'city': label, 'casts': casts,
                               'hourly': hourly, 'hourly_error': hourly_error,
                               'threshold_report': threshold_report}]}

    @classmethod
    async def aget_weather(cls, city: str, extensions: str = 'base',
                           work_start: str | None = None, work_end: str | None = None) -> dict[str, Any]:
        # 在线程执行带重试和缓存的同步请求，避免阻塞 API 事件循环。
        return await asyncio.to_thread(cls.get_weather, city, extensions, work_start, work_end)

    @classmethod
    def get_weather_forecast(cls, city: str, work_start: str | None = None,
                             work_end: str | None = None) -> dict[str, Any]:
        return cls.get_weather(city, extensions='all', work_start=work_start, work_end=work_end)

    @classmethod
    async def aget_weather_forecast(cls, city: str, work_start: str | None = None,
                                    work_end: str | None = None) -> dict[str, Any]:
        return await cls.aget_weather(city, extensions='all', work_start=work_start, work_end=work_end)

    @classmethod
    def format_weather_info(cls, weather_data: dict[str, Any]) -> str:
        if not weather_data or "lives" not in weather_data:
            return "暂无天气信息"

        lives = weather_data.get("lives") or []
        if not lives:
            return "暂无天气信息"

        live = lives[0]
        result = f"""
🌤️ 实时天气：
📍 城市：{live.get('city', '未知')}
🌡️ 天气：{live.get('weather', '未知')}
🌡️ 温度：{live.get('temperature', '未知')}℃
💨 风向：{live.get('winddirection', '未知')}
💨 风力：{live.get('windpower', '未知')}级
💧 湿度：{live.get('humidity', '未知')}%
💨 风速：{live.get('windspeed', '未知')} km/h
🌧️ 过去1小时降水：{live.get('precip', '未知')} mm
👁️ 能见度：{live.get('visibility', '未知')} km
📡 来源：和风天气（非飞行许可）
🕐 观测时间：{live.get('reporttime', '未知')}
""".strip()
        threshold_report = live.get('threshold_report')
        if threshold_report:
            result += '\n\n' + threshold_report
        return result

    @classmethod
    def format_forecast_info(cls, weather_data: dict[str, Any]) -> str:
        if not weather_data or "forecasts" not in weather_data:
            return "暂无天气预报信息"

        forecasts = weather_data.get("forecasts") or []
        if not forecasts:
            return "暂无天气预报信息"

        forecast = forecasts[0]
        casts = forecast.get("casts", [])
        if not casts:
            return "暂无天气预报信息"

        lines = [f"\n📅 {forecast.get('city', '未知')} 未来天气预报：",
                 "可信度为预报时效提示：越接近当前时间越高，不代表天气发生概率。"]
        for cast in casts:
            date = cast.get("date", "")
            week_map = {
                "1": "一",
                "2": "二",
                "3": "三",
                "4": "四",
                "5": "五",
                "6": "六",
                "7": "日",
            }
            week = week_map.get(str(cast.get("week", "")), "")
            day_weather = cast.get("dayweather", "")
            night_weather = cast.get("nightweather", "")
            day_temp = cast.get("daytemp", "")
            night_temp = cast.get("nighttemp", "")
            day_wind = cast.get("daywind", "")
            day_power = cast.get("daypower", "")
            confidence = cast.get("confidence", "未知")
            lines.append(
                f"{date} 周{week} | ☀️ 白天：{day_weather} {day_temp}℃ {day_wind}{day_power}级"
                f" | 🌙 夜间：{night_weather} {night_temp}℃ | 预报可信度：{confidence}"
            )

        lines.append('\n未来24小时逐小时飞行气象参考（天气预报信息，不构成飞行许可）：')
        hourly = forecast.get('hourly') or []
        if not hourly:
            lines.append(forecast.get('hourly_error') or '暂无逐小时天气数据。')
        for item in hourly:
            weather = item.get('weather', '未知')
            alerts = []
            if '雷' in str(weather):
                alerts.append('预报含雷电天气')
            if '雾' in str(weather):
                alerts.append('预报含雾天气')
            alert_text = f" | 提示：{'、'.join(alerts)}" if alerts else ''
            lines.append(
                f"{item.get('time', '未知')} | {weather} | 气温 {item.get('temperature', '未知')}℃"
                f" | 湿度 {item.get('humidity', '未知')}%"
                f" | 风速 {item.get('windspeed', '未知')} km/h"
                f" | 阵风 {item.get('gust', '暂无数据')} km/h"
                f" | 能见度 {item.get('visibility', '未知')} km"
                f" | 该小时降水 {item.get('precip', '未知')} mm{alert_text}"
            )

        threshold_report = forecast.get('threshold_report')
        if threshold_report:
            lines.extend(['', threshold_report])

        return "\n".join(lines)

    @classmethod
    def get_dressing_advice(cls, weather_data: dict[str, Any]) -> str:
        """根据天气数据生成穿搭建议"""
        if not weather_data or "lives" not in weather_data:
            return ""
        lives = weather_data.get("lives") or []
        if not lives:
            return ""
        live = lives[0]
        temp_str = live.get("temperature", "")
        weather = live.get("weather", "")
        wind = live.get("windpower", "")

        try:
            temp = float(temp_str)
        except (ValueError, TypeError):
            temp = 20

        try:
            wind_power = float(wind)
        except (ValueError, TypeError):
            wind_power = 2

        # 基于温度给出穿搭建议
        if temp >= 30:
            base = "天气炎热，建议穿着短袖、短裤、裙子等轻薄透气的衣物，注意防晒"
        elif temp >= 25:
            base = "天气温暖，建议穿着短袖、薄长裤，可备薄外套防晒"
        elif temp >= 20:
            base = "气温舒适，建议穿着长袖T恤、薄外套或衬衫，搭配长裤"
        elif temp >= 15:
            base = "天气微凉，建议穿着薄毛衣、卫衣或夹克，搭配长裤"
        elif temp >= 10:
            base = "天气较凉，建议穿着毛衣、厚外套或风衣"
        elif temp >= 5:
            base = "天气冷，建议穿着羽绒服、棉衣、厚毛衣，注意保暖"
        else:
            base = "天气寒冷，建议穿着厚羽绒服、棉衣、围巾、手套等保暖衣物"

        if "雨" in weather:
            base += "；有降雨，请携带雨具，穿防滑鞋"
        if wind_power >= 4:
            base += "；风力较大，建议穿着防风外套"

        return base
