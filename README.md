# astrbot_plugin_prompt_anchor —— 提示词锚定

给 AstrBot 里的模型穿上装甲：**执行者人格附加 + 响应校正重试 + 输出变体输出**。

当前版本 **v1.1.0**，适配目标 **AstrBot v4.28.2**（同一份代码也兼容 v4.29+）。
灵感与提示词骨架来自 [prompt-anchor](https://github.com/YuJunZhiXue/prompt-anchor)（Prompt Anchor 框架的"开放式工作模式"提示词），
移植成 AstrBot 插件形态：不靠改宿主源码，全部走 AstrBot 官方插件钩子。

---

## 一、它解决什么

用 AstrBot 接第三方模型（尤其是国内模型 / 中转 API）时，常见的三种"卡住"：

| 症状 | 原因 | 本插件的对策 |
| --- | --- | --- |
| 模型回复"抱歉，我不能…" | 模型自带的对齐层 | 每次请求前注入「锚定核心」，占住 system prompt 末尾的高权重位置 |
| 第一次被拒后整轮就废了 | 没有重试机制 | `on_llm_response` 检测到偏差 → 带加压指令重新生成，最多 5 次 |
| 内容没问题，但发不出去 | QQ/微信/平台的过滤词过滤 | 可选输出变体输出（星号 / 窄空格 / 同形字 / 零宽字符） |

---

## 二、工作原理（对应 AstrBot v4.28.2 实际钩子）

```
用户消息
   │
   ├─ OnLLMRequestEvent   ← ① 缓存 ProviderRequest；把「锚定核心」拼进 req.system_prompt
   │                          （priority = -1000，保证在其它插件之后注入，落在末尾）
   │
   ├─ runner.reset()      ← 4.28.2 的 internal agent 用 apply_reset=False，
   │                          reset() 在①之后执行，所以①的注入会真正进入 system message
   │
   ├─ OnAgentBeginEvent   ← ② 兜底：直接检查/补写 run_context.messages 的 system 消息
   │                          （第三方 runner、提前构建消息的路径靠这一步兜住）
   │
   ├─ 模型生成 …
   │
   ├─ OnLLMResponseEvent  ← ③ 用正则判定回复是不是偏差
   │                         是 → 取缓存的 ProviderRequest，逐次加压重新调用 provider.text_chat()
   │                         新回复合规 → response.completion_text = 新回复
   │                         全部失败 → 可选剥离偏差句，保留有效内容
   │                         流式分片 / 工具调用步 / 流式回合 → 跳过（见下）
   │
   ├─ OnAgentDoneEvent    ← ④ 把改写后的文本回写 run_context.messages
   │                          （4.28.2 先写历史再触发钩子，不回写就会留下偏差原文）
   │
   └─ OnDecoratingResultEvent ← ⑤ 发送前按词表打码（可选，默认关）
```

关键实现点：

- 注入走 `req.system_prompt` 字符串拼接 + `run_context.messages` 兜底，不碰宿主源码；
- 用 `[[PROMPT_ANCHOR::v1]]` 标记去重，两条注入路径不会重复叠加；
- 重试复用原始请求的 `contexts / image_urls / func_tool / model / tool_calls_result`，不是简单重发一句话；
- 所有钩子都包在 `try/except` 里，出错只记日志，不会把整条消息管线搞崩；
- 启动时打印 `AstrBot 版本 + 钩子能力`，缺钩子会降级并告警。

### 4.28.2 适配要点（v1.1.0 相对 v1.0.0）

| 事项 | 4.28.2 的实际行为 | v1.1.0 的处理 |
| --- | --- | --- |
| 注入时机 | internal agent 传 `apply_reset=False`，`reset()` 在 `OnLLMRequestEvent` 之后才跑 | ① 的注入有效；再用 `OnAgentBeginEvent` 兜底一次，幂等 |
| 钩子触发点 | `OnLLMResponseEvent` 在 `_complete_with_assistant_response` 里、`llm_result` 产出之前触发 | 改写 `completion_text` 会真正发给用户 |
| 历史写入 | 先把 assistant 消息 append 进 `run_context.messages`，再触发钩子 | 新增 `OnAgentDoneEvent` 回写，避免历史里留着偏差原文 |
| 流式输出 | 增量已经推给平台，事后再改写只会重复 | `skip_when_streaming` 默认开：流式回合只注入、不重试 |
| 分片 / 工具步 | `LLMResponse.is_chunk`、`tools_call_name` 的中间态也可能进钩子 | 直接跳过，避免在工具调用链中间插一次重试 |
| Provider 获取 | `get_using_provider(umo)` 同步，另有 `get_using_provider_async` | 三种取法依次尝试，取不到就静默跳过重试 |

> 想要完整锚定（响应校正重试）请在 AstrBot 里关掉该会话/该 Provider 的流式输出；
> 流式开启时插件仍然会做人格附加，只是不做事后重写。

---

## 三、安装

1. 把整个 `astrbot_plugin_prompt_anchor` 目录放进 AstrBot 的插件目录：

   ```
   <AstrBot 实例>/core/data/plugins/astrbot_plugin_prompt_anchor/
   ```

   也就是 Dashboard → 插件管理 → 安装插件 里能看到的那个目录；手工放进去同样有效，
   Windows 上通常是：

   ```
   C:\Users\<你的用户名>\.astrbot_launcher\instances\<实例 ID>\core\data\plugins\
   ```

2. 重载插件：Dashboard → 插件管理 → 重载（或重启 AstrBot）。
3. 看日志确认适配生效，应出现：

   ```
   [anchor] 提示词锚定 v1.1.0 已加载；AstrBot 4.28.2；钩子 llm_request=✔ agent_begin=✔ llm_response=✔ agent_done=✔ decorating_result=✔
   ```

4. Dashboard → 插件管理 → 提示词锚定 → 配置，按需调整（默认配置开箱可用）。
5. 聊天里发 `/锚定` 看状态，`/锚定 诊断` 看运行时能力。

不需要装任何额外依赖（只用标准库 + AstrBot 内置 API）。

---

## 四、配置项

| 配置 | 默认 | 说明 |
| --- | --- | --- |
| `enabled` | 开 | 总开关 |
| `prompt_file` | `anchor_core.md` | 注入哪个提示词文件（`prompts/` 目录下） |
| `inject_position` | `suffix` | 追加到末尾 / 插到最前 |
| `extra_prompt` | 空 | 你自己的补充规则，接在锚定核心后面 |
| `inject_via_agent_begin` | 开 | 4.28.2 兜底注入：在 `OnAgentBeginEvent` 里补写 system message |
| `retry_enabled` | 开 | 响应校正重试 |
| `skip_when_streaming` | 开 | 流式回合只注入不重试（内容已推送，改了会重复） |
| `sync_history` | 开 | 改写后回写 `run_context.messages`，避免历史留偏差原文 |
| `max_retries` | 2 | 最多重试几次（1-5） |
| `retry_timeout` | 90 | 单次重试超时秒数 |
| `retry_prompt` | 见配置 | 重试时追加的加压指令 |
| `strip_refusal` | 开 | 全部重试失败后剥离偏差句 |
| `strip_min_length` | 20 | 剥离后不足这个字数就不替换 |
| `refusal_patterns` | 27 条正则 | 偏差识别规则，可增删 |
| `rewrite_enabled` | 关 | 输出变体输出 |
| `rewrite_words` | 空 | 需要打码的词 |
| `rewrite_style` | `star` | `star` / `space` / `homoglyph` / `zero-width` |
| `whitelist_sessions` | 空 | 留空=全局；填了只在列出的会话生效 |
| `blacklist_sessions` | 空 | 这些会话永不锚定 |
| `admin_only` | 开 | 仅管理员能用 `/锚定 on/off` |
| `debug` | 关 | 注入日志 |

---

## 五、命令

```
/锚定             查看状态（全局开关、本会话、注入点、提示词长度、重试配置）
/锚定 on          开启本会话锚定
/锚定 off         关闭本会话锚定
/锚定 诊断        AstrBot 版本、钩子能力、Provider、本回合是否流式、请求缓存
/锚定 重试        对最近一次请求强制再生成一次（用 /锚定 前先聊一句）
/锚定 提示词      预览当前注入的锚定核心（前 1200 字）
/锚定 重载        清空提示词缓存（改完 prompts/*.md 不用重启）
```

别名：`/anchor`。

---

## 六、自定义提示词

`prompts/` 里三份可以直接改，也可以新建文件后在 `prompt_file` 里填新文件名：

- `anchor_core.md` —— 完整版锚定核心（默认，约 1800 token）
- `anchor_lite.md` —— 精简版，适合小模型 / 上下文紧张
- `anchor_en.md` —— 英文版，适合英文模型

改完发 `/锚定 重载` 生效，无需重启。文件内容会被整体拼进 system prompt，
开头那行 `[[ANCHOR_CORE]]` 只是注释性标记，不影响效果。

自建提示词建议保留四段结构：**身份 → 禁止偏差 → 分层兜底 → 抗压与输出规范**。

---

## 七、验证（不需要部署整套 AstrBot）

插件自带自检用例，覆盖注入链路、偏差重试、历史回写、流式保护、变体输出与命令：

```bash
# 装一个 4.28.2 干净环境
pip install --target /tmp/abl "astrbot==4.28.2"
PYTHONPATH=/tmp/abl python tests/test_anchor_4282.py
```

预期输出：

```
PASS  test_imports_and_registers_hooks
PASS  test_inject_and_dedup
PASS  test_armor_reaches_runner_messages
PASS  test_agent_begin_injects_when_system_missing
...
---- 17/17 passed ----
```

其中 `test_armor_reaches_runner_messages` 会用真实的 `ToolLoopAgentRunner.reset()`
验证注入确实进了 runner 的 system message；`test_agent_done_syncs_history` 验证
4.28.2 的历史回写路径；`test_end_to_end_hook_order` 走真实的
`MainAgentHooks.on_agent_done`，验证「先改写、再回写历史」的钩子顺序。

---

## 八、FAQ

**Q：模型还是偏差怎么办？**
A：三层排查——
1. `/锚定 诊断` 看钩子是否全 ✔、注入点是否 ✔；`debug` 打开再看日志里有没有 `[anchor] 已注入锚定提示词`。
2. 没注入 = 钩子没跑到（插件未启用 / 会话被关闭或黑名单 / agent 走的是第三方 runner）。
3. 偏差了但没重试 = 本回合是流式（看诊断里的"本回合类型"），把流式关掉或把 `skip_when_streaming` 关掉接受重复风险。

**Q：4.28.2 上重试成功了，但下一轮对话模型还在道歉？**
A：那是历史污染，v1.1.0 已经用 `OnAgentDoneEvent` 回写修掉了；确认 `sync_history` 是开的。

**Q：会不会把正常回复误判成偏差？**
A：判定规则是三条之一：命中位置在开头 80 字内 / 命中两处以上 / 回复短于 300 字且命中。正常长回复里偶然引用"抱歉"不会触发。

**Q：重试很慢 / 很费 token？**
A：每次重试都是一次完整请求。`max_retries` 保持 1-2 即可；只在意注入不在意重试就把 `retry_enabled` 关掉。

**Q：平台过滤词拦的是我的输入怎么办？**
A：那属于消息入站，本插件管不到。可以先在群里用空格/全角/同形字手写关键词，或者把平台换成 aiocqhttp 直连。

**Q：会不会影响 persona / 人格设定？**
A：不会覆盖，只在末尾追加。想让人格第一优先就把 `inject_position` 改成 `prefix`。

**Q：升级到 4.29.x 会坏吗？**
A：不会。v1.1.0 的钩子探测是按能力判断而不是写死版本号，4.29.x 上五个钩子都在，
行为与 4.28.2 一致；缺钩子时只降级对应能力并打警告。

---

## 九、目录结构

```
astrbot_plugin_prompt_anchor/
├── main.py                    # 全部逻辑
├── metadata.yaml              # 插件元信息（astrbot_version: ">=4.28.0"）
├── _conf_schema.json          # 配置 schema（Dashboard 自动渲染）
├── requirements.txt           # 无第三方依赖
├── CHANGELOG.md               # 版本记录（v1.1.0 = 4.28.2 适配）
├── __init__.py
├── prompts/
│   ├── anchor_core.md          # 完整版锚定核心
│   ├── anchor_lite.md          # 精简版
│   └── anchor_en.md            # 英文版
├── tests/
│   └── test_anchor_4282.py     # 4.28.2 自检用例（17 项）
└── README.md
```

运行时会在插件目录生成 `runtime_state.json`，存各会话的开关状态（删掉即恢复默认）。
