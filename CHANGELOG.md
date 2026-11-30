# Changelog

## v1.1.0 —— AstrBot 4.28.2 适配

适配目标：`astrbot==4.28.2`（同时兼容 4.29+）。基线代码来自上游 `668a04a`（v1.0.0）。

### 新增

- **`OnAgentBeginEvent` 兜底注入**：4.28.2 提供了 `filter.on_agent_begin`，在 runner
  构建消息之后、首个 LLM 请求之前触发。插件在此直接检查/补写 `run_context.messages`
  的 system 消息，与 `req.system_prompt` 注入共用 `[[PROMPT_ANCHOR::v1]]` 标记去重。
  配置项 `inject_via_agent_begin`（默认开）。
- **`OnAgentDoneEvent` 历史回写**：4.28.2 的
  `_complete_with_assistant_response` 先把 assistant 消息 append 进
  `run_context.messages`，再触发 `OnLLMResponseEvent`。插件在
  `OnAgentDoneEvent` 里把改写后的文本回写最后一条 assistant 消息，避免偏差原文
  进入对话历史、影响下一轮。配置项 `sync_history`（默认开）。
- **流式回合保护**：4.28.2 中流式增量在 `OnAgentDoneEvent` 之前就已推送到平台，
  事后改写只会重复。新增 `skip_when_streaming`（默认开）：流式回合只做注入，
  跳过自动校正，并在日志里说明原因。
- **`/锚定 诊断` 命令**：输出 AstrBot 版本、五个钩子的可用性、Provider 与模型、
  本回合是否流式、请求缓存状态，用于确认适配是否真的生效。
- **启动自检日志**：`[anchor] 提示词锚定 v1.1.0 已加载；AstrBot 4.28.2；钩子 ...`。
- **钩子能力探测 + 降级**：按 `hasattr(filter, ...)` 与 `EventType` 是否存在判断，
  缺什么降级什么并打警告，不写死版本号。

### 修复

- `is_chunk` 的流式分片不再触发偏差判定与重试。
- 带 `tools_call_name` 的工具调用中间步不再触发重试（避免在工具链中间插一次请求）。
- `LLMResponse.role == "err"` 与空文本回复直接跳过。
- Provider 获取改为「同步 `get_using_provider(umo)` → 无参 → `get_using_provider_async`
  依次尝试」，兼容 4.28.x 与后续版本。
- `_settle_text` 改为返回布尔值，写回失败时不再谎报成功。
- 重试成功后通过 `event.set_extra("_anchor_final_text", ...)` 把结果交给历史回写，
  每条新请求开始时清理该标记，避免跨轮串话。

### 变更

- `metadata.yaml`：`version` → `1.1.0`，`astrbot_version` → `">=4.28.0"`，
  描述与 help 增补 4.28.2 适配说明与 `/锚定 诊断`。
- `_conf_schema.json`：新增 `inject_via_agent_begin` / `skip_when_streaming` /
  `sync_history`，默认值均为开。
- `/锚定 状态` 增加插件版本、兜底注入、流式策略、历史同步四项。
- 新增 `tests/test_anchor_4282.py`（17 项自检，可在纯 4.28.2 与 4.29.x 环境直接运行）。
- README 重写工作原理一节，补 4.28.2 适配要点表与验证步骤。

### 兼容性

| AstrBot | 状态 |
| --- | --- |
| 4.28.2 | 已验证（17/17 自检通过，含真实 `ToolLoopAgentRunner.reset()` 与 `MainAgentHooks.on_agent_done` 链路） |
| 4.28.0 / 4.28.1 | 同一 API 面，理论一致 |
| 4.29.3 | 已验证（17/17 自检通过），五个钩子均存在，走同一份代码 |
| < 4.28.0 | 不再声明支持（`astrbot_version: ">=4.28.0"`） |

---

## v1.0.0

- 首个版本：锚定核心注入（`OnLLMRequestEvent` → `req.system_prompt`）、
  响应校正重试（`OnLLMResponseEvent` + `provider.text_chat()`）、
  输出变体输出（`OnDecoratingResultEvent`）、`/锚定` 命令组。
