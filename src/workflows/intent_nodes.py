"""Intent classification and routing nodes for the top-level chat workflow."""
from __future__ import annotations

from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, ConfigDict

from src.workflows.intent_state import Intent, IntentState


class IntentClassification(BaseModel):
    """Structured intent returned by the configured chat model."""

    model_config = ConfigDict(extra="forbid")

    intent: Intent
    reason: str


CLASSIFICATION_PROMPT = """你是无人机飞行助手的意图分类器。只能选择以下类别之一：

- task_update：明确要求修改当前或上一项飞行任务的参数，例如“把刚才的电量改成65%”。
- open_question：一般咨询、知识问答、项目开发或工具使用问题；没有要求分析某个具体飞行任务。
- flight_task：用户明确要求针对一项具体无人机作业进行飞前评估、可行性分析或航线选择。
- ambiguous：无法确定用户是在咨询，还是要求分析具体飞行任务。

根据用户的实际目的分类，不要仅凭“无人机”“天气”“风险”等关键词判断。
询问如何开发或解释飞行评估功能属于 open_question；提出对具体作业进行评估才属于 flight_task。
咨询如何修改、询问假设情形属于 open_question。明确提出一项新的作业评估属于 flight_task。
只根据本轮输入判断，不提取或补全任务参数。"""


def classify_intent_node(state: IntentState, classifier: Any) -> dict[str, Any]:
    """Classify one user turn; classification failure safely becomes ambiguous."""
    try:
        result = classifier.invoke(
            [
                SystemMessage(content=CLASSIFICATION_PROMPT),
                HumanMessage(content=state.get("user_input", "")),
            ]
        )
        parsed = (
            result
            if isinstance(result, IntentClassification)
            else IntentClassification.model_validate(result)
        )
        return {"intent": parsed.intent, "reason": parsed.reason}
    except Exception:
        return {"intent": "ambiguous", "reason": "classification_unavailable"}


def open_question_node(_: IntentState) -> dict[str, str]:
    return {"route": "react_agent"}


def flight_task_node(_: IntentState) -> dict[str, str]:
    return {
        "route": "flight_task",
        "assistant_response": (
            "已识别为具体飞行任务。目前系统正在分阶段建设任务信息收集功能，"
            "本阶段不会启动风险评估；请在后续阶段完成后再提交任务评估。"
        ),
    }


def clarify_intent_node(state: IntentState) -> dict[str, str]:
    if state.get("reason") == "classification_unavailable":
        response = "我暂时无法可靠判断您的意图。请说明您是在咨询问题，还是要评估一项具体飞行任务。"
    else:
        response = "我还不确定您的目的。您是在咨询问题，还是要评估一项具体飞行任务？"
    return {"route": "clarify", "assistant_response": response}
