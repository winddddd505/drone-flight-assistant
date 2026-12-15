# 最终前端对接说明

## 启动和接口页

```powershell
.\.venv\Scripts\python.exe -m uvicorn src.api.main:app --host 0.0.0.0 --port 8000
```

- 同机联调：`http://127.0.0.1:8000`
- 接口页：`http://127.0.0.1:8000/docs`
- 其他电脑不能使用 `127.0.0.1`，应改用后端电脑的局域网 IP。
- 若配置了 `API_AUTH_TOKEN`，所有请求都要携带
  `Authorization: Bearer <token>`。

## ID 约定

- `session_id`：新聊天窗口生成的会话标识；新任务尚未确认时必须依靠它续接。
- `task_id`：任务首次确认并归档后由后端返回。历史任务继续对话时，前端优先传它。
- `task_no`：给用户展示的稳定短编号，例如 `1` 显示为“任务01”；不能代替 `task_id` 发起请求。
- `thread_id` 和 `checkpoint_id`：后端内部字段，不对前端返回。

## 普通聊天

新会话请求：

```http
POST /chat
Content-Type: application/json

{"message":"评估一项巡检任务","session_id":"web-chat-001"}
```

恢复历史任务：

```json
{"message":"把电量改成65%","task_id":"5b35310c901464f25a287e4c90b65f90"}
```

响应：

```json
{
  "response": "请确认修改",
  "task_id": "5b35310c901464f25a287e4c90b65f90",
  "task_revision": 2,
  "task_status": "awaiting_confirmation",
  "evaluation_status": "incomplete"
}
```

没有产生飞行任务的普通问答只返回 `response`。使用 `task_id` 时不要提交
`chat_history`；前端同时提交 `session_id` 时，它必须属于同一任务。

## 流式聊天

`POST /chat/stream` 使用与普通聊天相同的请求体，响应类型是
`text/event-stream`。每条事件格式为 `data: <JSON>`，最后是 `data: [DONE]`。

最终事件包含结构化任务状态：

```text
data: {"type":"final","content":"完整回复","task_id":"...","task_revision":2,"task_status":"needs_reassessment","evaluation_status":"incomplete"}
data: [DONE]
```

浏览器原生 `EventSource` 不支持 POST。前端应使用 `fetch()` 读取响应流，或使用
支持 POST SSE 的客户端库。

## 历史任务

```http
GET /api/tasks?limit=10
GET /api/tasks/{task_id}
GET /api/tasks/{task_id}/messages?limit=100
```

列表按更新时间倒序，`limit` 允许 1～50。详情返回：

- `task_no`：数据库分配的唯一展示序号；前端建议补足两位显示为“任务01”。
- `revisions`：每个已确认版本的完整 `snapshot` 和 `changed_fields`；
- `evaluations`：每个版本的输入、气象、传感器、结果快照和评估状态。
- `messages`：按保存顺序返回对应会话中用户与助手可见的历史对话；不返回系统提示词和工具内部消息。`limit` 允许 1～200。

历史列表、详情和对话记录都不会返回内部 `thread_id`。任务存在但没有已保存对话时，`messages` 返回空数组。

## 状态含义

- `collecting`：任务参数仍在收集；
- `awaiting_confirmation`：参数齐全，等待用户确认；
- `needs_reassessment`：当前版本评估不完整或需要重评；
- `completed`：当前配置的评估步骤已完成，但不等同于官方飞行许可；
- `evaluation_status=incomplete`：工具、数据或评估步骤不足；
- `evaluation_status=error`：评估执行失败。

前端不得把 `incomplete`、缺失字段或天气查询结果展示成“允许起飞”。

## 常见错误

- `400`：使用 `task_id` 时还提交了客户端聊天历史；
- `404`：任务编号不存在；
- `409`：`task_id` 与 `session_id` 不属于同一会话；
- `422`：字段格式或 `limit` 不合法；
- `502`：外部天气或模型服务不可用。

## JavaScript 示例

```javascript
const task = await fetch(`${baseUrl}/api/tasks/${taskId}`, {
  headers: token ? { Authorization: `Bearer ${token}` } : {},
}).then((response) => response.json());

const messages = await fetch(`${baseUrl}/api/tasks/${taskId}/messages?limit=100`, {
  headers: token ? { Authorization: `Bearer ${token}` } : {},
}).then((response) => response.json());

const chat = await fetch(`${baseUrl}/chat`, {
  method: "POST",
  headers: {
    "Content-Type": "application/json",
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
  },
  body: JSON.stringify({ task_id: taskId, message: "继续修改任务" }),
}).then((response) => response.json());
```
