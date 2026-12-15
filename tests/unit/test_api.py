"""Tests for retained API infrastructure and drone assistant endpoints."""

from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient

from src.config.settings import get_settings


def _client():
    import src.api as api

    api._assistant_instance = None
    api.app.dependency_overrides[api.get_task_history] = lambda: MagicMock()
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


def _history_detail(task_id="a" * 32):
    return {
        "task_id": task_id,
        "task_no": 1,
        "thread_id": "thread-a",
        "current_revision": 2,
        "task_status": "needs_reassessment",
        "created_at": "2026-12-15T01:00:00+00:00",
        "updated_at": "2026-12-15T02:00:00+00:00",
        "revisions": [
            {
                "task_id": task_id,
                "revision": 2,
                "snapshot": {"battery_percent": 65},
                "changed_fields": ["battery_percent"],
                "created_at": "2026-12-15T02:00:00+00:00",
            }
        ],
        "evaluations": [
            {
                "evaluation_id": f"{task_id}:2",
                "task_id": task_id,
                "revision": 2,
                "evaluation_status": "incomplete",
                "input_snapshot": {"uav_status": {"battery_percent": 65}},
                "weather_snapshot": {},
                "sensor_snapshot": {},
                "result_snapshot": {
                    "status": "incomplete",
                    "final_report": {"pending_assessments": ["weather_risk"]},
                },
                "report_id": None,
                "created_at": "2026-12-15T02:00:01+00:00",
            }
        ],
    }


def test_history_task_list_and_detail_api():
    import src.api as api

    history = MagicMock()
    detail = _history_detail()
    history.list_tasks.return_value = [detail]
    history.get_task.return_value = detail
    with patch.dict(api.app.dependency_overrides, {api.get_task_history: lambda: history}):
        with TestClient(api.app) as client:
            listing = client.get("/api/tasks?limit=5")
            found = client.get(f"/api/tasks/{detail['task_id']}")
    assert listing.status_code == found.status_code == 200
    assert listing.json()["data"][0]["current_revision"] == 2
    assert "thread_id" not in listing.text
    assert found.json()["data"]["revisions"][0]["snapshot"]["battery_percent"] == 65
    assert found.json()["data"]["evaluations"][0]["evaluation_status"] == "incomplete"
    history.list_tasks.assert_called_once_with(5)


def test_history_task_messages_api_filters_internal_messages():
    import src.api as api

    task_id = "d" * 32
    history = MagicMock()
    history.get_thread_id.return_value = "thread-d"
    memory = MagicMock()
    memory.get_messages.return_value = [
        {"role": "user", "content": "我要执行巡检任务"},
        {"role": "system", "content": "内部提示词"},
        {"role": "assistant", "content": "请补充电量"},
        {"role": "tool", "content": "内部工具结果"},
    ]
    overrides = {
        api.get_task_history: lambda: history,
        api.get_chat_memory: lambda: memory,
    }
    with patch.dict(api.app.dependency_overrides, overrides):
        response = TestClient(api.app).get(f"/api/tasks/{task_id}/messages?limit=20")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "data": {
            "task_id": task_id,
            "messages": [
                {"role": "user", "content": "我要执行巡检任务"},
                {"role": "assistant", "content": "请补充电量"},
            ],
        },
    }
    assert "thread-d" not in response.text
    assert "内部提示词" not in response.text
    memory.get_messages.assert_called_once_with("thread-d", limit=20)


def test_history_task_messages_api_returns_404_or_empty_list():
    import src.api as api

    task_id = "e" * 32
    history = MagicMock()
    memory = MagicMock()
    overrides = {
        api.get_task_history: lambda: history,
        api.get_chat_memory: lambda: memory,
    }
    with patch.dict(api.app.dependency_overrides, overrides):
        client = TestClient(api.app)
        history.get_thread_id.return_value = None
        missing = client.get(f"/api/tasks/{task_id}/messages")
        history.get_thread_id.return_value = "thread-e"
        memory.get_messages.return_value = []
        empty = client.get(f"/api/tasks/{task_id}/messages")
    assert missing.status_code == 404
    assert empty.status_code == 200
    assert empty.json()["data"]["messages"] == []


def test_task_id_resumes_the_mapped_session_and_returns_metadata():
    import src.api as api

    task_id = "a" * 32
    assistant = MagicMock()
    assistant.achat = AsyncMock(return_value="请确认修改")
    assistant.aget_task_metadata = AsyncMock(
        return_value={
            "task_id": task_id,
            "task_revision": 2,
            "task_status": "awaiting_confirmation",
            "evaluation_status": "incomplete",
        }
    )
    history = MagicMock()
    history.get_thread_id.return_value = "thread-a"
    overrides = {
        api.get_assistant: lambda: assistant,
        api.get_task_history: lambda: history,
    }
    with patch.dict(api.app.dependency_overrides, overrides):
        response = TestClient(api.app).post(
            "/chat", json={"message": "把电量改成65%", "task_id": task_id}
        )
    assert response.status_code == 200
    assert response.json()["task_id"] == task_id
    assert response.json()["task_revision"] == 2
    assistant.achat.assert_awaited_once_with(
        "把电量改成65%", chat_history=[], session_id="thread-a"
    )


def test_task_id_rejects_missing_conflicting_or_client_history():
    import src.api as api

    task_id = "b" * 32
    assistant = MagicMock()
    history = MagicMock()
    overrides = {
        api.get_assistant: lambda: assistant,
        api.get_task_history: lambda: history,
    }
    with patch.dict(api.app.dependency_overrides, overrides):
        client = TestClient(api.app)
        history.get_thread_id.return_value = None
        assert client.post("/chat", json={"message": "继续", "task_id": task_id}).status_code == 404
        history.get_thread_id.return_value = "thread-a"
        conflict = client.post(
            "/chat",
            json={"message": "继续", "task_id": task_id, "session_id": "thread-b"},
        )
        explicit = client.post(
            "/chat",
            json={"message": "继续", "task_id": task_id, "chat_history": []},
        )
    assert conflict.status_code == 409
    assert explicit.status_code == 400


def test_stream_final_event_contains_structured_task_metadata():
    import src.api as api

    task_id = "c" * 32
    assistant = MagicMock()

    async def stream(*args, **kwargs):
        yield {"type": "final", "content": "完成"}

    assistant.astream_chat = stream
    assistant.aget_task_metadata = AsyncMock(
        return_value={
            "task_id": task_id,
            "task_revision": 3,
            "task_status": "needs_reassessment",
            "evaluation_status": "incomplete",
        }
    )
    history = MagicMock()
    history.get_thread_id.return_value = "thread-c"
    overrides = {
        api.get_assistant: lambda: assistant,
        api.get_task_history: lambda: history,
    }
    with patch.dict(api.app.dependency_overrides, overrides):
        response = TestClient(api.app).post(
            "/chat/stream", json={"message": "继续", "task_id": task_id}
        )
    assert response.status_code == 200
    assert '"task_revision": 3' in response.text
    assert '"evaluation_status": "incomplete"' in response.text
