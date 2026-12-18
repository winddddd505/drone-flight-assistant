"""在终端演示意图分流、工具调用、任务归档和评估工作流。"""
from __future__ import annotations

import asyncio
import re
from pathlib import Path
from tempfile import gettempdir
from uuid import uuid4

from langgraph.graph import END, START

from src.agents.travel_assistant import TravelAssistant
from src.memory.file_memory import FileMemory
from src.workflows.checkpointer import SQLiteCheckpointer
from src.workflows.flight_intake import FIELD_LABELS
from src.workflows.main_graph import _evaluation_status, _flight_input, build_main_graph
from src.workflows.task_history import TaskHistory

MEMORY_COMMAND = "查看短期和任务记忆"
HISTORY_COMMAND = "回查历史版本"
ASSESSMENT_COMMAND = "展示评估工作流"
INTENTS = {
    "open_question": "开放性问题",
    "flight_task": "飞行任务",
    "task_update": "修改飞行任务",
    "ambiguous": "需要澄清",
}
ROUTING_RULES = {
    "open_question": "查询信息或咨询知识，由 ReAct 根据问题选择工具。",
    "flight_task": "明确要求评估具体作业，由 StateGraph 提取并校验任务参数。",
    "task_update": "修改已有任务，由 StateGraph 保留其他参数并重新校验。",
    "ambiguous": "意图暂不明确，先请求澄清。",
}
TOOL_FILES = {
    "查询实时天气": "src/tools/amap/weather.py",
    "查询天气预报": "src/tools/amap/weather.py",
    "检查气象阈值": "src/tools/amap/flight_weather_threshold.py",
}
ASSESSMENT_NODES = {
    "initialize": "初始化",
    "weather": "气象评估",
    "micro_weather": "微气象评估",
    "payload": "载荷评估",
    "energy": "能耗评估",
    "task": "任务适配度",
    "route": "航线选择",
    "comprehensive": "综合评估",
    "report": "汇总报告",
}


def short_text(text: str, limit: int = 160) -> str:
    compact = " ".join(text.split())
    return compact if len(compact) <= limit else compact[:limit] + "…"


def summarize_tool(name: str, content: str) -> str:
    if name == "查询实时天气":
        fields = re.findall(r"(?:天气|温度|湿度|风速|能见度|观测时间)：[^\r\n]+", content)
        if fields:
            return " · ".join(fields)
    if name == "查询天气预报":
        days = re.findall(r"^\d{4}-\d{2}-\d{2}[^\r\n]*白天：[^\r\n]*", content, flags=re.MULTILINE)
        if days:
            return "\n           ".join(days[:3])
    return short_text(content.partition("【气象阈值检查开始】")[0].strip() or content)


class TracedAgent:
    """在转发现有事件前展示工具调用参数和实际返回。"""

    def __init__(self, agent):
        self.agent = agent
        self.showed_result = False

    async def astream_events(self, *args, **kwargs):
        print("[双路分流] main_graph.py → ReAct")
        print("[ReAct] travel_assistant.py 根据问题决定是否调用工具。")
        async for event in self.agent.astream_events(*args, **kwargs):
            kind = event.get("event")
            name = event.get("name", "")
            data = event.get("data") or {}
            if kind == "on_tool_start":
                arguments = data.get("input")
                city = arguments.get("city") if isinstance(arguments, dict) else None
                target = f"（{city}）" if city else ""
                print(f"[ReAct 调用] {name}{target} · tools/__init__.py")
            elif kind == "on_tool_end":
                output = data.get("output")
                content = TravelAssistant._content_to_text(getattr(output, "content", output))
                if content:
                    self.showed_result = True
                    source = Path(TOOL_FILES.get(name, name)).name
                    print(f"[ReAct 观察] {source} → {summarize_tool(name, content)}")
            yield event


def show_parameters(draft: dict) -> None:
    fields = (
        ("mission_type", "任务类型", ""), ("execution_time", "开始时间", ""),
        ("work_end", "结束时间", ""), ("uav_model", "无人机型号", ""),
        ("battery_percent", "电量", "%"), ("payload_weight_g", "载荷", " 克"),
    )
    values = [f"{label} {draft[field]}{unit}" for field, label, unit in fields
              if draft.get(field) is not None]
    if values:
        print("           " + " · ".join(values))


