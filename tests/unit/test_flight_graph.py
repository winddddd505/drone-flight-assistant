"""StateGraph structure and state-transfer tests using test-only mock tools."""

from unittest.mock import MagicMock

import pytest
from langgraph.types import Command

from src.risk_tools import (
    comprehensive_assessment,
    energy_assessment,
    micro_weather_assessment,
    payload_assessment,
    route_selection,
    task_assessment,
    weather_assessment,
)
from src.tools.amap.weather import WeatherError, WeatherTool
from src.workflows import build_flight_graph
from src.workflows.flight_intake import FlightTaskExtraction
from src.workflows.intent_nodes import IntentClassification
from src.workflows.main_graph import _task_forecast, build_main_graph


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
        "weather", "micro_weather", "payload", "energy", "task", "route", "comprehensive"
    ]
    assert result["weather_risk"] == mock_results["weather"]
    assert result["micro_weather_risk"] == mock_results["micro_weather"]
    assert result["payload_risk"] == mock_results["payload"]
    assert result["energy_result"] == mock_results["energy"]
    assert result["task_risk"] == mock_results["task"]

    comprehensive_inputs = received["comprehensive"]
    assert comprehensive_inputs == {
        "weather_data": initial_state["weather_data"],
        "uav_params": initial_state["uav_params"],
        "micro_weather_risk": mock_results["micro_weather"],
        "payload_risk": mock_results["payload"],
        "route_selection": mock_results["route"],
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
        "weather_risk", "payload_risk", "energy_result",
        "task_risk", "comprehensive_risk", "route_selection",
    }
    for key in (
        "micro_weather_risk",
    ):
        assert result[key]["status"] == "not_implemented"
        assert result[key]["risk_score"] is None
        assert result[key]["test_mode"] is False
    assert result["weather_risk"]["status"] == "error"
    assert result["weather_risk"]["risk_score"] is None
    assert result["payload_risk"]["status"] == "error"
    assert result["payload_risk"]["risk_score"] is None
    assert result["energy_result"]["status"] == "error"
    assert result["route_selection"]["status"] == "error"
    assert result["comprehensive_risk"]["status"] == "error"
    assert result["task_risk"]["status"] == "error"
    assert result["task_risk"].get("risk_score") is None


def test_payload_without_weight_explains_why_assessment_is_unavailable():
    result = build_flight_graph().invoke({"uav_params": {"model": "DJI M4T"}})

    assert result["payload_risk"]["status"] == "error"
    assert result["payload_risk"]["reasons"] == ["缺少载荷重量，无法评估。"]


def test_chat_confirms_and_reassesses_payload_weight(monkeypatch):
    monkeypatch.setattr(WeatherTool, "_location", MagicMock(side_effect=WeatherError("地点查询失败。")))
    classifier = MagicMock()
    classifier.invoke.side_effect = [
        IntentClassification(intent="flight_task", reason="test"),
        IntentClassification(intent="task_update", reason="test"),
    ]
    extractor = MagicMock()
    extractor.invoke.side_effect = [
        FlightTaskExtraction(
            execution_time="2026-12-18T09:00:00+08:00",
            uav_model="DJI M4T",
            mission_type="巡检",
            battery_percent=90,
            payload_weight_text="100",
        ),
        FlightTaskExtraction(),
        FlightTaskExtraction(payload_weight_text="0.22 公斤"),
    ]
    graph = build_main_graph(classifier, extractor, flight_executor=build_flight_graph())
    config = {"configurable": {"thread_id": "payload-chat"}}

    missing_unit = graph.invoke(
        {"user_input": "评估2026-12-18T09:00:00+08:00的DJI M4T巡检任务，电量90%，载荷100"},
        config,
    )
    assert "单位是克还是公斤" in missing_unit["assistant_response"]
    assert not missing_unit["flight_result"]

    ready = graph.invoke(Command(resume="克"), config)
    assert "请确认" in ready["assistant_response"]
    assert ready["flight_draft"]["payload_weight_g"] == 100
    first = graph.invoke(Command(resume="确认"), config)
    assert "低风险（载荷利用率 50%）" in first["assistant_response"]
    assert "能耗分项筛选结果为 R1（预设航线）" in first["assistant_response"]
    assert "当前电量为90%" in first["assistant_response"]

    update = graph.invoke({"user_input": "把刚才任务的载荷改为0.22公斤"}, config)
    assert update["flight_draft"]["payload_weight_g"] == 220
    second = graph.invoke(Command(resume="确认"), config)
    assert second["task_revision"] == 2
    assert second["changed_fields"] == ["payload_weight_g"]
    assert "硬性不满足（载荷利用率 110%）" in second["assistant_response"]


