"""Run Sequora's own agent for one web request, streaming what it does.

``DemoAgent`` inherits ``genex_sdk.agent.SequenceAnalysisAgent`` with
website-specific configuration:

* it omits the research prompt's "smallest set of tool calls" principle from
  its own prompt, leaving the research source unchanged;
* it launches with the demo's tool policy (see policy.py), an isolated Claude
  Code config directory, no user or project settings, a per-run working
  folder, and a one-run token for the model relay instead of a credential;
* it reports each tool call, reasoning summary and narration as an event, by
  wrapping the agent's own tool tracker and response stream rather than
  re-implementing the agent loop;
* it prices every response as it arrives and interrupts the run when the
  estimate reaches its budget (see billing.py).
"""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
from pathlib import Path
from typing import Any, Awaitable, Callable

from claude_agent_sdk import AssistantMessage, HookMatcher, ResultMessage, StreamEvent, SystemMessage, TextBlock
from genex_sdk.agent import SYSTEM_PROMPT, SequenceAnalysisAgent

from .billing import CLI_SHARE, WATCHDOG_SHARE, CostMeter
from .config import Config, Model
from .policy import BUILTINS, WITHHELD_BUILTINS, ToolPolicy

log = logging.getLogger("sequora.agent")

Emit = Callable[[dict], Awaitable[None]]

DETAIL_CHARS = 4000
INPUT_CHARS = 300

# This override applies only to DemoAgent. The research prompt and the base
# agent retain their original instructions; all other evidence rules remain.
WEB_SYSTEM_PROMPT = "\n".join(
    line for line in SYSTEM_PROMPT.split("\n")
    if "smallest set of tool calls" not in line.casefold()
)