class DemoAssistant(TravelAssistant):
    """使用独立存储，在任务参数归档处结束飞行任务演示。"""

    def __init__(self, directory: Path):
        memory = FileMemory(str(directory / "memory"))
        checkpointer = SQLiteCheckpointer(directory / "data" / "agent_memory.db")
        super().__init__(memory=memory, checkpointer=checkpointer)
        self.history = TaskHistory(checkpointer.db_path)
        self.intent_graph = build_main_graph(
            self.intent_classifier, self.flight_extractor, checkpointer=checkpointer,
        )
        self.agent = TracedAgent(self.agent)
        self.showed_task = False

    async def _arun_intent_graph(self, user_input: str, session_id: str) -> dict:
        config = self._intent_config(session_id)
        before = await self.intent_graph.aget_state(config)
        state = await super()._arun_intent_graph(user_input, session_id)
        after = await self.intent_graph.aget_state(config)
        if before.next:
            print(f"[StateGraph 恢复] 从 {before.next[0]} 节点继续，沿用上一轮状态。")
        else:
            intent = state.get("intent", "")
            print(f"[意图识别] intent_nodes.py → {INTENTS.get(intent, intent)}（{intent}）")
            if rule := ROUTING_RULES.get(intent):
                print(f"[分流规则] {rule}")
        if state.get("route") == "flight_task":
            if not before.next:
                print("[双路分流] main_graph.py → StateGraph")
            self.showed_task = self._show_task(state)
        if after.config != before.config and after.config.get("configurable", {}).get("checkpoint_id"):
            print("[状态保存] checkpointer.py → data/agent_memory.db / checkpoints")
        return state

    def _show_task(self, state: dict) -> bool:
        draft = state.get("flight_draft") or {}
        stage = state.get("pending_stage")
        if stage in ("collecting", "awaiting_confirmation"):
            print("[StateGraph 提取] flight_intake.py 已收集的参数")
            show_parameters(draft)
        missing = state.get("missing_fields") or []
        errors = state.get("validation_errors") or []
        for error in errors:
            print(f"[StateGraph 校验] {error}")
        if missing:
            labels = "、".join(FIELD_LABELS.get(field, field).split("（", 1)[0] for field in missing)
            print(f"[StateGraph 暂停] 请补充{labels}。")
        if stage == "awaiting_confirmation":
            print("[StateGraph 校验] 必填参数齐全，回复「确认」或说明要修改的参数。")
            return True
        if stage != "confirmed":
            return bool(missing or errors) and stage == "collecting"
        record = self.history.get_task(state["task_id"])
        if record is None:
            return False
        for version in record["revisions"]:
            if version["revision"] == state["task_revision"]:
                print(f"[任务归档] task_history.py → data/agent_memory.db / task_revisions · 版本 {version['revision']}")
                print("[StateGraph 交接] 演示接收器读回已确认的任务参数。")
                show_parameters(version["snapshot"])
                return True
        return False

    def _persist_turn(self, session_id: str, user_input: str, response: str) -> None:
        super()._persist_turn(session_id, user_input, response)
        filename = self.memory._get_file_path(session_id).name
        print(f"[会话保存] file_memory.py → memory/{filename}")

    async def show_memory(self, session_id: str, *, history_only: bool) -> None:
        config = self._intent_config(session_id)
        snapshot = await self.intent_graph.aget_state(config)
        task_id = snapshot.values.get("task_id")
        record = self.history.get_task(task_id) if task_id else None
        if not record or not record["revisions"]:
            print("请先完成光伏巡检任务的首次确认。")
            return

        if history_only:
            print("[历史记忆] 从 data/agent_memory.db 的 task_revisions 回读")
            print(f"任务 ID（task_id） {task_id}")
            previous = None
            for version in record["revisions"]:
                draft = version["snapshot"]
                print(f"版本 {version['revision']}")
                show_parameters(draft)
                if previous is not None and previous.get("battery_percent") != draft.get("battery_percent"):
                    print(f"           电量 {previous['battery_percent']}% → {draft['battery_percent']}%")
                previous = draft
            return

        print("[短期记忆] 找到本次对话和之前暂停的工作流")
        messages = self.memory.get_messages(session_id, limit=0)
        filename = self.memory._get_file_path(session_id).name
        print(f"会话 ID（session_id） {session_id} → memory/{filename}，已读回 {len(messages)} 条消息")
        thread_id = config["configurable"]["thread_id"]
        print(f"线程 ID（thread_id） {thread_id} → data/agent_memory.db / checkpoints")
        async for checkpoint in self.intent_graph.aget_state_history(config):
            if checkpoint.values.get("task_id") == task_id and "ask_missing" in checkpoint.next:
                draft = checkpoint.values.get("flight_draft") or {}
                print("[检查点回读] 当时停在等待补充参数")
                show_parameters(draft)
                break
        else:
            print("[检查点回读] 当前任务没有等待补充参数的记录。")

        latest = record["revisions"][-1]
        print("[任务记忆] 已确认的当前任务")
        print(f"任务 ID（task_id） {task_id} · 版本 {latest['revision']}")
        show_parameters(latest["snapshot"])
        print(f"可输入「把刚才任务的电量改成 22%」，核对后回复「确认」，再输入「{HISTORY_COMMAND}」。")

    async def show_assessment(self, session_id: str) -> None:
        snapshot = await self.intent_graph.aget_state(self._intent_config(session_id))
        task_id = snapshot.values.get("task_id")
        record = self.history.get_task(task_id) if task_id else None
        if not record or not record["revisions"]:
            print("请先完成光伏巡检任务的首次确认。")
            return

        latest = record["revisions"][-1]
        draft = latest["snapshot"]
        print(f"[评估交接] 从 task_revisions 读取已确认的版本 {latest['revision']}")
        show_parameters(draft)
        # 根据实际图的边回读执行顺序，与节点的注册顺序无关。
        next_node = {edge.source: edge.target for edge in self.flight_graph.get_graph().edges}
        order = []
        node = next_node[START]
        while node != END:
            order.append(node)
            node = next_node[node]
        print("[节点与连线] flight_graph.py · add_node() / add_edge()")
        print("           " + " → ".join(ASSESSMENT_NODES.get(node, node) for node in order))
        try:
            if input("按回车运行评估图，或输入任意文字返回聊天 > ").strip():
                return
        except EOFError:
            return

        try:
            state = _flight_input({"flight_draft": draft})
            async for updates in self.flight_graph.astream(state, stream_mode="updates"):
                for node, update in updates.items():
                    state.update(update)
                    label = ASSESSMENT_NODES.get(node, node)
                    fields = "、".join(update)
                    print(f"[节点] {label}（{node}） · 写入 {fields}", flush=True)
                    if node == "route" and "energy_result" in state:
                        print("       从 FlightState 读取能耗节点写入的 energy_result")
                    if node == "comprehensive" and "route_selection" in state:
                        print("       从 FlightState 读取航线节点写入的 route_selection")
        except Exception as exc:
            print(f"[评估中断] 无法生成评估结论（{type(exc).__name__}）。")
            return

        if _evaluation_status(state) == "completed":
            print("[报告摘要] 工作流完成，已生成评估结果。")
        else:
            print("[报告摘要] 评估不完整，无法确认综合结论。")
            pending = state.get("final_report", {}).get("pending_assessments", [])
            if pending:
                print("           待完成字段 " + "、".join(pending))


