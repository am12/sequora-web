"""What a run may spend, and what it did spend.

Three layers keep a run inside its hold (the amount reserved from the user's
balance before it starts):

1. The Claude Code CLI gets ``--max-budget-usd`` at ``CLI_SHARE`` of the hold
   and ends the run when its own accounting passes that.
2. ``CostMeter`` prices every model response as it streams in. When its
   estimate reaches ``WATCHDOG_SHARE`` of the hold, the run is interrupted.
3. The charge is the larger of the CLI's total and the meter's estimate, so an
   undercount in either never reaches the ledger.

The gap between the two shares and the hold absorbs the one response that can
still be in flight when a limit trips.
"""

from __future__ import annotations

from .config import Config, Model

CLI_SHARE = 0.80
WATCHDOG_SHARE = 0.95


def remaining(cfg: Config, user) -> float:
    limit = user["limit_usd"] if user["limit_usd"] is not None else cfg.per_user_usd
    return max(0.0, float(limit) - float(user["spent_usd"]) - float(user["held_usd"]))


def balance(cfg: Config, user) -> dict:
    limit = user["limit_usd"] if user["limit_usd"] is not None else cfg.per_user_usd
    return {
        "limit_usd": round(float(limit), 2),
        "spent_usd": round(float(user["spent_usd"]), 4),
        "held_usd": round(float(user["held_usd"]), 4),
        "remaining_usd": round(remaining(cfg, user), 4),
    }


def hold_for(model: Model, available: float) -> float:
    return round(min(model.max_run_usd, available), 4)


class CostMeter:
    """Prices streamed responses from their token usage.

    The CLI reports usage once per content block, repeating the same message id,
    so each message is counted once at the largest values seen for it.
    """

    def __init__(self, models: dict[str, Model], fallback: Model):
        self._models = models
        self._fallback = fallback
        self._messages: dict[str, tuple[Model, dict]] = {}

    def observe(self, message_id: str | None, model_id: str | None, usage: dict | None) -> float:
        if not usage:
            return self.total
        key = message_id or f"anon-{len(self._messages)}"
        model = self._price_model(model_id)
        prev = self._messages.get(key, (model, {}))[1]
        merged = dict(prev)
        for field in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"):
            merged[field] = max(int(prev.get(field) or 0), int(usage.get(field) or 0))
        detail = usage.get("cache_creation") or {}
        merged["cache_1h"] = max(int(prev.get("cache_1h") or 0), int(detail.get("ephemeral_1h_input_tokens") or 0))
        self._messages[key] = (model, merged)
        return self.total

    @property
    def total(self) -> float:
        return sum(_price(model, u) for model, u in self._messages.values())

    def _price_model(self, model_id: str | None) -> Model:
        if model_id and model_id in self._models:
            return self._models[model_id]
        if model_id:
            for known_id, model in self._models.items():
                if model_id.startswith(known_id):
                    return model
        # Unknown model id (e.g. a fallback): price at the most expensive configured rate.
        return max(self._models.values(), key=lambda m: m.output, default=self._fallback)


def _price(model: Model, u: dict) -> float:
    writes = u.get("cache_creation_input_tokens", 0)
    writes_1h = min(u.get("cache_1h", 0), writes)
    return (
        u.get("input_tokens", 0) * model.input
        + u.get("output_tokens", 0) * model.output
        + u.get("cache_read_input_tokens", 0) * model.cache_read
        + (writes - writes_1h) * model.cache_write
        + writes_1h * model.input * 2
    ) / 1_000_000
