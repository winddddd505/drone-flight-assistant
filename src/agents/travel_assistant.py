"""无人机飞行条件助手原型（ReAct + 持久化记忆 + 流式事件）。

在 LangGraph ``create_react_agent`` 之上提供：

- **会话记忆**：使用本地文件；未显式传
  ``chat_history`` 时按 ``session_id`` 自动加载历史并在每轮后落盘；
- **历史窗口**：向模型传入最近 ``AGENT_HISTORY_LIMIT`` 条消息；
- **可观测性**：每轮记录耗时与 token 用量（:class:`TokenUsageHandler`）；
- **流式事件**：``astream_chat`` 按 token / 工具事件逐步产出，
  供 SSE 端点与 Web UI 做进度展示；
- **安全边界**：当前没有空域规则数据源或无人机判定引擎，不会给出可飞许可。
"""
import re
import time
from collections.abc import AsyncGenerator
from datetime import datetime, timedelta, timezone
from typing import Optional

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.prebuilt import create_react_agent
from langgraph.types import Command

from src.config.llm import build_chat_model
from src.config.settings import get_settings, require_api_keys
from src.memory.base import BaseMemory
from src.memory.file_memory import FileMemory
from src.tools import get_assistant_tools
from src.utils.logger import logger
from src.utils.telemetry import TokenUsageHandler
from src.workflows.checkpointer import SQLiteCheckpointer
from src.workflows.flight_graph import build_flight_graph
from src.workflows.flight_intake import FlightTaskExtraction
from src.workflows.intent_nodes import IntentClassification
from src.workflows.main_graph import build_main_graph

SYSTEM_PROMPT = """你是无人机飞行条件助手的原型。

你可以帮助用户整理飞行前需要核对的信息，也可以查询天气和天气预报。当前系统
尚未接入权威空域/禁限飞数据，也没有经过验证的机型、法规和气象判定规则，因此：
- 绝不能仅凭天气、地图、常识或用户描述判断“可以飞”“允许起飞”或给出飞行许可；
- 信息不足、数据源不可用或空域状态未知时，明确回答“无法确认”，并说明需核对官方渠道；
- 对可飞性问题，只能给出核验清单及已查询到的数据，注明其局限和时效性；
- 用户直接提供气象数值时，必须调用“检查气象阈值”；未提供或无效字段不得猜测，按工具结果显示“无法查询”；
- 查询某时段天气时，调用“查询天气预报”并传递用户提供的作业起止时间；
- 天气查询优先使用用户提供的省市区或镇街名称。需要消歧时请用户选择具体地名；不要要求普通用户填写坐标或自行猜测坐标；
- 处理“明天”等相对日期时以本轮北京时间为准。按工具返回的预报日期回答；如果请求日期不在覆盖范围内，如实说明。不要猜测接口、缓存或站点故障；
- 必须保留阈值工具返回的结论、触发项和无法查询项，不得把未触发阈值表述为获准起飞；
- 不得编造空域状态、法规结论、气象阈值或官方许可。

用简洁、清楚的中文回答，并区分已核验事实、用户提供的信息和待核验事项。"""

CHAT_ERROR_FALLBACK = "抱歉，处理您的请求时出错，请稍后重试。"
EMPTY_RESPONSE_FALLBACK = "抱歉，未能生成响应，请换个说法再试。"

def _default_memory() -> BaseMemory:
    """构建默认文件会话记忆。"""
    return FileMemory()


