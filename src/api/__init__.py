"""FastAPI 应用 — 使用 ``uvicorn src.api.main:app`` 启动。

约定：
- 成功响应：HTTP 200 + ``{"status": "ok", ...}``；
- 上游（和风天气 / LLM）失败：HTTP 502 + ``{"status": "error", "message": ...}``；
- 客户端参数错误（定位失败、校验失败）：HTTP 400 / 422；
- 可选鉴权：设置环境变量 ``API_AUTH_TOKEN`` 后，所有端点要求
  ``Authorization: Bearer <token>``（未设置时不启用，便于本地开发）；
- 流式对话：``POST /chat/stream`` 以 SSE（``text/event-stream``）逐步返回
  ``{"type": "tool_start"|"token"|"final"|"error", ...}`` 事件。
"""
import inspect
import json
import threading
import time
import uuid
from pathlib import Path
from typing import Optional

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles

from src import __version__
from src.config.settings import LLM_PRESETS, get_settings, resolve_llm_config
from src.memory.base import BaseMemory
from src.memory.file_memory import FileMemory
from src.models.chat import (
    ChatRequest,
    ChatResponse,
    TaskDetailResponse,
    TaskListResponse,
    TaskMessagesResponse,
)
from src.utils.logger import logger
from src.workflows.task_history import TaskHistory

# ---------------------------------------------------------------------------
# 可选鉴权：设置 API_AUTH_TOKEN 后，所有端点要求 Bearer Token
# ---------------------------------------------------------------------------
_bearer_scheme = HTTPBearer(auto_error=False)


def require_auth(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer_scheme),
) -> None:
    """可选 Bearer 鉴权：未配置 ``API_AUTH_TOKEN`` 时放行。"""
    token = get_settings().API_AUTH_TOKEN
    if not token:
        return
    if credentials is None or credentials.credentials != token:
        raise HTTPException(status_code=401, detail="未授权：缺少或无效的 Bearer Token")


app = FastAPI(
    title="无人机飞行条件助手 API",
    description="无人机飞行条件助手原型 API；当前不提供可飞许可判断",
    version=__version__,
    dependencies=[Depends(require_auth)],
)

# 单例管理器（FastAPI 同步端点运行在线程池中，需加锁避免并发重复初始化）
_assistant_instance = None
_assistant_lock = threading.Lock()
_task_history_instance = None
_task_history_lock = threading.Lock()
_chat_memory_instance = None
_chat_memory_lock = threading.Lock()


def get_assistant():
    """获取 TravelAssistant 单例实例（双重检查加锁）。"""
    global _assistant_instance
    if _assistant_instance is None:
        with _assistant_lock:
            if _assistant_instance is None:
                from src.agents.travel_assistant import TravelAssistant

                _assistant_instance = TravelAssistant()
    return _assistant_instance


def get_task_history() -> TaskHistory:
    """获取历史任务仓库单例。"""
    global _task_history_instance
    if _task_history_instance is None:
        with _task_history_lock:
            if _task_history_instance is None:
                _task_history_instance = TaskHistory()
    return _task_history_instance


def get_chat_memory() -> BaseMemory:
    """获取只读历史消息接口与聊天助手共用的会话记忆。"""
    global _chat_memory_instance
    if _chat_memory_instance is None:
        with _chat_memory_lock:
            if _chat_memory_instance is None:
                _chat_memory_instance = FileMemory()
    return _chat_memory_instance


def _resolve_session(request: ChatRequest, history: TaskHistory) -> str:
    """优先根据已归档任务恢复会话，并拒绝不一致的客户端标识。"""
    if not request.task_id:
        return request.session_id or "default"
    if request.chat_history is not None:
        raise HTTPException(
            status_code=400,
            detail="使用 task_id 恢复任务时不能同时提交 chat_history。",
        )
    thread_id = history.get_thread_id(request.task_id)
    if thread_id is None:
        raise HTTPException(status_code=404, detail="未找到指定的历史任务。")
    if request.session_id and request.session_id != thread_id:
        raise HTTPException(
            status_code=409,
            detail="task_id 与 session_id 不属于同一会话。",
        )
    return thread_id


