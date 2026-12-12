"""天气工具的中文终端交互测试菜单。"""

from src.tools.amap import weather as weather_module
from src.tools.amap.weather import WeatherError, WeatherTool

_FIELD_NAMES = {
    'code': '接口状态码', 'location': '地点候选列表', 'id': '地点 ID',
    'name': '地点名称', 'adm1': '省级行政区', 'adm2': '市级行政区',
    'lat': '纬度', 'lon': '经度', 'daily': '逐日预报列表',
    'hourly': '逐小时预报列表', 'now': '实时天气记录', 'fxDate': '预报日期',
    'fxTime': '预报时间', 'text': '天气现象', 'textDay': '白天天气',
    'textNight': '夜间天气', 'temp': '气温', 'tempMax': '最高气温',
    'tempMin': '最低气温', 'windSpeed': '风速', 'windDir': '风向',
    'windScale': '风力等级', 'humidity': '湿度', 'vis': '能见度',
    'precip': '降水量', 'windGust': '阵风风速', 'obsTime': '观测时间',
}


def _returned_fields(payload: dict) -> list[str]:
    """Return field names only; never include API response values here."""
    keys = set(payload)
    for collection_name in ('location', 'daily', 'hourly'):
        collection = payload.get(collection_name)
        if isinstance(collection, list):
            for item in collection:
                if isinstance(item, dict):
                    keys.update(item)
    record = payload.get('now')
    if isinstance(record, dict):
        keys.update(record)
    return [_FIELD_NAMES.get(key, key) for key in sorted(keys)]


class _ApiTrace:
    def __init__(self):
        self.calls = []
        self.original_request = WeatherTool._request

    def __enter__(self):
        weather_module._weather_cache.clear()

        def traced_request(path, params):
            call = {'path': path, 'success': False, 'payload': None, 'error': None}
            self.calls.append(call)
            try:
                payload = self.original_request(path, params)
                call.update(success=True, payload=payload)
                return payload
            except WeatherError as exc:
                call['error'] = str(exc)
                raise

        WeatherTool._request = staticmethod(traced_request)
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        WeatherTool._request = staticmethod(self.original_request)

    def show(self):
        print('\n--- 和风天气 API 调用检查 ---')
        if not self.calls:
            print('未发起 API 调用。')
        for call in self.calls:
            if call['success']:
                print(f'成功调取 API：{call["path"]}')
                fields = _returned_fields(call['payload'])
                print('获取到的字段：' + ('、'.join(fields) if fields else '接口响应中未发现数据字段'))
            else:
                print(f'未能成功调取 API：{call["path"]}')
                print(f'失败原因：{call["error"] or "接口请求失败"}')


def _choose_location(query: str) -> tuple[str, str] | None:
    """Show QWeather search results and let the user select a location ID."""
    data = WeatherTool._request(
        '/geo/v2/city/lookup', {'location': query, 'lang': 'zh', 'number': 10}
    )
    locations = data.get('location')
    if not isinstance(locations, list) or not locations:
        print('没有找到地点，请检查名称后重试。')
        return None

    candidates = []
    for item in locations:
        if not isinstance(item, dict) or not item.get('id'):
            continue
        label = '/'.join(str(item[key]) for key in ('adm1', 'adm2', 'name') if item.get(key))
        candidates.append((str(item['id']), label or '未命名地点'))
    if not candidates:
        print('地点搜索没有返回可用的候选项。')
        return None

    print('\n找到以下地点，请按行政区和名称选择：')
    for index, (_, label) in enumerate(candidates, start=1):
        print(f'{index}. {label}')
    print('0. 返回主菜单')
    while True:
        try:
            choice = input('请输入地点序号：').strip()
        except (KeyboardInterrupt, EOFError):
            print('\n已取消地点选择。')
            return None
        if choice == '0':
            return None
        if choice.isdigit() and 1 <= int(choice) <= len(candidates):
            return candidates[int(choice) - 1]
        print(f'序号无效，请输入 0 到 {len(candidates)}。')


def _query_weather(forecast: bool) -> None:
    query = input('请输入城市、区县或地点名称（例如：广州、从化区、广州城建职业学院）：').strip()
    if not query:
        print('城市名称不能为空，请重新选择功能。')
        return

    try:
        with _ApiTrace() as trace:
            selected = _choose_location(query)
            if selected is None:
                trace.show()
                return
            location_id, label = selected
            if forecast:
                weather_data = WeatherTool.get_weather_forecast(location_id)
                weather_data['forecasts'][0]['city'] = label + '（和风地点代表点）'
                formatted = WeatherTool.format_forecast_info(weather_data)
            else:
                weather_data = WeatherTool.get_weather(location_id)
                weather_data['lives'][0]['city'] = label + '（和风地点代表点）'
                formatted = WeatherTool.format_weather_info(weather_data)
        trace.show()
        print('\n--- 天气查询结果（以下显示具体数值）---')
        print(formatted)
    except WeatherError as exc:
        if 'trace' in locals():
            trace.show()
        print(f'天气查询失败：{exc}')
    except (KeyboardInterrupt, EOFError):
        raise
    except Exception:
        print('天气查询遇到未预期错误，请检查网络、配置和项目日志。')


def _check_api_only() -> None:
    print('\n选择要检查的天气接口：')
    print('1. 实时天气 API')
    print('2. 未来三天及逐小时预报 API')
    try:
        mode = input('请输入选项（1 或 2）：').strip()
    except (KeyboardInterrupt, EOFError):
        print('\n已取消 API 检查。')
        return
    if mode not in {'1', '2'}:
        print('选项无效，请输入 1 或 2。')
        return
    query = input('请输入城市、区县或地点名称（例如：广州）：').strip()
    if not query:
        print('地点名称不能为空。')
        return
    try:
        with _ApiTrace() as trace:
            selected = _choose_location(query)
            if selected is not None:
                location_id, _ = selected
                if mode == '1':
                    WeatherTool.get_weather(location_id)
                else:
                    WeatherTool.get_weather_forecast(location_id)
        trace.show()
        print('\n本模式只检查 API 状态和获取字段，不展示天气数值。')
    except WeatherError as exc:
        if 'trace' in locals():
            trace.show()
        print(f'API 检查失败：{exc}')
    except (KeyboardInterrupt, EOFError):
        print('\n已取消 API 检查。')
    except Exception:
        print('API 检查遇到未预期错误，请检查网络、配置和项目日志。')


def main() -> None:
    while True:
        print('\n===== 天气功能测试菜单 =====')
        print('1. 查询实时天气')
        print('2. 查询未来三天天气预报')
        print('3. 检查 API 调用状态和获取字段')
        print('0. 退出')
        try:
            choice = input('请输入选项（0、1、2 或 3）：').strip()
        except (KeyboardInterrupt, EOFError):
            print('\n已退出天气功能测试菜单。')
            return

        if choice == '0':
            print('已退出天气功能测试菜单。')
            return
        if choice == '1':
            _query_weather(forecast=False)
        elif choice == '2':
            _query_weather(forecast=True)
        elif choice == '3':
            _check_api_only()
        else:
            print('选项无效，请输入 0、1、2 或 3。')


if __name__ == '__main__':
    main()
