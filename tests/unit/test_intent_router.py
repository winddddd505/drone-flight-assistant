"""意图与飞行流程测试，不调用真实模型或网络服务。"""
import asyncio
import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from src.agents.travel_assistant import TravelAssistant
from src.memory.file_memory import FileMemory
from src.workflows import build_flight_graph
from src.workflows.checkpointer import SQLiteCheckpointer
from src.workflows.flight_intake import (
    MISSION_SCENARIOS,
    FlightTaskExtraction,
    extract_and_validate_flight_task,
)
from src.workflows.intent_nodes import IntentClassification
from src.workflows.main_graph import build_main_graph
from src.workflows.task_history import TaskHistory


def _graph(intent, reason="test"):
    classifier = MagicMock()
    classifier.invoke.return_value = IntentClassification(intent=intent, reason=reason)
    extractor = MagicMock()
    extractor.invoke.return_value = FlightTaskExtraction()
    return build_main_graph(classifier, extractor), classifier


def test_graph_routes_open_question_to_react_agent():
    graph, classifier = _graph("open_question")
    result = graph.invoke(
        {"user_input": "如何开发气象风险评估工具？"}, config=_task_config("open-test")
    )

    assert result["route"] == "react_agent"
    assert result["intent"] == "open_question"
    classifier.invoke.assert_called_once()


def test_graph_routes_flight_task_without_starting_assessment():
    graph, _ = _graph("flight_task")
    result = graph.invoke(
        {"user_input": "明天用 M350 执行巡检，帮我评估能不能飞"},
        config=_task_config("flight-test"),
    )

    assert result["route"] == "flight_task"
    assert "还需要提供" in result["assistant_response"]
    assert "risk_score" not in result
    assert len(result["missing_fields"]) == 4


def test_graph_clarifies_ambiguous_intent_and_classifier_failure():
    graph, _ = _graph("ambiguous")
    result = graph.invoke(
        {"user_input": "帮我看看无人机的情况"}, config=_task_config("ambiguous-test")
    )
    assert result["route"] == "clarify"
    assert "具体飞行任务" in result["assistant_response"]

    classifier = MagicMock()
    classifier.invoke.side_effect = RuntimeError("provider unavailable")
    result = build_main_graph(classifier).invoke(
        {"user_input": "你好"}, config=_task_config("classifier-failure-test")
    )
    assert result["route"] == "clarify"
    assert "无法可靠判断" in result["assistant_response"]


def _assistant():
    assistant = TravelAssistant.__new__(TravelAssistant)
    assistant.memory = MagicMock(spec=FileMemory)
    assistant.intent_classifier = MagicMock()
    assistant.flight_extractor = MagicMock()
    assistant.agent = MagicMock()
    return assistant


def _set_intent(assistant, intent):
    assistant.intent_classifier.invoke.return_value = IntentClassification(
        intent=intent, reason="test"
    )
    assistant.intent_graph = build_main_graph(
        assistant.intent_classifier, assistant.flight_extractor
    )


def test_chat_routes_open_question_and_does_not_send_flight_task_to_agent():
    assistant = _assistant()
    _set_intent(assistant, "open_question")
    assistant.agent.invoke.return_value = {"messages": [AIMessage(content="回答")]}
    assert assistant.chat("怎么使用？", session_id="open") == "回答"
    assistant.agent.invoke.assert_called_once()

    _set_intent(assistant, "flight_task")
    assistant.flight_extractor.invoke.return_value = FlightTaskExtraction(
        execution_time="2026-12-15T09:00:00+08:00",
        uav_model="DJI M350 RTK",
        mission_type="巡检",
        battery_percent=85,
    )
    response = assistant.chat("帮我评估明天的巡检任务", session_id="flight")
    assert "光伏组件与阵列运行巡检" in response
    assert "85%" in response
    assert "不会启动风险评估" in response
    assert assistant.agent.invoke.call_count == 1


def test_async_and_streaming_clarify_without_calling_agent():
    assistant = _assistant()
    _set_intent(assistant, "ambiguous")
    response = asyncio.run(assistant.achat("帮我看看", session_id="async"))
    assert "具体飞行任务" in response
    assert assistant.agent.ainvoke.call_count == 0

    async def collect():
        return [event async for event in assistant.astream_chat("帮我看看", session_id="stream")]

    events = asyncio.run(collect())
    assert events[-1]["type"] == "final"
    assert "具体飞行任务" in events[-1]["content"]
    assert assistant.agent.astream_events.call_count == 0


