"""StateGraph structure and state-transfer tests using test-only mock tools."""

from src.risk_tools import (
    comprehensive_assessment,
    energy_assessment,
    micro_weather_assessment,
    payload_assessment,
    route_selection,
    task_assessment,
    weather_assessment,
)
from src.workflows import build_flight_graph


def test_mock_tools_run_in_order_and_pass_results_through_state(monkeypatch):
    calls = []
    received = {}
    mock_results = {
        "weather": {"status": "success", "risk_score": 20, "test_mode": True},
        "micro_weather": {"status": "success", "risk_score": 15, "test_mode": True},
        "payload": {"status": "success", "risk_score": 10, "test_mode": True},
        "energy": {"status": "success", "remaining_energy": 65, "test_mode": True},
        "task": {"status": "success", "risk_score": 25, "test_mode": True},
        "comprehensive": {"status": "success", "test_mode": True},
        "route": {
            "status": "success",
            "all_routes": [{"route_id": "test-route", "test_mode": True}],
            "best_route": {"route_id": "test-route", "test_mode": True},
            "test_mode": True,
        },
    }
    tool_modules = {
        "weather": weather_assessment,
        "micro_weather": micro_weather_assessment,
        "payload": payload_assessment,
        "energy": energy_assessment,
        "task": task_assessment,
        "comprehensive": comprehensive_assessment,
        "route": route_selection,
    }

    for name, module in tool_modules.items():
        def mock_run(data, tool_name=name):
            calls.append(tool_name)
            received[tool_name] = data
            if tool_name == "comprehensive":
                return {**mock_results[tool_name], "received_data": data}
            return mock_results[tool_name]

        monkeypatch.setattr(module, "run", mock_run)

    initial_state = {
        "user_input": "测试巡检任务",
        "task_params": {"task_id": "test-task"},
        "uav_params": {"model": "TEST-UAV"},
        "weather_data": {"temperature_c": 22, "test_mode": True},
        "sensor_data": {"wind_ms": 2, "test_mode": True},
        "route_candidates": [{"route_id": "test-route", "test_mode": True}],
    }

    result = build_flight_graph().invoke(initial_state)

    assert calls == [
        "weather", "micro_weather", "payload", "energy", "task", "comprehensive", "route"
    ]
    assert result["weather_risk"] == mock_results["weather"]
    assert result["micro_weather_risk"] == mock_results["micro_weather"]
    assert result["payload_risk"] == mock_results["payload"]
    assert result["energy_result"] == mock_results["energy"]
    assert result["task_risk"] == mock_results["task"]

    comprehensive_inputs = received["comprehensive"]
    assert comprehensive_inputs == {
        "weather_risk": mock_results["weather"],
        "micro_weather_risk": mock_results["micro_weather"],
        "payload_risk": mock_results["payload"],
        "energy_result": mock_results["energy"],
        "task_risk": mock_results["task"],
    }
    assert result["comprehensive_risk"]["received_data"] == comprehensive_inputs
    assert result["route_results"] == mock_results["route"]["all_routes"]
    assert result["recommended_route"] == mock_results["route"]["best_route"]
    assert result["status"] == "completed"
    assert result["final_report"]["pending_assessments"] == []


def test_unimplemented_tools_finish_as_incomplete_without_fake_scores():
    result = build_flight_graph().invoke({"user_input": "空输入占位检查"})

    assert result["status"] == "incomplete"
    assert set(result["final_report"]["pending_assessments"]) == {
        "weather_risk", "micro_weather_risk", "payload_risk", "energy_result",
        "task_risk", "comprehensive_risk", "route_selection",
    }
    for key in (
        "micro_weather_risk", "payload_risk", "energy_result",
        "comprehensive_risk", "route_selection",
    ):
        assert result[key]["status"] == "not_implemented"
        assert result[key]["risk_score"] is None
        assert result[key]["test_mode"] is False
    assert result["weather_risk"]["status"] == "error"
    assert result["weather_risk"]["risk_score"] is None
    assert result["task_risk"]["status"] == "error"
    assert result["task_risk"].get("risk_score") is None


def test_weather_node_adapts_uav_model_name_without_changing_task_model(monkeypatch):
    received = {}

    def mock_weather(data):
        received.update(data)
        return {"status": "error", "risk_score": None}

    monkeypatch.setattr(weather_assessment, "run", mock_weather)
    monkeypatch.setattr(micro_weather_assessment, "run", lambda data: {"status": "not_implemented"})
    monkeypatch.setattr(payload_assessment, "run", lambda data: {"status": "not_implemented"})
    monkeypatch.setattr(energy_assessment, "run", lambda data: {"status": "not_implemented"})
    monkeypatch.setattr(task_assessment, "run", lambda data: {"status": "not_implemented"})
    monkeypatch.setattr(comprehensive_assessment, "run", lambda data: {"status": "not_implemented"})
    monkeypatch.setattr(route_selection, "run", lambda data: {"status": "not_implemented", "all_routes": [], "best_route": None})

    build_flight_graph().invoke({
        "uav_params": {"model": "DJI M350 RTK"},
        "task_params": {"scenario": "光伏组件与阵列运行巡检"},
        "uav_status": {"battery_percent": 85},
    })

    assert received["uav_params"]["model"] == "M350 RTK"
    assert received["task_params"]["scenario"] == "光伏组件与阵列运行巡检"
