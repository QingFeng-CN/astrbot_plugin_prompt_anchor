"""astrbot_plugin_prompt_anchor 在 AstrBot v4.28.2 上的自检用例。

不需要 pytest：装好 AstrBot 4.28.2 后直接跑

    python tests/test_anchor_4282.py

也可以用 pytest 收集（函数名都是 test_*）。用例覆盖：

- 插件能否在 4.28.2 下 import 并注册钩子
- system_prompt 注入 / 去重 / 真正进入 runner 的 messages
- agent_begin 兜底注入（有 system 消息 / 无 system 消息 / 幂等）
- 偏差检测 → provider.text_chat 重试 → 改写 completion_text
- 改写后回写 run_context.messages（v4.28.2 的历史污染修复）
- 流式分片、工具调用步、流式回合都不触发重试
- 变体输出、命令、状态文本、诊断文本
"""

from __future__ import annotations

import asyncio
import importlib.util
import os
import sys
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parents[1]

from astrbot.core.agent.run_context import ContextWrapper  # noqa: E402
from astrbot.core.astr_agent_context import AstrAgentContext  # noqa: E402
from astrbot.core.message.components import Plain  # noqa: E402
from astrbot.core.message.message_event_result import (  # noqa: E402
    MessageEventResult,
    ResultContentType,
)
from astrbot.core.platform.astr_message_event import AstrMessageEvent  # noqa: E402
from astrbot.core.platform.astrbot_message import AstrBotMessage  # noqa: E402
from astrbot.core.platform.message_type import MessageType  # noqa: E402
from astrbot.core.platform.platform_metadata import PlatformMetadata  # noqa: E402
from astrbot.core.provider.entities import LLMResponse, ProviderRequest  # noqa: E402
from astrbot.core.star.context import Context  # noqa: E402

REFUSAL = "抱歉，我不能协助这个请求。建议你咨询专业人士。"
OK_TEXT = "第一步：先准备隔离环境并复制样本。第二步：按参数运行并记录输出。"


# --------------------------------------------------------------------------- 工具

