from src.tools.amap.weather import WeatherError, WeatherTool, coordinate


def test_city_lookup_and_current_weather(monkeypatch, mock_env_vars):
    calls = []
    def request(path, params):
        calls.append((path, params))
        if path.endswith('lookup'):
            return {'location': [{'id': '101010100', 'name': '北京', 'adm1': '北京', 'adm2': '北京'}]}
        return {'now': {'text': '晴', 'temp': '25', 'windSpeed': '12', 'windScale': '3'}}
    monkeypatch.setattr(WeatherTool, '_request', staticmethod(request))
    data = WeatherTool.get_weather('北京')
    assert data['lives'][0]['weather'] == '晴'
    assert data['lives'][0]['windspeed'] == '12'
    assert calls[1][1]['location'] == '101010100'
    assert '城市代表点' in WeatherTool.format_weather_info(data)


def test_forecast_maps_daily_records(monkeypatch, mock_env_vars):
    monkeypatch.setattr(WeatherTool, '_location', classmethod(lambda cls, city: ('101010100', '北京（城市代表点）')))
    monkeypatch.setattr(WeatherTool, '_request', staticmethod(lambda path, params: {'daily': [{'fxDate': '2026-12-10', 'textDay': '晴', 'tempMax': '8', 'tempMin': '-2', 'windDirDay': '北风', 'windScaleDay': '3'}]}))
    data = WeatherTool.get_weather_forecast('北京')
    formatted = WeatherTool.format_forecast_info(data)
    assert '2026-12-10' in formatted and '晴' in formatted


def test_coordinates_are_validated():
    assert coordinate('116.41,39.92') == '116.41,39.92'
    try:
        coordinate('181,0')
    except WeatherError as exc:
        assert '范围' in str(exc)
    else:
        raise AssertionError('out of range coordinates should fail')


def test_city_ambiguity_requires_user_clarification(monkeypatch, mock_env_vars):
    monkeypatch.setattr(WeatherTool, '_request', staticmethod(lambda path, params: {'location': [{'id': '1'}, {'id': '2'}]}))
    try:
        WeatherTool.get_weather('同名城市')
    except WeatherError as exc:
        assert '多个' in str(exc)
    else:
        raise AssertionError('ambiguous city should fail closed')


class TestWeatherFormatting:
    def test_format_weather_info_success(self):
        """测试格式化天气信息。"""
        weather_data = {
            "lives": [
                {
                    "city": "北京",
                    "weather": "晴",
                    "temperature": "25",
                    "winddirection": "北",
                    "windpower": "3",
                    "humidity": "45",
                    "reporttime": "2024-01-01 12:00:00",
                }
            ]
        }
        result = WeatherTool.format_weather_info(weather_data)
        assert "北京" in result
        assert "晴" in result
        assert "25" in result

    def test_format_weather_info_empty(self):
        """测试格式化空天气信息。"""
        result = WeatherTool.format_weather_info({})
        assert result == "暂无天气信息"

    def test_format_forecast_info_success(self):
        """测试格式化天气预报信息。"""
        weather_data = {
            "forecasts": [
                {
                    "city": "北京",
                    "casts": [
                        {
                            "date": "2024-01-01",
                            "week": "1",
                            "dayweather": "晴",
                            "nightweather": "多云",
                            "daytemp": "25",
                            "nighttemp": "15",
                            "daywind": "北",
                            "daypower": "3",
                        }
                    ],
                }
            ]
        }
        result = WeatherTool.format_forecast_info(weather_data)
        assert "北京" in result
        assert "2024-01-01" in result
        assert "周一" in result
        assert "晴" in result

    def test_format_forecast_info_empty(self):
        """测试格式化空预报信息。"""
        assert WeatherTool.format_forecast_info({}) == "暂无天气预报信息"
        assert WeatherTool.format_forecast_info({"forecasts": []}) == "暂无天气预报信息"

    def test_get_dressing_advice_hot(self):
        """测试高温穿搭建议。"""
        weather_data = {
            "lives": [{"temperature": "35", "weather": "晴", "windpower": "2"}]
        }
        result = WeatherTool.get_dressing_advice(weather_data)
        assert "短袖" in result
        assert "防晒" in result

    def test_get_dressing_advice_cold(self):
        """测试低温穿搭建议。"""
        weather_data = {
            "lives": [{"temperature": "5", "weather": "晴", "windpower": "2"}]
        }
        result = WeatherTool.get_dressing_advice(weather_data)
        assert "羽绒服" in result
        assert "保暖" in result

    def test_get_dressing_advice_rainy(self):
        """测试雨天穿搭建议。"""
        weather_data = {
            "lives": [{"temperature": "20", "weather": "小雨", "windpower": "2"}]
        }
        result = WeatherTool.get_dressing_advice(weather_data)
        assert "雨具" in result
        assert "防滑鞋" in result

    def test_get_dressing_advice_windy(self):
        """测试大风天穿搭建议。"""
        weather_data = {
            "lives": [{"temperature": "20", "weather": "晴", "windpower": "5"}]
        }
        result = WeatherTool.get_dressing_advice(weather_data)
        assert "防风外套" in result