async def _task_metadata(assistant, session_id: str) -> dict:
    """兼容测试替身和尚未产生飞行任务的普通问答。"""
    getter = getattr(assistant, "aget_task_metadata", None)
    if getter is None:
        return {}
    result = getter(session_id)
    if inspect.isawaitable(result):
        result = await result
    return result if isinstance(result, dict) else {}


@app.middleware("http")
async def access_log_middleware(request: Request, call_next):
    """访问日志 + 请求追踪：为每个请求分配 ``X-Request-ID`` 并记录耗时。"""
    request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:12]
    started = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        logger.exception(
            "请求处理异常 %s %s [req=%s]",
            request.method,
            request.url.path,
            request_id,
        )
        raise
    duration_ms = (time.perf_counter() - started) * 1000
    logger.info(
        "%s %s -> %s (%.1fms) [req=%s]",
        request.method,
        request.url.path,
        response.status_code,
        duration_ms,
        request_id,
    )
    response.headers["X-Request-ID"] = request_id
    return response


def _error(message: str, status_code: int = 502) -> JSONResponse:
    """统一错误响应体（与成功响应的 ``status`` 字段约定保持一致）。"""
    return JSONResponse(
        status_code=status_code, content={"status": "error", "message": message}
    )


@app.get("/")
def root(request: Request):
    """API 信息；浏览器访问（``Accept: text/html``）时跳转到全新 Web 前端 ``/web/``。

    curl / 健康检查 / 压测等非浏览器请求（默认 ``Accept: */*``）不受影响，
    仍返回 JSON —— 根端点 200 JSON 契约保持不变。
    """
    if "text/html" in request.headers.get("accept", ""):
        return RedirectResponse(url="/web/", status_code=307)
    return {
        "name": "无人机飞行条件助手 API",
        "version": __version__,
        "status": "running",
        "web": "/web/",
    }


@app.get("/config/llm")
def get_llm_config():
    """当前多厂商 LLM 接入配置（密钥脱敏）。

    返回生效的厂商 / 模型 / 端点，以及全部厂商预设（预设不含任何密钥，
    可安全展示），供前端展示「当前由哪家模型服务」并提供切换指引。
    切换厂商通过服务端环境变量完成（``LLM_PROVIDER`` / ``LLM_API_KEY`` /
    ``LLM_MODEL``），运行时只读。
    """
    try:
        cfg = resolve_llm_config()
    except ValueError as e:
        # provider 配置错误属服务端配置问题，返回 500 + 明确原因
        return _error(str(e), status_code=500)
    key = cfg["api_key"]
    masked = key[:4] + "****" + key[-4:] if len(key) > 12 else ("已配置" if key else "未配置")
    return {
        "status": "ok",
        "data": {
            "provider": cfg["provider"],
            "model": cfg["model"],
            "base_url": cfg["base_url"],
            "api_key": masked,
            "presets": {
                name: {"base_url": p["base_url"], "default_model": p["default_model"]}
                for name, p in LLM_PRESETS.items()
            },
        },
    }


@app.get("/api/tasks", response_model=TaskListResponse)
def list_tasks(
    limit: int = Query(default=10, ge=1, le=50),
    history: TaskHistory = Depends(get_task_history),
):
    """查询最近更新的已确认任务，供最终前端展示历史列表。"""
    return {"status": "ok", "data": history.list_tasks(limit)}


@app.get("/api/tasks/{task_id}", response_model=TaskDetailResponse)
def get_task(task_id: str, history: TaskHistory = Depends(get_task_history)):
    """查询一个任务的完整版本和评估历史。"""
    task = history.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="未找到指定的历史任务。")
    return {"status": "ok", "data": task}


