# 项目说明

无人机飞行条件助手对话原型，基于 LangGraph、FastAPI、多厂商 OpenAI 兼容模型接口和高德天气 API。代码注释、日志与文档使用中文。

## 当前安全边界

- 当前没有权威空域/禁飞数据，也没有经过验证的法规、机型或飞行气象判定器。
- 不得让模型将未知信息推断成“可以飞”或飞行许可；未知、过期或数据缺失时应明确回答“无法确认”。
- 天气查询不是飞行许可判断。正式判定必须依赖适用地区的权威数据和可测试的确定性规则。

## 架构约束

- FastAPI 入口：`src/api`；Agent：`src/agents`；天气与地理编码：`src/tools/amap`。
- 所有高德请求必须通过 `src/utils/http.py` 中的缓存 HTTP 方法；新增异步工具须与同步版本保持错误语义一致。
- 工具输出交给 LLM 前必须经 `src/utils/sanitize.py` 的 `sanitize_tool_output` 清洗。
- API 响应和请求 ID 约定见 `docs/architecture.md`。新增配置须更新 `src/config/settings.py` 和 `.env.example`。
- 版本号同步维护于 `src/__init__.py`、`pyproject.toml`、`CHANGELOG.md`。

## 测试

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\ruff.exe check .
```

测试不得访问真实网络或 LLM，应 mock 外部服务。