def test_flight_intake_maps_mission_types_and_validates_values():
    extractor = MagicMock()
    extractor.invoke.return_value = FlightTaskExtraction(
        execution_time="2026-12-15T09:00:00+08:00",
        uav_model="DJI M400",
        mission_type="植保",
        battery_percent=100,
    )
    result = extract_and_validate_flight_task(
        {"user_input": "明天9点用 DJI M400 执行植保，满电"}, extractor
    )
    assert result["missing_fields"] == []
    assert result["validation_errors"] == []
    assert "农业植保" in result["assistant_response"]
    assert "不会启动风险评估" in result["assistant_response"]

    for mission_type, scenario in MISSION_SCENARIOS.items():
        extractor.invoke.return_value = FlightTaskExtraction(
            execution_time="2026-12-15T09:00:00+08:00",
            uav_model="DJI M400",
            mission_type=mission_type,
            battery_percent=100,
        )
        result = extract_and_validate_flight_task(
            {"user_input": f"执行{mission_type}任务"}, extractor
        )
        assert result["missing_fields"] == []
        assert f"{mission_type}（{scenario}）" in result["assistant_response"]

    extractor.invoke.return_value = FlightTaskExtraction(
        execution_time="2026-12-15T09:00:00",
        uav_model="未知机型",
        mission_type="航拍",
        battery_percent=120,
    )
    result = extract_and_validate_flight_task({"user_input": "任务内容"}, extractor)
    assert len(result["validation_errors"]) == 4
    assert "+08:00" in result["assistant_response"]
    assert "测绘（场区测绘）" in result["assistant_response"]
    assert "0 到 100" in result["assistant_response"]
    assert "通过格式检查" not in result["assistant_response"]


def _resumable_flight_graph(extractions):
    classifier = MagicMock()
    classifier.invoke.return_value = IntentClassification(
        intent="flight_task", reason="test"
    )
    extractor = MagicMock()
    extractor.invoke.side_effect = extractions
    return build_main_graph(classifier, extractor, checkpointer=MemorySaver())


def _task_config(thread_id="stage-three-test"):
    return {"configurable": {"thread_id": thread_id}}


@pytest.fixture
def history_db():
    path = Path(__file__).resolve().parents[1] / ".tmp" / f"history-{uuid4().hex}.db"
    try:
        yield path
    finally:
        path.unlink(missing_ok=True)


def test_task_history_assigns_stable_numbers_to_legacy_records(history_db):
    with closing(sqlite3.connect(history_db)) as db, db:
        db.execute(
            """
            CREATE TABLE task_records (
                task_id TEXT PRIMARY KEY, thread_id TEXT NOT NULL,
                current_revision INTEGER NOT NULL, task_status TEXT NOT NULL,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            )
            """
        )
        db.executemany(
            "INSERT INTO task_records VALUES (?, ?, 1, 'ready', ?, ?)",
            [
                ("b" * 32, "thread-b", "2026-12-15T02:00:00+00:00", "2026-12-15T02:00:00+00:00"),
                ("a" * 32, "thread-a", "2026-12-15T01:00:00+00:00", "2026-12-15T01:00:00+00:00"),
            ],
        )

    history = TaskHistory(history_db)
    assert history.get_task("a" * 32)["task_no"] == 1
    assert history.get_task("b" * 32)["task_no"] == 2
    assert TaskHistory(history_db).get_task("a" * 32)["task_no"] == 1