@app.get("/api/tasks/{task_id}/messages", response_model=TaskMessagesResponse)
def get_task_messages(
    task_id: str,
    limit: int = Query(default=100, ge=1, le=200),
    history: TaskHistory = Depends(get_task_history),
    memory: BaseMemory = Depends(get_chat_memory),
):
    """读取历史任务对应的用户与助手对话，不暴露内部会话标识。"""
    thread_id = history.get_thread_id(task_id)
    if thread_id is None:
        raise HTTPException(status_code=404, detail="未找到指定的历史任务。")
    visible_messages = []
    for message in memory.get_messages(thread_id, limit=limit):
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        content = message.get("content")
        if role in {"user", "assistant"} and isinstance(content, str) and content:
            visible_messages.append({"role": role, "content": content})
    return {
        "status": "ok",
        "data": {"task_id": task_id, "messages": visible_messages},
    }


@app.post("/chat", response_model=ChatResponse, response_model_exclude_none=True)
async def chat(
    request: ChatRequest,
    assistant=Depends(get_assistant),
    history: TaskHistory = Depends(get_task_history),
):
    """对话（异步：LangGraph ``ainvoke``，工具调用在执行器线程中运行）。"""
    session_id = _resolve_session(request, history)
    response_text = await assistant.achat(
        request.message,
        chat_history=request.history_for_agent(),
        session_id=session_id,
    )
    return ChatResponse(response=response_text, **await _task_metadata(assistant, session_id))


@app.post("/chat/stream")
async def chat_stream(
    request: ChatRequest,
    assistant=Depends(get_assistant),
    history: TaskHistory = Depends(get_task_history),
):
    """流式对话（SSE）。

    事件流格式（``data: <json>\\n\\n``）::

        {"type": "tool_start", "name": "查询实时天气"}
        {"type": "token", "content": "..."}
        {"type": "final", "content": "完整回复"}
        data: [DONE]
    """
    session_id = _resolve_session(request, history)

    async def event_stream():
        try:
            async for event in assistant.astream_chat(
                request.message,
                chat_history=request.history_for_agent(),
                session_id=session_id,
            ):
                if event.get("type") == "final":
                    event = {**event, **await _task_metadata(assistant, session_id)}
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
        except Exception as e:  # 流中异常也要以 error 事件收尾，避免客户端悬挂
            logger.error("SSE 流异常: %s", e, exc_info=True)
            yield "data: " + json.dumps(
                {"type": "error", "message": "流式响应中断，请重试。"},
                ensure_ascii=False,
            ) + "\n\n"
        yield "data: [DONE]\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/weather/{city}")
async def get_weather(city: str, forecast: bool = False):
    from src.tools.amap.weather import AmapWeatherError, WeatherTool

    try:
        if forecast:
            data = await WeatherTool.aget_weather_forecast(city)
            if not data:
                raise AmapWeatherError("和风天气天气接口未返回有效数据。")
            return {"status": "ok", "data": WeatherTool.format_forecast_info(data)}
        data = await WeatherTool.aget_weather(city)
        if not data:
            raise AmapWeatherError("和风天气天气接口未返回有效数据。")
        return {"status": "ok", "data": WeatherTool.format_weather_info(data)}
    except AmapWeatherError as exc:
        logger.warning("天气查询失败 city=%s forecast=%s: %s", city, forecast, exc)
        return _error(str(exc))


# ---------------------------------------------------------------------------
# 全新 Web 前端（零构建静态 SPA）：挂载在 /web
# 访问 http://127.0.0.1:8000/web/ 即可使用无人机助手原型界面。
# 说明：StaticFiles 挂载不继承 app 级鉴权依赖 —— 静态资源不含敏感数据，
#       页面内 API 调用仍受 ``require_auth`` 保护（Token 在页面设置中配置）。
# ---------------------------------------------------------------------------
_WEB_STATIC_DIR = Path(__file__).resolve().parent.parent.parent / "web" / "static"
if _WEB_STATIC_DIR.is_dir():
    app.mount(
        "/web",
        StaticFiles(directory=str(_WEB_STATIC_DIR), html=True),
        name="web",
    )