async def main() -> None:
    print("农光智航 · 智能体流程演示")
    print("直接输入一句话，例如「帮我查一下广州市现在的天气」或「请评估一项光伏巡检任务」。")
    print(f"演示指令：{MEMORY_COMMAND}、{HISTORY_COMMAND}、{ASSESSMENT_COMMAND}、退出")
    print("所有操作使用同一个会话。")
    assistant = None
    session_id = f"intent-demo-{uuid4().hex[:8]}"
    while True:
        try:
            message = input("\n你 > ").strip()
        except EOFError:
            return
        command = message.rstrip("。！!？?").rstrip()
        if command == "退出":
            return
        if not message:
            continue
        if command in (MEMORY_COMMAND, HISTORY_COMMAND, ASSESSMENT_COMMAND):
            if assistant is None:
                print("请先完成光伏巡检任务的首次确认。")
            elif command == ASSESSMENT_COMMAND:
                await assistant.show_assessment(session_id)
            else:
                await assistant.show_memory(session_id, history_only=command == HISTORY_COMMAND)
            continue
        if assistant is None:
            try:
                directory = Path(gettempdir()) / f"nongguang-intent-demo-{uuid4().hex}"
                assistant = DemoAssistant(directory)
                print(f"[演示存储目录] {directory}")
            except OSError as exc:
                print(f"[启动失败] 无法创建演示存储目录。{exc}")
                return
            except (RuntimeError, ValueError) as exc:
                print(f"[启动失败] 请检查项目的模型配置。{exc}")
                return
        assistant.showed_task = False
        assistant.agent.showed_result = False
        async for event in assistant.astream_chat(message, session_id=session_id):
            if event["type"] == "final":
                if assistant.agent.showed_result:
                    print("[ReAct 完成] 根据工具返回组织回复。")
                elif not assistant.showed_task:
                    print(f"[助手回复] {short_text(event['content'])}")
            elif event["type"] == "error":
                print(f"[错误] {event['message']}")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