def test_confirmed_task_updates_version_and_invalidates_old_evaluation(history_db):
    classifier, extractor, executor = MagicMock(), MagicMock(), MagicMock()
    classifier.invoke.side_effect = [
        IntentClassification(intent=intent, reason="test")
        for intent in ("flight_task", "open_question", "task_update", "task_update", "task_update")
    ]
    extractor.invoke.side_effect = [
        FlightTaskExtraction(
            execution_time="2026-12-16T09:00:00+08:00",
            uav_model="DJI M350 RTK",
            mission_type="巡检",
            battery_percent=85,
        ),
        FlightTaskExtraction(battery_percent=85),
        FlightTaskExtraction(battery_percent=60),
        FlightTaskExtraction(battery_percent=65),
    ]
    # 模拟旧版本有完整结果，新版本暂时缺少评估工具。
    executor.invoke.side_effect = [
        {"status": "completed", "final_report": {"pending_assessments": [], "summary": "旧报告"}},
        {
            "status": "incomplete",
            "weather_data": {"source": "测试气象快照"},
            "sensor_data": {"source": "测试传感器快照"},
            "final_report": {"pending_assessments": ["weather_risk"]},
        },
    ]

    def reopen_graph():
        return build_main_graph(classifier, extractor, SQLiteCheckpointer(history_db), executor)

    graph = reopen_graph()
    config = _task_config("versioned-task")

    draft = graph.invoke({"user_input": "评估巡检任务"}, config)
    task_id = draft["task_id"]
    assert draft["task_revision"] == 1
    assert draft["task_status"] == "awaiting_confirmation"
    assert TaskHistory(history_db).get_task(task_id) is None
    executor.invoke.assert_not_called()
    original = graph.invoke(Command(resume="确认"), config)
    assert original["evaluation_revision"] == 1
    assert original["evaluation_status"] == "completed"
    assert original["report_id"]
    graph = reopen_graph()

    question = graph.invoke({"user_input": "巡检是什么意思？"}, config)
    assert question["route"] == "react_agent"
    assert question["task_id"] == task_id
    unchanged = graph.invoke({"user_input": "将当前电量改成85%"}, config)
    assert unchanged["task_revision"] == 1
    assert unchanged["report_id"] == original["report_id"]
    assert not graph.get_state(config).next

    graph.invoke({"user_input": "将当前电量改成60%"}, config)
    cancelled = graph.invoke(Command(resume="取消"), config)
    assert cancelled["flight_draft"]["battery_percent"] == 85
    assert cancelled["task_revision"] == 1
    assert cancelled["report_id"] == original["report_id"]
    history = TaskHistory(history_db).get_task(task_id)
    assert len(history["revisions"]) == len(history["evaluations"]) == 1

    proposed = graph.invoke({"user_input": "将当前电量改成65%"}, config)
    assert proposed["task_revision"] == 1
    assert proposed["confirmed_draft"]["battery_percent"] == 85
    assert proposed["flight_draft"]["battery_percent"] == 65
    assert executor.invoke.call_count == 1

    latest = graph.invoke(Command(resume="确认"), config)
    assert latest["task_id"] == task_id
    assert latest["task_revision"] == latest["evaluation_revision"] == 2
    assert latest["changed_fields"] == ["battery_percent"]
    assert latest["task_status"] == "needs_reassessment"
    assert latest["evaluation_status"] == "incomplete"
    assert latest["report_id"] is None
    assert "旧报告" not in str(latest["flight_result"])
    assert "整体评估未完成" in latest["assistant_response"]
    assert executor.invoke.call_args.args[0]["uav_status"]["battery_percent"] == 65

    history = TaskHistory(history_db).get_task(task_id)
    assert history["thread_id"] == "versioned-task"
    assert history["task_no"] == 1
    assert history["current_revision"] == 2
    assert history["task_status"] == "needs_reassessment"
    assert [row["revision"] for row in history["revisions"]] == [1, 2]
    assert [row["snapshot"]["battery_percent"] for row in history["revisions"]] == [85, 65]
    assert history["revisions"][1]["changed_fields"] == ["battery_percent"]
    first, second = history["evaluations"]
    assert first["report_id"] == original["report_id"]
    assert first["result_snapshot"]["final_report"]["summary"] == "旧报告"
    assert second["evaluation_status"] == "incomplete"
    assert second["input_snapshot"]["uav_status"]["battery_percent"] == 65
    assert second["weather_snapshot"] == {"source": "测试气象快照"}
    assert second["sensor_snapshot"] == {"source": "测试传感器快照"}
    assert second["result_snapshot"]["final_report"]["pending_assessments"] == ["weather_risk"]


def test_missing_fields_resume_and_confirm_on_same_thread():
    graph = _resumable_flight_graph(
        [
            FlightTaskExtraction(
                execution_time="2026-12-15T09:00:00+08:00",
                uav_model="DJI M350 RTK",
                mission_type="巡检",
            ),
            FlightTaskExtraction(battery_percent=85),
        ]
    )
    config = _task_config()
    first = graph.invoke(
        {"user_input": "2026-12-15 9点用 DJI M350 RTK 执行巡检"}, config=config
    )
    assert first["missing_fields"] == ["battery_percent"]
    assert "当前电量" in first["assistant_response"]
    assert graph.get_state(config).next

    second = graph.invoke(Command(resume="目前电量85%"), config=config)
    assert second["flight_draft"]["execution_time"] == "2026-12-15T09:00:00+08:00"
    assert second["flight_draft"]["uav_model"] == "DJI M350 RTK"
    assert second["flight_draft"]["mission_type"] == "巡检"
    assert second["flight_draft"]["application_scenario"] == "光伏组件与阵列运行巡检"
    assert second["flight_draft"]["battery_percent"] == 85
    assert "请确认以上信息" in second["assistant_response"]
    assert graph.get_state(config).next

    final = graph.invoke(Command(resume="确认"), config=config)
    assert final["confirmed"] is True
    assert final["pending_stage"] == "confirmed"
    assert "没有启动风险评估" in final["assistant_response"]
    assert graph.get_state(config).next == ()