class DemoAgent(SequenceAnalysisAgent):
    def __init__(self, cfg: Config, model: Model, policy: ToolPolicy, run_dir: Path,
                 hold_usd: float, emit: Emit, claude_config_dir: Path, relay_url: str, run_token: str):
        self._emit = emit
        self._relay_url = relay_url
        self._run_token = run_token
        self._policy = policy
        self._run_dir = run_dir
        self._claude_config_dir = claude_config_dir
        self._cli = cfg.claude_cli
        self.hold_usd = hold_usd
        self.meter = CostMeter({model.id: model}, model)
        self.stopped_for_budget = False
        self.result_message: ResultMessage | None = None
        self._streaming: tuple[str | None, str | None] = (None, None)  # (message id, model) being streamed
        effort = cfg.reasoning_effort or None
        super().__init__(
            model=model.id,
            cwd=str(run_dir),
            max_turns=cfg.max_turns,
            max_budget_usd=round(hold_usd * CLI_SHARE, 4),
            # Older research-agent versions validate only low/medium/high/max.
            # Initialize with a supported value, then set the website's actual
            # effort before building any SDK options or making a model request.
            reasoning_effort="high" if effort == "xhigh" else effort,
            enable_thinking=True,
            system_prompt=WEB_SYSTEM_PROMPT,
            fallback_model="",
        )
        if effort == "xhigh":
            self.reasoning_effort = effort

    # The base class assigns a fresh ToolUsageTracker at the start of every
    # analysis; this property wraps whatever it assigns so tool activity is
    # reported as it happens.
    @property
    def _tracker(self):
        return self.__dict__.get("_tracker_impl")

    @_tracker.setter
    def _tracker(self, value):
        self.__dict__["_tracker_impl"] = None if value is None else _ReportingTracker(value, self._report)

    def _build_options(self):
        opts = super()._build_options()
        opts.tools = list(BUILTINS)
        opts.allowed_tools = [t for t in opts.allowed_tools if self._policy.allows(t)] + ["Read", "ToolSearch"]
        opts.disallowed_tools = list(opts.disallowed_tools) + list(WITHHELD_BUILTINS)
        opts.setting_sources = []
        opts.strict_mcp_config = True
        opts.include_partial_messages = True  # stream usage events carry final token counts
        opts.fallback_model = None
        opts.cli_path = self._cli or shutil.which("claude") or None
        opts.env = {
            **(opts.env or {}),
            # Model requests go to the local relay with a one-run token; the
            # real credential never enters this process tree (relay.py).
            "ANTHROPIC_BASE_URL": self._relay_url,
            "ANTHROPIC_API_KEY": self._run_token,
            "CLAUDE_CONFIG_DIR": str(self._claude_config_dir),
            "DISABLE_AUTOUPDATER": "1",
            "DISABLE_TELEMETRY": "1",
            "DISABLE_ERROR_REPORTING": "1",
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        }
        opts.hooks["PreToolUse"].insert(0, HookMatcher(matcher=None, hooks=[self._policy_hook]))
        return opts

    async def __aenter__(self):
        await super().__aenter__()
        self._client = _ObservedClient(self._client, self._on_message)
        return self

    async def _policy_hook(self, hook_input: dict, tool_use_id: str | None, context: Any) -> dict:
        tool = hook_input.get("tool_name", "")
        reason = self._policy.check(tool, hook_input.get("tool_input") or {}, str(self._run_dir))
        if reason is None:
            return {}
        await self._send({"type": "tool_denied", "id": hook_input.get("tool_use_id") or tool_use_id,
                          "tool": _short(tool), "reason": reason})
        return {"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}}

    async def _on_message(self, message: Any) -> None:
        if isinstance(message, StreamEvent):
            await self._on_stream_event(message.event or {})
        elif isinstance(message, SystemMessage) and getattr(message, "subtype", None) == "init":
            servers = {s.get("name"): s.get("status") for s in (message.data or {}).get("mcp_servers", [])}
            await self._send({"type": "status", "phase": "connected",
                              "servers": {k: v for k, v in servers.items() if k}})
        elif isinstance(message, AssistantMessage):
            if self._streaming[0] is None:  # no stream events seen: fall back to block usage
                await self._meter(getattr(message, "message_id", None), message.model, message.usage)
            for block in message.content:
                if isinstance(block, TextBlock) and _is_narration(block.text):
                    await self._send({"type": "note", "text": block.text.strip()[:DETAIL_CHARS]})
        elif isinstance(message, ResultMessage):
            self.result_message = message

    async def _on_stream_event(self, event: dict) -> None:
        # message_start carries the input and cache counts; message_delta the
        # final output count (thinking included). Assistant messages alone
        # report output tokens before generation has finished.
        kind = event.get("type")
        if kind == "message_start":
            msg = event.get("message") or {}
            self._streaming = (msg.get("id"), msg.get("model"))
            await self._meter(*self._streaming, msg.get("usage"))
        elif kind == "message_delta":
            await self._meter(*self._streaming, event.get("usage"))

    async def _meter(self, message_id: str | None, model_id: str | None, usage: dict | None) -> None:
        before = self.meter.total
        total = self.meter.observe(message_id, model_id, usage)
        if total - before < 0.0005:
            return
        await self._send({"type": "cost", "usd": round(total, 4)})
        if total >= self.hold_usd * WATCHDOG_SHARE and not self.stopped_for_budget:
            self.stopped_for_budget = True
            await self._send({"type": "status", "phase": "budget_reached"})
            asyncio.create_task(self._interrupt())

    async def _interrupt(self) -> None:
        try:
            await self._client.interrupt()
        except Exception as exc:  # noqa: BLE001 - the run's timeout still applies
            log.warning("interrupt failed: %s", exc)

    async def _report(self, event: dict) -> None:
        await self._send(event)

    async def _send(self, event: dict) -> None:
        try:
            await self._emit(event)
        except Exception:  # noqa: BLE001 - reporting must never break the analysis
            log.exception("event emit failed")


class _ReportingTracker:
    """Delegates to the SDK's ToolUsageTracker and reports each change."""

    def __init__(self, inner, report: Callable[[dict], Awaitable[None]]):
        self._inner = inner
        self._report = report

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def add_tool_use(self, name, input_params, call_id=None):
        self._inner.add_tool_use(name, input_params, call_id=call_id)
        self._fire({"type": "tool_start", "id": call_id, "tool": _short(name), "server": _server(name),
                    "input": _compact_input(input_params)})

    def update_tool_result(self, success, summary, error=None, call_id=None):
        self._inner.update_tool_result(success, summary, error=error, call_id=call_id)
        self._fire({"type": "tool_end", "id": call_id, "ok": bool(success),
                    "detail": _readable(summary)[:DETAIL_CHARS]})

    def add_thinking(self, thinking):
        self._inner.add_thinking(thinking)
        if thinking and thinking.strip():
            self._fire({"type": "thinking", "text": thinking.strip()[:DETAIL_CHARS]})

    def _fire(self, event: dict) -> None:
        # Tracker methods are synchronous; the hooks and message loop that call
        # them run on the event loop, so schedule the report there.
        asyncio.get_running_loop().create_task(self._report(event))


class _ObservedClient:
    """Wraps ClaudeSDKClient so the base agent's message loop is observed, not replaced."""

    def __init__(self, inner, observer: Callable[[Any], Awaitable[None]]):
        self._inner = inner
        self._observer = observer

    def __getattr__(self, name):
        return getattr(self._inner, name)

    async def receive_response(self):
        async for message in self._inner.receive_response():
            await self._observer(message)
            yield message


def _short(tool: str) -> str:
    return tool.split("__")[-1]


def _server(tool: str) -> str:
    parts = tool.split("__")
    return parts[1] if len(parts) == 3 else "claude"


def _compact_input(params: Any) -> dict:
    if not isinstance(params, dict):
        return {}
    out = {}
    for k, v in params.items():
        text = v if isinstance(v, str) else json.dumps(v, default=str)
        out[k] = text if len(text) <= INPUT_CHARS else text[:INPUT_CHARS] + f"… ({len(text):,} chars)"
    return out


def _readable(summary: Any) -> str:
    """Tool output as text; MCP results arrive as a list of content blocks holding JSON."""
    text = summary if isinstance(summary, str) else json.dumps(summary, default=str)
    for parse in (json.loads, _literal):
        try:
            value = parse(text)
        except Exception:  # noqa: BLE001
            continue
        if isinstance(value, list) and value and isinstance(value[0], dict) and "text" in value[0]:
            value = value[0]["text"]
            try:
                value = json.loads(value)
            except Exception:  # noqa: BLE001
                return str(value)
        return json.dumps(value, indent=2, default=str) if isinstance(value, (dict, list)) else str(value)
    return text


def _literal(text: str):
    import ast
    return ast.literal_eval(text)


def _is_narration(text: str) -> bool:
    t = (text or "").strip()
    return bool(t) and not t.startswith(("{", "```", "[")) and '"claims"' not in t
