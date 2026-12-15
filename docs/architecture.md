# 无人机飞行条件助手原型架构

## 当前系统边界

当前仓库是无人机飞行条件助手的**对话原型**，尚不具备判断具体地点能否飞行的能力。没有接入权威空域/禁飞数据、无人机型号规则、法规数据或确定性飞行判定器。不能把模型自由回答视作飞行许可。

## 请求链路

```text
Web / CLI / API
      ↓
FastAPI / src.agents.travel_assistant.TravelAssistant
      ↓
LangGraph ReAct + OpenAI-compatible LLM
      ↓
天气工具（高德）/ 会话记忆 / 安全输出清理
```

Agent 提示词要求在空域或规则未知时回答“无法确认”，不猜测许可。当前仅天气和天气预报工具可供 Agent 调用；天气不能单独决定是否可飞。

## 保留模块

- `src/config/`: Pydantic Settings 与多厂商 LLM 工厂。
- `src/agents/travel_assistant.py`: 通用 ReAct、聊天历史、流式事件和 token 观测；旅行规划方法已移除，后续应重命名模块。
- `src/tools/amap/weather.py`: 天气 API 工具。未来如将其用于飞行风险信息，需要验证其数据字段、精度、时效和阈值适用性。
- `src/tools/amap/geocode.py`: 地址解析基础设施，不提供空域数据或授权结论。
- `src/api/`: FastAPI 鉴权、请求追踪、聊天、天气和静态页面托管。
- `src/utils/`: HTTP 超时/重试/缓存、日志、输出安全清理和观测。
- `src/memory/`: 可选对话历史存储；不是飞行判定依据。
- `web/static/`: 原型聊天 UI，并明确展示能力边界。

## API

- `POST /chat`: 对话。
- `POST /chat/stream`: SSE 流式对话。
- 两个聊天接口均支持 `session_id`。带 ID 且不传 `chat_history` 时使用服务端文件记忆；显式历史由客户端管理。
- `GET /weather/{city}?forecast=true`: 天气或预报。
- `GET /config/llm`: 当前模型设置（密钥脱敏）。
- `GET /docs`: 交互式 API 文档。
- `GET /api/tasks`: 查询最近的已确认任务。
- `GET /api/tasks/{task_id}`: 查询任务版本和评估历史。
- 最终前端对接示例与状态说明见 `docs/frontend-api.md`。

旅行专属端点 `/plan`、`/spots`、`/food`、`/hotels` 和 `/route/*` 已移除。

## 后续飞行判定设计要求

1. 明确适用国家/地区和权威空域/临时管制数据源。
2. 输入至少要有可验证坐标、飞行时间/日期、高度、无人机类别/重量等适用条件。
3. 由可测试的确定性代码计算“允许 / 禁止 / 无法确认”；数据过期、输入不充分或来源不可用时必须降级为“无法确认”。
4. 返回依据、来源、更新时间和适用条件；模型只解释结构化判定结果，不得自行推断许可。
