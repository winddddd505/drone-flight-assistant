# 无人机飞行条件助手原型

本项目从智能旅行助手改造为无人机飞行条件咨询原型，复用 LangGraph 对话流程、OpenAI 兼容大模型接入、FastAPI、天气查询、HTTP 缓存、日志、输入/输出安全处理和会话记忆。

## 当前能力与边界

- Web 聊天页面和 `/chat`、`/chat/stream` 对话 API。
- `/weather/{city}` 天气查询，`?forecast=true` 查询天气预报。
- 支持智谱、阿里云百炼（`qwen`）、DeepSeek、Moonshot、OpenAI、Ollama 和自定义 OpenAI 兼容端点。
- **当前没有接入权威空域/禁飞数据、法规数据、无人机型号限制或经过验证的飞行规则。** 系统不得据此给出可飞许可；对具体可飞性问题只能说明无法确认并提示核对官方渠道。

## 配置

在项目根目录创建 `.env`，按需填写：

```env
LLM_PROVIDER=qwen
LLM_API_KEY=你的百炼API_KEY
LLM_MODEL=qwen-plus
QWEATHER_API_HOST=你的专属域名.qweatherapi.com
QWEATHER_API_KEY=你的和风天气API_KEY
APP_NAME=无人机飞行条件助手
```

百炼端点已内置。不要将 `.env` 或密钥提交到版本库。

## Windows / PyCharm 启动

在 PyCharm Terminal（确保当前目录是项目根目录）运行：

```powershell
.\.venv\Scripts\python.exe -m uvicorn src.api.main:app --reload
```

浏览器访问 `http://127.0.0.1:8000/web/`；API 文档在 `http://127.0.0.1:8000/docs`。聊天接口初始化需要大模型 Key；天气查询另需和风 API Host 和 Key。配置后重启服务。

## 多轮对话与记忆

原型页在同一个浏览器标签页中会沿用会话 ID，刷新后仍可追问，但页面不会重放刷新前的聊天气泡。之前未保存的对话不会补录。

接入前端时，为每个新对话生成随机且不共享的 `session_id`，每轮向 `POST /chat` 或 `POST /chat/stream` 提交 `{"message":"用户输入","session_id":"本次会话的随机ID"}`，不要发送 `chat_history`。服务端将成功的对话保存到 `MEMORY_DIR`（默认 `memory/`），并将最近 `AGENT_HISTORY_LIMIT` 条历史（默认 8 条消息）传给模型。对既有客户端，显式发送 `chat_history`（包括空列表）仍表示由调用方管理历史；不传 ID 和历史时保持无状态。会话 ID 不等于用户鉴权；公开部署前需加入用户认证与会话归属校验。

## 验收

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\ruff.exe check .
```

手工检查：页面标题为“无人机飞行条件助手”，页面明确显示尚未接入飞行判定；可发送一般飞行前核查问题；询问具体位置能否飞时，助手不得声称已获准或“可以飞”。`/weather/北京` 可验证天气数据通路，`/docs` 不再列出 `/plan`、景点、美食、酒店和旅行路线接口。

## 结构

```text
src/config/       大模型和环境配置
src/agents/       ReAct 对话 Agent（无空域判定能力）
src/api/          FastAPI 聊天、天气和模型配置接口
src/tools/amap/   地理编码和天气查询
src/utils/        HTTP 缓存、日志、安全清理、观测
src/memory/       会话记忆基础设施
web/static/       无人机助手原型 Web 页面
tests/            单元与集成测试
```

下一步实现真实“是否可飞”功能前，需先确定适用国家/地区和权威空域数据来源，再实现可追溯、可测试的确定性判定规则；大模型仅用于解释结果。
