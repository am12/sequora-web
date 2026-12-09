"""Queue, execute and stream analyses.

Each accepted request becomes a run: its hold is reserved, it waits for one of
``max_concurrent_runs`` slots, then ``DemoAgent`` runs in a folder of its own.
Every event is appended to the database (so a page reload or a second tab can
replay it) and published to live listeners. When the run ends, the hold is
released and the actual cost is charged.
"""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

from . import billing
from .agent import DemoAgent
from .config import Config, Model
from .db import Store, utc_day_start
from .policy import ToolPolicy
from .relay import Relay
from .sequences import ParsedSequence, title_for

log = logging.getLogger("sequora.runner")

TERMINAL = ("done", "failed", "cancelled", "interrupted")


class RunRejected(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


@dataclass
class _Live:
    seq: int = 0
    events: list = field(default_factory=list)
    changed: asyncio.Condition = field(default_factory=asyncio.Condition)
    finished: bool = False
    task: asyncio.Task | None = None
    agent: DemoAgent | None = None
    est_saved_at: float = 0.0


class RunManager:
    def __init__(self, cfg: Config, store: Store, relay: Relay):
        self.cfg = cfg
        self.store = store
        self.relay = relay
        self.policy = ToolPolicy(cfg.blocked_tools)
        self.slots = asyncio.Semaphore(cfg.max_concurrent_runs)
        self.waiting: deque[str] = deque()
        self.live: dict[str, _Live] = {}
        self.runs_dir = cfg.data_dir / "runs"
        self.claude_config_dir = cfg.data_dir / "claude-config"
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self.claude_config_dir.mkdir(parents=True, exist_ok=True)

    # ── submission ───────────────────────────────────────────────────────

    async def submit(self, user, parsed: ParsedSequence, question: str) -> str:
        cfg = self.cfg
        model = cfg.model
        if len(self.waiting) >= cfg.max_queued_runs:
            raise RunRejected("Sequora is busy right now. Please try again in a few minutes.", 503)
        if cfg.daily_global_usd > 0:
            spent_today = await self.store.call(self.store.global_spend_since, utc_day_start())
            if spent_today + model.max_run_usd > cfg.daily_global_usd:
                raise RunRejected("Today's demo capacity has been reached. Please come back tomorrow.", 503)
        if cfg.total_global_usd > 0:
            # The overall allocation is private: the message gives no figures.
            spent_total = await self.store.call(self.store.global_spend_total)
            if spent_total + model.max_run_usd > cfg.total_global_usd:
                raise RunRejected("The Sequora demo is not accepting new analyses right now. "
                                  "Thank you for your interest.", 503)

        available = billing.remaining(cfg, user)
        if available < cfg.min_balance_usd:
            raise RunRejected(
                f"Your demo balance (${available:.2f}) is below the ${cfg.min_balance_usd:.2f} needed to start a run.", 402)

        run_id = uuid.uuid4().hex[:16]
        hold = billing.hold_for(model, available)
        row = {
            "id": run_id, "user_id": user["id"], "created_at": time.time(), "status": "queued",
            "model": model.id, "seq_type": parsed.kind, "seq_length": len(parsed.sequence),
            "sequence": parsed.sequence, "question": question, "title": title_for(parsed, question),
            "hold_usd": hold,
        }
        outcome = await self.store.call(self.store.create_run, row, cfg.per_user_usd)
        if outcome == "busy":
            raise RunRejected("You already have an analysis running. Wait for it to finish or cancel it.", 409)
        if outcome == "funds":
            raise RunRejected("Your demo balance is too low to start another run.", 402)

        live = self.live[run_id] = _Live()
        self.waiting.append(run_id)
        await self._emit(run_id, {"type": "queued", "position": len(self.waiting), "hold_usd": hold,
                                  "model": model.id})
        live.task = asyncio.create_task(self._execute(run_id, user["id"], parsed, question, model, hold))
        return run_id

    async def cancel(self, run_id: str) -> bool:
        live = self.live.get(run_id)
        if not live or live.finished or not live.task:
            return False
        live.task.cancel()
        return True

    # ── execution ────────────────────────────────────────────────────────

    async def _execute(self, run_id: str, user_id: int, parsed: ParsedSequence, question: str, model: Model, hold: float):
        live = self.live[run_id]
        status, error, result_json = "failed", None, None
        run_dir = self.runs_dir / run_id
        agent: DemoAgent | None = None
        token: str | None = None
        try:
            async with self.slots:
                self.waiting.remove(run_id)
                await self._announce_positions()
                run_dir.mkdir(parents=True, exist_ok=True)
                token = self.relay.grant(run_id, f"u{user_id}", hold, ttl_s=self.cfg.run_timeout_s + 120)
                await self.store.call(self.store.update_run, run_id, status="running", started_at=time.time())
                await self._emit(run_id, {"type": "status", "phase": "starting"})

                agent = DemoAgent(self.cfg, model, self.policy, run_dir, hold,
                                  emit=lambda e: self._emit(run_id, e),
                                  claude_config_dir=self.claude_config_dir,
                                  relay_url=self.relay.base_url, run_token=token)
                self.relay.grants[token].meter = agent.meter
                live.agent = agent
                async with agent:
                    result = await asyncio.wait_for(
                        agent.analyze_sequence_async(parsed.sequence, question or None),
                        timeout=self.cfg.run_timeout_s,
                    )
                result_json = result.to_json()
                result_json.pop("tool_calls", None)  # already streamed as events
                if agent.stopped_for_budget:
                    status, error = "done", "Stopped at this run's spending limit; results may be partial."
                elif not result.claims and _declined(agent):
                    status, error = "failed", _declined(agent)
                else:
                    status = "done"
        except asyncio.CancelledError:
            status, error = "cancelled", "Cancelled."
        except asyncio.TimeoutError:
            status, error = "failed", f"Stopped after {self.cfg.run_timeout_s // 60} minutes."
        except Exception as exc:  # noqa: BLE001
            log.exception("run %s failed", run_id)
            status, error = "failed", _friendly(exc)
        finally:
            if token:
                self.relay.revoke(token)
            if run_id in self.waiting:
                self.waiting.remove(run_id)
            charge = _charge(agent)
            n_tools = len(agent._tracker.tool_calls) if agent and agent._tracker else 0
            try:
                await self.store.call(
                    self.store.settle_run, run_id, status, charge,
                    error=error, n_tools=n_tools, est_cost_usd=round(agent.meter.total, 6) if agent else 0.0,
                    result_json=json.dumps(result_json) if result_json else None,
                )
                await self._emit(run_id, {"type": "end", "status": status, "error": error,
                                          "cost_usd": round(charge, 4), "result": result_json})
            except Exception:  # noqa: BLE001 - listeners must still be released below
                log.exception("settling run %s failed", run_id)
            async with live.changed:
                live.finished = True
                live.changed.notify_all()
            live.agent = None
            shutil.rmtree(run_dir, ignore_errors=True)
            # Claude Code keeps its own transcript per working folder; the run's
            # events are already stored, so drop it with the folder.
            for transcript in (self.claude_config_dir / "projects").glob(f"*{run_id}"):
                shutil.rmtree(transcript, ignore_errors=True)
            asyncio.get_running_loop().call_later(600, self.live.pop, run_id, None)

    async def _announce_positions(self) -> None:
        for i, rid in enumerate(list(self.waiting), start=1):
            await self._emit(rid, {"type": "queued", "position": i})

    # ── events ───────────────────────────────────────────────────────────

    async def _emit(self, run_id: str, event: dict) -> None:
        live = self.live.get(run_id)
        if live is None:
            return
        async with live.changed:
            live.seq += 1
            event = {**event, "seq": live.seq, "t": round(time.time(), 3)}
            live.events.append(event)
            live.changed.notify_all()
        await self.store.call(self.store.add_event, run_id, event["seq"], event)
        if event["type"] == "cost" and time.time() - live.est_saved_at > 5:
            live.est_saved_at = time.time()
            await self.store.call(self.store.update_run, run_id, est_cost_usd=event["usd"])

    async def stream(self, run_id: str, after: int):
        """Yield events after ``after``: stored ones first, then live ones until the run ends."""
        live = self.live.get(run_id)
        if live is None:
            for seq, event in await self.store.call(self.store.events, run_id, after):
                yield event
            return
        while True:
            async with live.changed:
                pending = [e for e in live.events if e["seq"] > after]
                if not pending and not live.finished:
                    try:
                        await asyncio.wait_for(live.changed.wait(), timeout=15)
                    except asyncio.TimeoutError:
                        yield None  # heartbeat
                        continue
                    pending = [e for e in live.events if e["seq"] > after]
            for event in pending:
                after = event["seq"]
                yield event
            if live.finished and not [e for e in live.events if e["seq"] > after]:
                return

    def queue_state(self) -> dict:
        return {"running": self.cfg.max_concurrent_runs - self.slots._value, "waiting": len(self.waiting),
                "slots": self.cfg.max_concurrent_runs}


def _charge(agent: DemoAgent | None) -> float:
    if agent is None:
        return 0.0
    reported = agent.result_message.total_cost_usd if agent.result_message else None
    return max(float(reported or 0.0), agent.meter.total)


def _declined(agent: DemoAgent) -> str | None:
    msg = agent.result_message
    if msg is None:
        return None
    reason = (getattr(msg, "stop_reason", None) or "") + " " + (getattr(msg, "terminal_reason", None) or "")
    if "refusal" in reason:
        return "Sequora declined this request. Try rephrasing the question."
    if getattr(msg, "is_error", False):
        return "The analysis ended early: " + (getattr(msg, "subtype", "") or "error").replace("_", " ") + "."
    return None


def _friendly(exc: Exception) -> str:
    text = str(exc)
    if "credit balance" in text.lower() or "rate_limit" in text.lower() or "overloaded" in text.lower():
        return "The model service is busy right now. Please try again shortly."
    return "The analysis could not be completed. Please try again."