def test_preset_route_reassesses_r3_and_reports_battery_reserve():
    graph = build_flight_graph()
    inputs = {"uav_params": {"model": "DJI M4T"}, "task_params": {"scenario": "场区测绘"}}
    r3 = graph.invoke({**inputs, "uav_status": {"battery_percent": 22}})
    assert r3["energy_result"]["r3_triggered"] is True
    assert r3["recommended_route"]["route"] == "R3"
    assert [item["route"] for item in r3["route_results"]] == ["R1", "R3"]
    stopped = graph.invoke({**inputs, "uav_status": {"battery_percent": 20}})
    assert stopped["recommended_route"] is None
    assert stopped["route_selection"]["selected_route"] == "禁止航行"
    assert stopped["route_results"] == []


@pytest.mark.parametrize(("wind", "rain", "expected", "score"), [
    (5, 0, "低风险", 1.9),
    (12, 0, "强制禁飞", None),
    (5, None, "无法评估", None),
])
def test_chat_comprehensive_report_from_confirmed_weather(monkeypatch, wind, rain, expected, score):
    locate = MagicMock(side_effect=[WeatherError("农场名称未匹配。"), ("101280108", "从化")])
    hourly = {
        "time": "2026-12-18T09:00+08:00", "windspeed": wind * 3.6,
        "temperature": 20, "humidity": 50, "visibility": 20,
    }
    if rain is not None:
        hourly["precip"] = rain
    query = MagicMock(return_value={"forecasts": [{"hourly": [hourly]}]})
    monkeypatch.setattr(WeatherTool, "_location", locate)
    monkeypatch.setattr(WeatherTool, "get_weather_forecast", query)
    classifier, extractor = MagicMock(), MagicMock()
    classifier.invoke.return_value = IntentClassification(intent="flight_task", reason="test")
    extractor.invoke.return_value = FlightTaskExtraction(
        execution_time="2026-12-18T09:00:00+08:00",
        uav_model="DJI M4T",
        mission_type="巡检",
        battery_percent=90,
        payload_weight_text="100 克",
    )
    graph = build_main_graph(classifier, extractor, flight_executor=build_flight_graph())
    config = {"configurable": {"thread_id": "weather-chat"}}
    draft = graph.invoke({"user_input": "请评估巡检任务"}, config)
    assert "固定作业地点" in draft["assistant_response"]
    locate.assert_not_called()
    assert not draft["flight_result"]
    done = graph.invoke(Command(resume="确认"), config)
    flight = done["flight_result"]
    report = flight["comprehensive_risk"]
    actual_score = report["comprehensive_risk"]["risk_score"]
    if score is None:
        assert actual_score is None
    else:
        assert actual_score == pytest.approx(score)
        assert flight["status"] == "completed"
        assert "综合风险值为1.9" in done["assistant_response"]
    assert expected in done["assistant_response"]
    assert "评估结论" in done["assistant_response"]
    assert "原因分析" in done["assistant_response"]
    conclusion, details = done["assistant_response"].split("\n\n", 1)
    assert "R1" not in conclusion
    assert "能耗分项筛选结果为 R1" in details
    assert "载荷未评估" not in details
    assert details.count("载荷利用率 50%") == 1
    assert locate.call_args.args == ("广州市从化区",)
    query.assert_called_once_with("101280108")
    assert "气象来源为和风天气，预报地点为广州市从化区" in done["assistant_response"]
    assert "使用从化区代表点预报" in done["assistant_response"]
    assert "微气象数据未提供" in done["assistant_response"]


def test_exact_farm_forecast_reports_an_uncovered_hour_without_falling_back(monkeypatch):
    locate = MagicMock(return_value=("101280108", "农场"))
    query = MagicMock(return_value={"forecasts": [{"hourly": [
        {"time": "2026-12-18T09:00+08:00"},
    ]}]})
    monkeypatch.setattr(WeatherTool, "_location", locate)
    monkeypatch.setattr(WeatherTool, "get_weather_forecast", query)

    weather, gaps = _task_forecast({
        "execution_time": "2026-12-18T01:00:00+00:00",
        "work_end": "2026-12-18T02:30:00+00:00",
    })

    locate.assert_called_once()
    query.assert_called_once_with("101280108")
    assert weather["forecast_context"]["fallback"] is False
    assert weather["forecast_context"]["end"] == "2026-12-18T11:00+08:00"
    assert gaps == ["和风逐小时预报未完整覆盖作业时段。"]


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