def test_user_correction_revalidates_and_requests_confirmation_again():
    graph = _resumable_flight_graph(
        [
            FlightTaskExtraction(
                execution_time="2026-12-15T09:00:00+08:00",
                uav_model="DJI M400",
                mission_type="测绘",
                battery_percent=90,
            ),
            FlightTaskExtraction(execution_time="2026-12-15T10:00:00+08:00"),
        ]
    )
    config = _task_config("correction-test")
    first = graph.invoke({"user_input": "一项完整的测绘任务"}, config=config)
    assert first["flight_draft"]["application_scenario"] == "场区测绘"

    revised = graph.invoke(
        Command(resume="执行时间改为2026-12-15T10:00:00+08:00"), config=config
    )
    assert revised["flight_draft"]["execution_time"] == "2026-12-15T10:00:00+08:00"
    assert revised["flight_draft"]["uav_model"] == "DJI M400"
    assert revised["flight_draft"]["battery_percent"] == 90
    assert "请确认以上信息" in revised["assistant_response"]

    cancelled = graph.invoke(Command(resume="取消"), config=config)
    assert cancelled["cancelled"] is True
    assert cancelled["confirmed"] is False
    assert "未启动风险评估" in cancelled["assistant_response"]


def test_async_and_streaming_calls_resume_the_same_task_thread():
    assistant = _assistant()
    assistant.intent_classifier.invoke.return_value = IntentClassification(
        intent="flight_task", reason="test"
    )
    assistant.flight_extractor.invoke.side_effect = [
        FlightTaskExtraction(
            execution_time="2026-12-15T09:00:00+08:00",
            uav_model="DJI M350 RTK",
            mission_type="植保",
        ),
        FlightTaskExtraction(battery_percent=75),
    ]
    assistant.intent_graph = build_main_graph(
        assistant.intent_classifier,
        assistant.flight_extractor,
        checkpointer=MemorySaver(),
    )

    first = asyncio.run(
        assistant.achat("一项植保飞行任务", session_id="shared-task")
    )
    assert "当前电量" in first

    async def collect_supplement():
        return [
            event
            async for event in assistant.astream_chat("目前电量75%", session_id="shared-task")
        ]

    second_events = asyncio.run(collect_supplement())
    second = second_events[-1]["content"]
    assert second_events[-1]["type"] == "final"
    assert "75%" in second
    assert "农业植保" in second
    assert "请确认以上信息" in second

    final = assistant.chat("确认", session_id="shared-task")
    assert "任务参数已确认" in final
    assert "没有启动风险评估" in final


def test_rejection_prompts_for_edits_and_sessions_keep_separate_drafts():
    graph = _resumable_flight_graph(
        [
            FlightTaskExtraction(
                execution_time="2026-12-15T09:00:00+08:00",
                uav_model="DJI M4T",
                mission_type="测绘",
            ),
            FlightTaskExtraction(
                execution_time="2026-12-15T10:00:00+08:00",
                uav_model="DJI M400",
                mission_type="植保",
            ),
            FlightTaskExtraction(battery_percent=80),
            FlightTaskExtraction(battery_percent=65),
        ]
    )
    first_config = _task_config("session-one")
    second_config = _task_config("session-two")
    first = graph.invoke({"user_input": "任务一"}, config=first_config)
    second = graph.invoke({"user_input": "任务二"}, config=second_config)
    assert first["flight_draft"]["uav_model"] == "DJI M4T"
    assert second["flight_draft"]["uav_model"] == "DJI M400"

    first_complete = graph.invoke(
        Command(resume="目前电量80%"), config=first_config
    )
    assert first_complete["flight_draft"]["battery_percent"] == 80
    rejected = graph.invoke(Command(resume="不对"), config=first_config)
    assert "请说明需要修改的项目" in rejected["assistant_response"]
    cancelled = graph.invoke(Command(resume="取消"), config=first_config)
    assert cancelled["cancelled"] is True

    second_complete = graph.invoke(
        Command(resume="目前电量65%"), config=second_config
    )
    assert second_complete["flight_draft"]["uav_model"] == "DJI M400"
    assert second_complete["flight_draft"]["battery_percent"] == 65


