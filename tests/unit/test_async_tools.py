"""Async HTTP and weather tool tests retained for the drone prototype."""

import httpx
import pytest

from src.utils import http as http_utils


@pytest.mark.asyncio
async def test_async_weather_tool_uses_async_http(monkeypatch, mock_env_vars):
    from src.tools.amap import weather

    async def fake_get(url, params=None, cache_key=None, timeout=None):
        return {"status": "1", "lives": [{"city": "北京", "weather": "晴"}]}

    monkeypatch.setattr(weather, "acached_json_get", fake_get)
    result = await weather.WeatherTool.aget_weather("北京")
    assert result["lives"][0]["weather"] == "晴"


@pytest.mark.asyncio
async def test_acached_json_get_uses_async_client(monkeypatch, mock_env_vars):
    class Response:
        status_code = 200

        def json(self):
            return {"status": "1", "value": 3}

        def raise_for_status(self):
            return None

    class FakeClient:
        async def get(self, *args, **kwargs):
            return Response()

    monkeypatch.setattr(http_utils, "_get_async_client", lambda: FakeClient())
    http_utils.clear_cache()
    result = await http_utils.acached_json_get("https://example.invalid", {}, cache_key="test")
    assert result["value"] == 3
    http_utils.clear_cache()