class TravelAssistant:
    """无人机飞行条件助手原型。"""

    def __init__(
        self,
        memory: Optional[BaseMemory] = None,
        history_summarizer=None,
        *,
        checkpointer: Optional[BaseCheckpointSaver] = None,
    ):
        # 显式校验 API Key，给出清晰错误而非晦涩的下游异常
        require_api_keys()

        self.tools = get_assistant_tools()
        self.llm = self._init_llm()
        self.agent = self._create_agent()
        self.intent_classifier = self.llm.with_structured_output(
            IntentClassification, method="function_calling"
        )
        self.flight_extractor = self.llm.with_structured_output(
            FlightTaskExtraction, method="function_calling"
        )
        # 使用本地 SQLite 保存可暂停的意图识别与任务收集状态，重启后可恢复。
        self.intent_checkpointer = (
            checkpointer if checkpointer is not None else SQLiteCheckpointer()
        )
        self.flight_graph = build_flight_graph()
        self.intent_graph = build_main_graph(
            self.intent_classifier,
            self.flight_extractor,
            checkpointer=self.intent_checkpointer,
            flight_executor=self.flight_graph,
        )
        # 会话记忆：本地文件持久化。
        self.memory: BaseMemory = memory or _default_memory()

    def _init_llm(self):
        return build_chat_model()

    def _create_agent(self):
        return create_react_agent(
            model=self.llm,
            tools=self.tools,
            prompt=self._agent_prompt,
        )

    @staticmethod
    def _agent_prompt(state: dict) -> list:
        beijing_now = datetime.now(timezone(timedelta(hours=8)))
        prompt = SystemMessage(
            content=f"{SYSTEM_PROMPT}\n本轮北京时间：{beijing_now:%Y-%m-%d %H:%M}（UTC+08:00）。"
        )
        return [prompt, *state["messages"]]

    # ------------------------------------------------------------------
    # 消息构建（chat 与 astream_chat 共用）
    # ------------------------------------------------------------------
    def _build_messages(
        self,
        history_dicts: list,
        user_input: str,
        session_id: str,
        maintain_profile: bool,
    ) -> list:
        """构建本轮发送给 agent 的消息序列。

        顺序：[最近的对话历史] + [当前输入]。
        """
        limit = get_settings().AGENT_HISTORY_LIMIT
        history = history_dicts[-limit:] if limit > 0 else history_dicts
        messages = []
        for item in history:
            if item.get("role") == "user":
                messages.append(HumanMessage(content=item.get("content", "")))
            elif item.get("role") == "assistant":
                messages.append(AIMessage(content=item.get("content", "")))
        messages.append(HumanMessage(content=user_input))
        return messages

    def _load_history(self, chat_history: Optional[list], session_id: str) -> list:
        """显式传入优先，否则回退到持久化记忆。"""
        if chat_history is not None:
            return chat_history
        return self.memory.get_messages(session_id, limit=0)

    @staticmethod
    def _is_weather_followup(user_input: str, history: list) -> bool:
        """只承接紧邻上一轮的天气地点追问。"""
        if len(history) < 2:
            return False
        question, answer = history[-2:]
        if question.get("role") != "user" or answer.get("role") != "assistant":
            return False
        if not re.search(r"天气|预报|气象", question.get("content", "")):
            return False
        if not re.search(
            r"请.{0,16}(?:提供|补充|选择|确认).{0,36}(?:地名|地点|经纬度|坐标|省市区|镇街|查询点)"
            r"|是否使用.{0,45}(?:查询点|代表点)",
            answer.get("content", ""),
        ):
            return False
        reply = user_input.strip().rstrip("。！!，,")
        return bool(re.fullmatch(
            r"确认|是的?|好的?|可以|同意|[\u4e00-\u9fff]{1,24}(?:省|市|区|县|镇|街道)",
            reply,
        ))

    @staticmethod
    def _intent_config(session_id: str) -> dict:
        return {"configurable": {"thread_id": session_id}}

    def _run_intent_graph(self, user_input: str, session_id: str) -> dict:
        config = self._intent_config(session_id)
        snapshot = self.intent_graph.get_state(config)
        graph_input = (
            Command(resume=user_input)
            if snapshot.next
            else {"user_input": user_input}
        )
        return self.intent_graph.invoke(graph_input, config=config)

    async def _arun_intent_graph(self, user_input: str, session_id: str) -> dict:
        config = self._intent_config(session_id)
        snapshot = await self.intent_graph.aget_state(config)
        graph_input = (
            Command(resume=user_input)
            if snapshot.next
            else {"user_input": user_input}
        )
        return await self.intent_graph.ainvoke(graph_input, config=config)

    @staticmethod
    def _task_metadata(values: dict) -> dict:
        """只暴露前端展示所需的任务状态，不泄露 LangGraph 内部字段。"""
        task_id = values.get("task_id")
        if not task_id:
            return {}
        return {
            "task_id": task_id,
            "task_revision": values.get("task_revision"),
            "task_status": values.get("task_status"),
            "evaluation_status": values.get("evaluation_status"),
        }

    async def aget_task_metadata(self, session_id: str) -> dict:
        """读取普通聊天和 SSE 共用的结构化任务状态。"""
        snapshot = await self.intent_graph.aget_state(self._intent_config(session_id))
        return self._task_metadata(snapshot.values)

    def _persist_turn(self, session_id: str, user_input: str, response: str) -> None:
        self.memory.add_messages(
            session_id,
            [
                {"role": "user", "content": user_input},
                {"role": "assistant", "content": response},
            ],
        )

    # ------------------------------------------------------------------
    # 同步对话
    # ------------------------------------------------------------------
    def chat(
        self,
        user_input: str,
        chat_history: Optional[list] = None,
        session_id: str = "default",
    ) -> str:
        """与无人机飞行条件助手原型对话（阻塞式）。

        Args:
            user_input: 用户输入。
            chat_history: 对话历史（优先级高于 session_id 持久化记忆），
                格式 ``[{"role": "user"|"assistant", "content": "..."}]``。
                传入 None 时自动从持久化记忆按 session_id 加载。
            session_id: 会话标识，用于持久化记忆读写。

        Returns:
            助手回复文本。
        """
        intent_result = self._run_intent_graph(user_input, session_id)
        history_dicts = self._load_history(chat_history, session_id)
        if intent_result.get("route") != "react_agent" and not (
            intent_result.get("route") == "clarify"
            and self._is_weather_followup(user_input, history_dicts)
        ):
            response = intent_result["assistant_response"]
            if chat_history is None:
                self._persist_turn(session_id, user_input, response)
            return response

        messages = self._build_messages(
            history_dicts, user_input, session_id, maintain_profile=chat_history is None
        )

        usage = TokenUsageHandler(session_id=session_id)
        try:
            started = time.monotonic()
            result = self.agent.invoke(
                {"messages": messages},
                config={
                    "recursion_limit": get_settings().AGENT_RECURSION_LIMIT,
                    "callbacks": [usage],
                },
            )
            response = self._extract_response(result)
            response = self._include_forecast_confidence(
                response, self._forecast_tool_outputs(result)
            )
            response = self._include_threshold_reports(response, self._threshold_tool_outputs(result))
            usage.log()
            logger.info(
                "Agent 对话完成 session=%s 耗时=%.2fs 输入长度=%d 输出长度=%d",
                session_id,
                time.monotonic() - started,
                len(user_input),
                len(response or ""),
            )
        except Exception as e:
            logger.error("Agent 调用失败: %s", e, exc_info=True)
            return CHAT_ERROR_FALLBACK

        if not response:
            # 无有效 AI 回复：返回兜底文案但不落盘，避免把占位文案当真实回复持久化
            return self._include_threshold_reports(
                EMPTY_RESPONSE_FALLBACK, self._threshold_tool_outputs(result)
            )

        # 持久化本轮对话（仅当未显式传入 chat_history 时，避免与外部状态重复写入）
        if chat_history is None:
            self._persist_turn(session_id, user_input, response)

        return response

    # ------------------------------------------------------------------
    # 流式对话
    # ------------------------------------------------------------------
    async def astream_chat(
        self,
        user_input: str,
        chat_history: Optional[list] = None,
        session_id: str = "default",
    ) -> AsyncGenerator[dict, None]:
        """流式对话：逐步产出事件供 SSE / Web UI 消费。

        事件格式::

            {"type": "tool_start", "name": "查询实时天气"}
            {"type": "token",     "content": "北京"}
            {"type": "final",     "content": "完整回复文本"}   # 最后一个事件
            {"type": "error",     "message": "用户可读错误"}   # 异常时取代 final

        记忆语义与 :meth:`chat` 完全一致。
        """
        intent_result = await self._arun_intent_graph(user_input, session_id)
        history_dicts = self._load_history(chat_history, session_id)
        if intent_result.get("route") != "react_agent" and not (
            intent_result.get("route") == "clarify"
            and self._is_weather_followup(user_input, history_dicts)
        ):
            response = intent_result["assistant_response"]
            if chat_history is None:
                self._persist_turn(session_id, user_input, response)
            yield {"type": "final", "content": response}
            return

        messages = self._build_messages(
            history_dicts, user_input, session_id, maintain_profile=chat_history is None
        )

        final_text: Optional[str] = None
        forecast_tool_outputs = []
        try:
            async for event in self.agent.astream_events(
                {"messages": messages},
                version="v2",
                config={"recursion_limit": get_settings().AGENT_RECURSION_LIMIT},
            ):
                etype = event.get("event")
                if etype == "on_tool_start":
                    yield {"type": "tool_start", "name": event.get("name", "")}
                elif etype == "on_tool_end":
                    yield {"type": "tool_end", "name": event.get("name", "")}
                    if event.get("name") in {"查询实时天气", "查询天气预报", "检查气象阈值"}:
                        tool_output = (event.get("data") or {}).get("output", "")
                        forecast_tool_outputs.append(
                            self._content_to_text(getattr(tool_output, "content", tool_output))
                        )
                elif etype == "on_chat_model_stream":
                    chunk = (event.get("data") or {}).get("chunk")
                    content = getattr(chunk, "content", "")
                    if isinstance(content, str) and content:
                        yield {"type": "token", "content": content}
                elif etype == "on_chat_model_end":
                    output = (event.get("data") or {}).get("output")
                    if output is None or getattr(output, "tool_calls", None):
                        continue
                    text = self._content_to_text(getattr(output, "content", ""))
                    if text:
                        final_text = text
        except Exception as e:
            logger.error("Agent 流式调用失败: %s", e, exc_info=True)
            yield {"type": "error", "message": CHAT_ERROR_FALLBACK}
            return

        if not final_text:
            fallback = self._include_threshold_reports(EMPTY_RESPONSE_FALLBACK, forecast_tool_outputs)
            yield {"type": "final", "content": fallback}
            return

        final_text = self._include_forecast_confidence(final_text, forecast_tool_outputs)
        final_text = self._include_threshold_reports(final_text, forecast_tool_outputs)

        # 持久化语义与 chat() 一致：显式传 history 的调用方自管状态
        if chat_history is None:
            self._persist_turn(session_id, user_input, final_text)

        yield {"type": "final", "content": final_text}

    # ------------------------------------------------------------------
    # 结果提取
    # ------------------------------------------------------------------
    @staticmethod
    def _forecast_tool_outputs(result) -> list[str]:
        """提取本轮天气预报工具的原始结果，用于保留确定性字段。"""
        messages = result.get("messages", []) if isinstance(result, dict) else []
        return [
            TravelAssistant._content_to_text(getattr(message, "content", ""))
            for message in messages
            if getattr(message, "type", "") == "tool"
            and getattr(message, "name", "") == "查询天气预报"
        ]

    @staticmethod
    def _threshold_tool_outputs(result) -> list[str]:
        """提取天气预报及手动阈值工具中的确定性判断块。"""
        messages = result.get("messages", []) if isinstance(result, dict) else []
        outputs = []
        for message in messages:
            if getattr(message, "type", "") != "tool":
                continue
            if getattr(message, "name", "") not in {"查询实时天气", "查询天气预报", "检查气象阈值"}:
                continue
            content = TravelAssistant._content_to_text(getattr(message, "content", ""))
            start = content.find('【气象阈值检查开始】')
            end = content.find('【气象阈值检查结束】', start)
            if start >= 0 and end >= 0:
                outputs.append(content[start:end + len('【气象阈值检查结束】')])
        return outputs

    @staticmethod
    def _include_threshold_reports(response: Optional[str], reports: list[str]) -> Optional[str]:
        """Ensure deterministic threshold reports appear in the final answer."""
        if not response or not reports:
            return response
        missing = [
            report for report in reports
            if '【气象阈值检查开始】' in report
            and report not in response
        ]
        if not missing:
            return response
        return response.rstrip() + '\n\n' + '\n\n'.join(missing)

    @staticmethod
    def _include_forecast_confidence(response: Optional[str], tool_outputs: list[str]) -> Optional[str]:
        """模型未复述时，将预报工具中的日期和时效等级补入最终回复。"""
        if not response or not tool_outputs:
            return response
        confidence_by_date = {}
        for output in tool_outputs:
            for line in output.splitlines():
                match = re.search(r"(\d{4}-\d{2}-\d{2}).*?预报可信度[：:]\s*([高中低])", line)
                if match:
                    confidence_by_date[match.group(1)] = match.group(2)
        missing = []
        for forecast_date, level in confidence_by_date.items():
            already_shown = any(
                forecast_date in line and "可信度" in line and level in line
                for line in response.splitlines()
            )
            if not already_shown:
                missing.append(f"{forecast_date}：{level}")
        if not missing:
            return response
        return response.rstrip() + "\n\n预报可信度（按预报时效提示，不代表准确率）：" + "；".join(missing)

    @staticmethod
    def _extract_response(result) -> Optional[str]:
        """从 agent.invoke 结果中提取最后一条 AI 文本消息。

        兼容 ``AIMessage.content`` 为 ``str`` 或内容块 list 两种形态；
        无有效 AI 消息时返回 ``None``（由调用方决定兜底文案，且不落盘）。
        """
        output_messages = result.get("messages", []) if isinstance(result, dict) else []
        for msg in reversed(output_messages):
            if not isinstance(msg, AIMessage):
                continue
            content = TravelAssistant._content_to_text(msg.content)
            if content:
                return content
        return None

    @staticmethod
    def _content_to_text(content) -> str:
        """把 LangChain 消息 content 统一转为纯文本。

        content 可能是 ``str``，也可能是内容块 list（如 ``[{"type": "text",
        "text": "..."}, ...]``）。
        """
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts = []
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    parts.append(block.get("text", ""))
                elif isinstance(block, str):
                    parts.append(block)
            return "".join(parts)
        return ""

    # ------------------------------------------------------------------
    # 记忆管理辅助方法
    # ------------------------------------------------------------------
    def clear_memory(self, session_id: str = "default") -> None:
        """清空指定会话的会话记忆。"""
        self.memory.clear(session_id)
        self.intent_checkpointer.delete_thread(session_id)

    # ------------------------------------------------------------------
    # 异步对话
    # ------------------------------------------------------------------
    async def achat(
        self,
        user_input: str,
        chat_history: Optional[list] = None,
        session_id: str = "default",
    ) -> str:
        """``chat`` 的异步版本（LangGraph ``ainvoke``，工具在执行器中运行）。

        记忆和 token 观测语义与同步版一致。
        """
        intent_result = await self._arun_intent_graph(user_input, session_id)
        history_dicts = self._load_history(chat_history, session_id)
        if intent_result.get("route") != "react_agent" and not (
            intent_result.get("route") == "clarify"
            and self._is_weather_followup(user_input, history_dicts)
        ):
            response = intent_result["assistant_response"]
            if chat_history is None:
                self._persist_turn(session_id, user_input, response)
            return response

        messages = self._build_messages(
            history_dicts, user_input, session_id, maintain_profile=chat_history is None
        )

        usage = TokenUsageHandler(session_id=session_id)
        try:
            started = time.monotonic()
            result = await self.agent.ainvoke(
                {"messages": messages},
                config={
                    "recursion_limit": get_settings().AGENT_RECURSION_LIMIT,
                    "callbacks": [usage],
                },
            )
            response = self._extract_response(result)
            response = self._include_forecast_confidence(
                response, self._forecast_tool_outputs(result)
            )
            response = self._include_threshold_reports(response, self._threshold_tool_outputs(result))
            usage.log()
            logger.info(
                "Agent 异步对话完成 session=%s 耗时=%.2fs 输入长度=%d 输出长度=%d",
                session_id,
                time.monotonic() - started,
                len(user_input),
                len(response or ""),
            )
        except Exception as e:
            logger.error("Agent 异步调用失败: %s", e, exc_info=True)
            return CHAT_ERROR_FALLBACK

        if not response:
            return self._include_threshold_reports(
                EMPTY_RESPONSE_FALLBACK, self._threshold_tool_outputs(result)
            )

        if chat_history is None:
            self._persist_turn(session_id, user_input, response)
        return response