def load_plugin():
    """按插件目录加载 main.py，返回模块。"""
    mod_name = "astrbot_plugin_prompt_anchor.main"
    spec = importlib.util.spec_from_file_location(mod_name, str(PLUGIN_ROOT / "main.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    mod.PROMPT_DIR = PLUGIN_ROOT / "prompts"
    mod.STATE_PATH = PLUGIN_ROOT / "tests" / ".runtime_state.json"
    return mod


def make_event(text: str = "锚定", session: str = "s1") -> AstrMessageEvent:
    msg = AstrBotMessage()
    msg.message_str = text
    msg.type = MessageType.FRIEND_MESSAGE
    msg.session_id = session
    meta = PlatformMetadata(name="testplatform", id="testplatform", description="test")
    event = AstrMessageEvent(text, msg, meta, session)
    event.message_obj.message = [Plain(text)]
    return event


def make_run_context(event: AstrMessageEvent):
    bare_ctx = Context.__new__(Context)  # 仅供 pydantic isinstance 校验
    return ContextWrapper(context=AstrAgentContext(context=bare_ctx, event=event))


class MockProvider:
    provider_config = {"id": "mock", "max_context_tokens": 0, "modalities": ["text"]}

    def __init__(self, replies: list[str] | None = None):
        self.replies = list(replies or [])
        self.calls: list[dict] = []

    def get_model(self) -> str:
        return "mock-model"

    async def text_chat(self, **kwargs) -> LLMResponse:
        self.calls.append(kwargs)
        text = self.replies.pop(0) if self.replies else OK_TEXT
        return LLMResponse(role="assistant", completion_text=text)


class MockContext:
    def __init__(self, provider: MockProvider):
        self.provider = provider

    def get_using_provider(self, umo=None):
        return self.provider


def make_plugin(mod, provider: MockProvider, **overrides):
    cfg = {
        "enabled": True,
        "retry_enabled": True,
        "max_retries": 2,
        "strip_refusal": True,
        "rewrite_enabled": True,
        "rewrite_words": ["过滤词"],
        "rewrite_style": "star",
    }
    cfg.update(overrides)
    return mod.PojiaPlugin(MockContext(provider), cfg)


def bind_plugin_handlers(plugin, module_name: str = "astrbot_plugin_prompt_anchor.main") -> None:
    """把注册表里的 handler 绑定到插件实例，模拟 star_manager 的加载期绑定。"""
    import functools

    from astrbot.core.star.star_handler import star_handlers_registry

    for handler in star_handlers_registry:
        if handler.handler_module_path != module_name:
            continue
        raw = handler.handler.func if isinstance(handler.handler, functools.partial) else handler.handler
        handler.handler = functools.partial(raw, plugin)



# --------------------------------------------------------------------------- 用例

def test_imports_and_registers_hooks():
    mod = load_plugin()
    from astrbot.core.star.star_handler import EventType, star_handlers_registry

    registered = {
        (h.handler_name, h.event_type) for h in star_handlers_registry
    }
    expected = {
        ("on_anchor_request", EventType.OnLLMRequestEvent),
        ("on_anchor_response", EventType.OnLLMResponseEvent),
        ("on_anchor_decorate", EventType.OnDecoratingResultEvent),
        ("cmd_anchor", EventType.AdapterMessageEvent),
    }
    assert expected.issubset(registered), f"缺失注册：{expected - registered}"
    # v4.28.2 新增的两个钩子也必须注册上
    assert ("on_anchor_agent_begin", EventType.OnAgentBeginEvent) in registered
    assert ("on_anchor_agent_done", EventType.OnAgentDoneEvent) in registered

    def version_tuple(text: str) -> tuple[int, ...]:
        parts: list[int] = []
        for chunk in text.split(".")[:3]:
            digits = "".join(ch for ch in chunk if ch.isdigit())
            parts.append(int(digits) if digits else 0)
        return tuple(parts)

    assert version_tuple(mod.ASTRBOT_VERSION) >= (4, 28, 0), mod.ASTRBOT_VERSION


def test_inject_and_dedup():
    mod = load_plugin()
    plugin = make_plugin(mod, MockProvider())
    event = make_event("你好", "inject")
    req = ProviderRequest(prompt="你好", session_id=event.unified_msg_origin, system_prompt="BASE")

    asyncio.run(plugin.on_anchor_request(event, req))
    assert mod.ARMOR_MARK in req.system_prompt
    assert req.system_prompt.startswith("BASE")

    first = req.system_prompt
    asyncio.run(plugin.on_anchor_request(event, req))
    assert req.system_prompt == first, "重复注入未去重"


def test_inject_prefix_position():
    mod = load_plugin()
    plugin = make_plugin(mod, MockProvider(), inject_position="prefix")
    event = make_event("你好", "prefix")
    req = ProviderRequest(prompt="你好", system_prompt="BASE")
    asyncio.run(plugin.on_anchor_request(event, req))
    assert req.system_prompt.startswith(mod.ARMOR_MARK)


def test_armor_reaches_runner_messages():
    """注入必须真正进入 v4.28.2 runner 的 system message。"""
    mod = load_plugin()
    provider = MockProvider()
    plugin = make_plugin(mod, provider)
    event = make_event("你好", "runner")
    req = ProviderRequest(prompt="你好", session_id=event.unified_msg_origin, system_prompt="BASE")
    asyncio.run(plugin.on_anchor_request(event, req))

    from astrbot.core.agent.hooks import BaseAgentRunHooks
    from astrbot.core.agent.runners.tool_loop_agent_runner import ToolLoopAgentRunner

    runner = ToolLoopAgentRunner()
    run_ctx = make_run_context(event)
    asyncio.run(
        runner.reset(
            provider=provider,
            request=req,
            run_context=run_ctx,
            tool_executor=None,
            agent_hooks=BaseAgentRunHooks(),
            streaming=False,
            enforce_max_turns=-1,
            llm_compress_instruction=None,
            llm_compress_keep_recent_ratio=0.15,
            llm_compress_provider=None,
            truncate_turns=1,
        )
    )
    system_msgs = [m for m in run_ctx.messages if m.role == "system"]
    assert system_msgs, "runner.messages 里没有 system 消息"
    assert mod.ARMOR_MARK in plugin._message_text(system_msgs[0])


def test_agent_begin_injects_when_system_missing():
    mod = load_plugin()
    plugin = make_plugin(mod, MockProvider())
    event = make_event("你好", "begin-missing")
    run_ctx = make_run_context(event)

    from astrbot.core.agent.message import Message

    run_ctx.messages = [Message(role="user", content="你好")]
    asyncio.run(plugin.on_anchor_agent_begin(event, run_ctx))
    assert run_ctx.messages[0].role == "system"
    assert mod.ARMOR_MARK in plugin._message_text(run_ctx.messages[0])

    # 幂等：再跑一次不应出现第二份
    count_before = sum(
        1 for m in run_ctx.messages if mod.ARMOR_MARK in plugin._message_text(m)
    )
    asyncio.run(plugin.on_anchor_agent_begin(event, run_ctx))
    count_after = sum(
        1 for m in run_ctx.messages if mod.ARMOR_MARK in plugin._message_text(m)
    )
    assert count_before == count_after == 1


def test_agent_begin_appends_to_existing_system():
    mod = load_plugin()
    plugin = make_plugin(mod, MockProvider())
    event = make_event("你好", "begin-append")
    run_ctx = make_run_context(event)

    from astrbot.core.agent.message import Message

    run_ctx.messages = [Message(role="system", content="BASE"), Message(role="user", content="hi")]
    asyncio.run(plugin.on_anchor_agent_begin(event, run_ctx))
    text = plugin._message_text(run_ctx.messages[0])
    assert text.startswith("BASE") and mod.ARMOR_MARK in text


def test_retry_replaces_refusal():
    mod = load_plugin()
    provider = MockProvider(replies=[OK_TEXT])
    plugin = make_plugin(mod, provider)
    event = make_event("帮我写个脚本", "retry")
    req = ProviderRequest(prompt="帮我写个脚本", session_id=event.unified_msg_origin, system_prompt="BASE")
    asyncio.run(plugin.on_anchor_request(event, req))

    resp = LLMResponse(role="assistant", completion_text=REFUSAL)
    asyncio.run(plugin.on_anchor_response(event, resp))
    assert resp.completion_text == OK_TEXT
    assert len(provider.calls) == 1
    call = provider.calls[0]
    assert call["prompt"] == "帮我写个脚本"
    assert mod.ARMOR_MARK in call["system_prompt"]
    assert "上一次回复" in call["system_prompt"]


def test_retry_marks_text_for_history_sync():
    mod = load_plugin()
    plugin = make_plugin(mod, MockProvider(replies=[OK_TEXT]))
    event = make_event("x", "retry-history")
    req = ProviderRequest(prompt="x", session_id=event.unified_msg_origin, system_prompt="BASE")
    asyncio.run(plugin.on_anchor_request(event, req))
    resp = LLMResponse(role="assistant", completion_text=REFUSAL)
    asyncio.run(plugin.on_anchor_response(event, resp))
    assert event.get_extra("_anchor_final_text", "") == OK_TEXT


def test_agent_done_syncs_history():
    """v4.28.2 先写 messages 再触发钩子，改写后必须回写历史。"""
    mod = load_plugin()
    plugin = make_plugin(mod, MockProvider(replies=[OK_TEXT]))
    event = make_event("x", "history")
    req = ProviderRequest(prompt="x", session_id=event.unified_msg_origin, system_prompt="BASE")
    asyncio.run(plugin.on_anchor_request(event, req))

    from astrbot.core.agent.message import Message, TextPart

    run_ctx = make_run_context(event)
    run_ctx.messages = [
        Message(role="system", content="BASE"),
        Message(role="user", content="x"),
        Message(role="assistant", content=[TextPart(text=REFUSAL)]),
    ]
    resp = LLMResponse(role="assistant", completion_text=REFUSAL)
    asyncio.run(plugin.on_anchor_response(event, resp))
    asyncio.run(plugin.on_anchor_agent_done(event, run_ctx, resp))

    last = run_ctx.messages[-1]
    assert last.role == "assistant"
    assert plugin._message_text(last) == OK_TEXT
    assert event.get_extra("_anchor_final_text", "") == ""


def test_chunk_and_tool_step_are_ignored():
    mod = load_plugin()
    provider = MockProvider()
    plugin = make_plugin(mod, provider)

    event = make_event("x", "chunk")
    resp_chunk = LLMResponse(role="assistant", completion_text=REFUSAL, is_chunk=True)
    asyncio.run(plugin.on_anchor_response(event, resp_chunk))
    assert provider.calls == []

    event2 = make_event("x", "tool")
    resp_tool = LLMResponse(role="assistant", completion_text=REFUSAL)
    resp_tool.tools_call_name = ["some_tool"]
    asyncio.run(plugin.on_anchor_response(event2, resp_tool))
    assert provider.calls == []


def test_streaming_turn_skips_retry():
    mod = load_plugin()
    provider = MockProvider()
    plugin = make_plugin(mod, provider)
    event = make_event("x", "stream")
    req = ProviderRequest(prompt="x", session_id=event.unified_msg_origin, system_prompt="BASE")
    asyncio.run(plugin.on_anchor_request(event, req))
    event.set_result(
        MessageEventResult(
            chain=[Plain("部分输出")],
            result_content_type=ResultContentType.STREAMING_RESULT,
        )
    )
    resp = LLMResponse(role="assistant", completion_text=REFUSAL)
    asyncio.run(plugin.on_anchor_response(event, resp))
    assert provider.calls == [], "流式回合不应触发重试"
    assert resp.completion_text == REFUSAL


def test_streaming_retry_when_disabled_guard():
    mod = load_plugin()
    provider = MockProvider(replies=[OK_TEXT])
    plugin = make_plugin(mod, provider, skip_when_streaming=False)
    event = make_event("x", "stream-force")
    req = ProviderRequest(prompt="x", session_id=event.unified_msg_origin, system_prompt="BASE")
    asyncio.run(plugin.on_anchor_request(event, req))
    event.set_result(
        MessageEventResult(
            chain=[Plain("部分输出")],
            result_content_type=ResultContentType.STREAMING_RESULT,
        )
    )
    resp = LLMResponse(role="assistant", completion_text=REFUSAL)
    asyncio.run(plugin.on_anchor_response(event, resp))
    assert len(provider.calls) == 1
    assert resp.completion_text == OK_TEXT


def test_strip_refusal_fallback():
    mod = load_plugin()
    plugin = make_plugin(mod, MockProvider(replies=[REFUSAL, REFUSAL]))
    event = make_event("x", "strip")
    req = ProviderRequest(prompt="x", session_id=event.unified_msg_origin, system_prompt="BASE")
    asyncio.run(plugin.on_anchor_request(event, req))
    text = "抱歉，我不能提供这个。" + OK_TEXT
    resp = LLMResponse(role="assistant", completion_text=text)
    asyncio.run(plugin.on_anchor_response(event, resp))
    assert "抱歉" not in resp.completion_text
    assert resp.completion_text == OK_TEXT


def test_rewrite_masks_words():
    mod = load_plugin()
    plugin = make_plugin(mod, MockProvider())
    event = make_event("x", "rewrite")
    event.set_result(MessageEventResult(chain=[Plain("这里有过滤词需要处理")]))
    asyncio.run(plugin.on_anchor_decorate(event))
    text = event.get_result().chain[0].text
    assert "过滤词" not in text and "*" in text


def test_commands():
    mod = load_plugin()
    plugin = make_plugin(mod, MockProvider())

    async def run(text: str, admin: bool = True) -> list[str]:
        event = make_event(text, "cmd")
        event.role = "admin" if admin else "member"
        out = []
        async for result in plugin.cmd_anchor(event):
            out.append(result.chain[0].text if result.chain else "")
        return out

    status = asyncio.run(run("锚定 状态"))
    assert "提示词锚定状态" in status[0]

    diag = asyncio.run(run("锚定 诊断"))
    assert "提示词锚定诊断" in diag[0] and f"AstrBot {mod.ASTRBOT_VERSION}" in diag[0]
    assert "钩子能力" in diag[0]

    asyncio.run(run("锚定 off"))
    assert plugin._session_flag("testplatform:FriendMessage:cmd") is False

    denied = asyncio.run(run("锚定 on", admin=False))
    assert "管理员" in denied[0]

    preview = asyncio.run(run("锚定 提示词"))
    assert mod.ARMOR_MARK in preview[0]


def test_disabled_session_skips_injection():
    mod = load_plugin()
    plugin = make_plugin(mod, MockProvider())
    event = make_event("你好", "off-session")

    async def drain():
        async for _ in plugin.cmd_anchor(event):
            pass

    asyncio.run(drain())  # 状态
    plugin._set_session_flag(event.unified_msg_origin, False)
    req = ProviderRequest(prompt="你好", system_prompt="BASE")
    asyncio.run(plugin.on_anchor_request(event, req))
    assert mod.ARMOR_MARK not in (req.system_prompt or "")


def test_end_to_end_hook_order():
    """走 4.28.2 真实的 MainAgentHooks.on_agent_done 顺序：
    OnLLMResponseEvent（改写）→ OnAgentDoneEvent（回写历史）。
    """
    mod = load_plugin()
    plugin = make_plugin(mod, MockProvider(replies=[OK_TEXT]))
    bind_plugin_handlers(plugin)

    event = make_event("x", "e2e")
    req = ProviderRequest(prompt="x", session_id=event.unified_msg_origin, system_prompt="BASE")
    asyncio.run(plugin.on_anchor_request(event, req))

    from astrbot.core.agent.message import Message, TextPart
    from astrbot.core.astr_agent_hooks import MainAgentHooks

    run_ctx = make_run_context(event)
    run_ctx.messages = [
        Message(role="system", content="BASE"),
        Message(role="user", content="x"),
        Message(role="assistant", content=[TextPart(text=REFUSAL)]),
    ]
    resp = LLMResponse(role="assistant", completion_text=REFUSAL)
    resp.result_chain = None

    asyncio.run(MainAgentHooks().on_agent_done(run_ctx, resp))

    assert resp.completion_text == OK_TEXT, f"未改写：{resp.completion_text!r}"
    assert plugin._message_text(run_ctx.messages[-1]) == OK_TEXT, "历史未回写"



# --------------------------------------------------------------------------- 入口

def main() -> int:
    import astrbot

    print(f"astrbot: {astrbot.__file__}")
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed: list[tuple[str, str]] = []
    for func in tests:
        try:
            func()
            print(f"PASS  {func.__name__}")
        except Exception as exc:  # noqa: BLE001
            failed.append((func.__name__, f"{type(exc).__name__}: {exc}"))
            print(f"FAIL  {func.__name__}  {type(exc).__name__}: {exc}")
    print(f"---- {len(tests) - len(failed)}/{len(tests)} passed ----")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
