"""Tests for retained API infrastructure and drone assistant endpoints."""

from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from src.config.settings import get_settings


def _client():
    import src.api as api

    api._assistant_instance = None
    return TestClient(api.app)


def test_root_and_health_contract():
    response = _client().get("/")
    assert response.status_code == 200
    assert response.json()["status"] == "running"


def test_chat_uses_assistant():
    with patch("src.agents.travel_assistant.TravelAssistant") as assistant:
        assistant.return_value.achat = AsyncMock(return_value="已收到")
        response = _client().post("/chat", json={"message": "飞行前检查什么？"})
        assistant.return_value.achat.assert_awaited_once_with(
            "飞行前检查什么？", chat_history=[], session_id="default"
        )
    assert response.status_code == 200
    assert response.json() == {"response": "已收到"}


def test_chat_rejects_empty_message():
    with patch("src.agents.travel_assistant.TravelAssistant"):
        response = _client().post("/chat", json={"message": ""})
    assert response.status_code == 422


def test_explicit_empty_history_does_not_enable_file_memory():
    with patch("src.agents.travel_assistant.TravelAssistant") as assistant:
        assistant.return_value.achat = AsyncMock(return_value="已收到")
        response = _client().post(
            "/chat", json={"message": "你好", "session_id": "chat-1", "chat_history": []}
        )
        assistant.return_value.achat.assert_awaited_once_with(
            "你好", chat_history=[], session_id="chat-1"
        )
    assert response.status_code == 200


def test_weather_endpoint():
    with patch(
        "src.tools.amap.weather.WeatherTool.aget_weather",
        new=AsyncMock(return_value={"lives": []}),
    ), patch(
        "src.tools.amap.weather.WeatherTool.format_weather_info", return_value="晴"
    ):
        response = _client().get("/weather/北京")
    assert response.status_code == 200
    assert response.json()["data"] == "晴"


def test_removed_travel_endpoints_are_not_registered():
    paths = {route.path for route in _client().app.routes}
    for path in ("/plan", "/spots/{city}", "/food/{city}", "/hotels/{city}", "/route/driving"):
        assert path not in paths


def test_llm_config_is_masked(mock_env_vars, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "qwen")
    monkeypatch.setenv("LLM_API_KEY", "test-secret-key-123456")
    get_settings.cache_clear()
    response = _client().get("/config/llm")
    assert response.status_code == 200
    assert "test-secret-key-123456" not in response.text
    assert "****" in response.json()["data"]["api_key"]
    get_settings.cache_clear()


def test_drone_prototype_page_is_served():
    response = _client().get("/web/")
    assert response.status_code == 200
    assert "无人机飞行条件助手" in response.text
    assert "飞行判定尚未接入" in response.text