def test_flight_graph_runs_only_after_confirmation_with_mapped_inputs():
    classifier = MagicMock()
    classifier.invoke.return_value = IntentClassification(
        intent="flight_task", reason="test"
    )
    extractor = MagicMock()
    extractor.invoke.return_value = FlightTaskExtraction(
        execution_time="2026-12-15T09:00:00+08:00",
        uav_model="DJI M350 RTK",
        mission_type="巡检",
        battery_percent=85,
    )
    flight_graph = MagicMock()
    flight_graph.invoke.return_value = {
        "status": "incomplete",
        "task_risk": {
            "status": "success",
            "suitability": 93,
            "suitability_level": "高适配",
            "scenario": "光伏组件与阵列运行巡检",
        },
        "final_report": {"pending_assessments": ["weather_risk"]},
        "input_gaps": ["缺少城市天气数据"],
    }
    graph = build_main_graph(
        classifier,
        extractor,
        checkpointer=MemorySaver(),
        flight_executor=flight_graph,
    )
    config = _task_config("confirmed-flight-graph")

    graph.invoke({"user_input": "计划执行巡检"}, config=config)
    assert graph.get_state(config).next
    flight_graph.invoke.assert_not_called()

    result = graph.invoke(Command(resume="确认"), config=config)
    assert flight_graph.invoke.call_count == 1
    flight_input = flight_graph.invoke.call_args.args[0]
    assert flight_input["task_params"] == {
        "execution_time": "2026-12-15T09:00:00+08:00",
        "mission_type": "巡检",
        "scenario": "光伏组件与阵列运行巡检",
        "drone_model": "DJI M350 RTK",
    }
    assert flight_input["uav_params"] == {"model": "DJI M350 RTK"}
    assert flight_input["uav_status"] == {"battery_percent": 85}
    assert flight_input["user_input"] == "计划执行巡检"
    assert result["flight_result"]["status"] == "incomplete"
    assert "93%（高适配）" in result["assistant_response"]
    assert "不能据此判断可以起飞" in result["assistant_response"]
    assert "缺少城市天气数据" in result["assistant_response"]


def test_confirmed_task_runs_real_graph_and_returns_incomplete_without_weather():
    classifier = MagicMock()
    classifier.invoke.return_value = IntentClassification(
        intent="flight_task", reason="test"
    )
    extractor = MagicMock()
    extractor.invoke.return_value = FlightTaskExtraction(
        execution_time="2026-12-15T09:00:00+08:00",
        uav_model="DJI M350 RTK",
        mission_type="巡检",
        battery_percent=85,
    )
    graph = build_main_graph(
        classifier,
        extractor,
        checkpointer=MemorySaver(),
        flight_executor=build_flight_graph(),
    )
    config = _task_config("real-graph-confirmed")

    graph.invoke({"user_input": "准备巡检任务"}, config=config)
    assert graph.get_state(config).next
    result = graph.invoke(Command(resume="确认"), config=config)

    assert result["flight_result"]["status"] == "incomplete"
    assert result["flight_result"]["task_risk"]["status"] == "success"
    assert result["flight_result"]["task_risk"]["suitability"] == 93
    assert result["flight_result"]["weather_risk"]["status"] == "error"
    assert "不能据此判断可以起飞" in result["assistant_response"]
    assert "未提供作业地点或城市" in result["assistant_response"]


def test_new_task_after_terminal_turn_does_not_reuse_old_draft():
    classifier = MagicMock()
    classifier.invoke.return_value = IntentClassification(
        intent="flight_task", reason="test"
    )
    extractor = MagicMock()
    extractor.invoke.side_effect = [
        FlightTaskExtraction(
            execution_time="2026-12-15T09:00:00+08:00",
            uav_model="DJI M350 RTK",
            mission_type="巡检",
            battery_percent=85,
        ),
        FlightTaskExtraction(
            execution_time="2026-12-16T10:00:00+08:00",
            uav_model="DJI M400",
            mission_type="测绘",
        ),
    ]
    executor = MagicMock()
    executor.invoke.return_value = {
        "status": "incomplete",
        "task_risk": {},
        "final_report": {"pending_assessments": []},
        "input_gaps": [],
    }
    graph = build_main_graph(
        classifier, extractor, MemorySaver(), flight_executor=executor
    )
    config = _task_config("successive-task-test")
    graph.invoke({"user_input": "第一项巡检任务"}, config=config)
    graph.invoke(Command(resume="确认"), config=config)

    second = graph.invoke({"user_input": "第二项测绘任务"}, config=config)
    assert second["flight_draft"]["uav_model"] == "DJI M400"
    assert second["flight_draft"]["mission_type"] == "测绘"
    assert "battery_percent" not in second["flight_draft"]
    assert second["flight_request"] == "第二项测绘任务"
    executor.invoke.assert_called_once()