def test_http_auth_and_success_cache(monkeypatch, mock_env_vars):
    from types import SimpleNamespace

    from src.tools.amap import weather
    from src.utils.http import TTLCache
    calls = []
    settings = SimpleNamespace(QWEATHER_API_HOST='example.qweatherapi.com',
                               QWEATHER_API_KEY='dummy-private-key', HTTP_TIMEOUT=5, CACHE_TTL=60)
    def get(url, **kwargs):
        calls.append((url, kwargs))
        return SimpleNamespace(status_code=200, json=lambda: {'code': '200', 'now': {'text': '晴'}})
    monkeypatch.setattr(weather, 'get_settings', lambda: settings)
    monkeypatch.setattr(weather, 'get_session', lambda: SimpleNamespace(get=get))
    monkeypatch.setattr(weather, '_weather_cache', TTLCache())
    params = {'location': '116.41,39.92'}
    WeatherTool._request('/v7/weather/now', params)
    WeatherTool._request('/v7/weather/now', params)
    assert len(calls) == 1
    url, kwargs = calls[0]
    assert url == 'https://example.qweatherapi.com/v7/weather/now'
    assert kwargs['headers'] == {'X-QW-Api-Key': 'dummy-private-key'}
    assert 'dummy-private-key' not in str(kwargs['params'])
    assert kwargs['allow_redirects'] is False


def test_http_errors_are_safe_and_not_cached(monkeypatch, mock_env_vars):
    from types import SimpleNamespace

    import pytest

    from src.tools.amap import weather
    from src.utils.http import TTLCache
    calls = []
    settings = SimpleNamespace(QWEATHER_API_HOST='example.qweatherapi.com',
                               QWEATHER_API_KEY='dummy-private-key', HTTP_TIMEOUT=5, CACHE_TTL=60)
    def get(*args, **kwargs):
        calls.append(1)
        return SimpleNamespace(status_code=401)
    monkeypatch.setattr(weather, 'get_settings', lambda: settings)
    monkeypatch.setattr(weather, 'get_session', lambda: SimpleNamespace(get=get))
    monkeypatch.setattr(weather, '_weather_cache', TTLCache())
    for _ in range(2):
        with pytest.raises(WeatherError) as exc:
            WeatherTool._request('/v7/weather/now', {})
        assert 'dummy-private-key' not in str(exc.value)
    assert len(calls) == 2
    settings.QWEATHER_API_KEY = ''
    with pytest.raises(WeatherError, match='QWEATHER_API_KEY'):
        WeatherTool._request('/v7/weather/now', {})
    assert len(calls) == 2


def test_coordinates_bypass_city_search(monkeypatch):
    def unexpected(*args, **kwargs):
        raise AssertionError('坐标不应调用城市搜索')
    monkeypatch.setattr(WeatherTool, '_request', staticmethod(unexpected))
    assert WeatherTool._location('116.41,39.92')[0] == '116.41,39.92'


def test_malformed_city_lookup_is_safe(monkeypatch):
    import pytest
    for locations in ({'id': '123'}, [None], ['bad'], []):
        monkeypatch.setattr(WeatherTool, '_request',
                            staticmethod(lambda path, params: {'location': locations}))
        with pytest.raises(WeatherError):
            WeatherTool._location('北京')
