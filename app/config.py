"""Central configuration for Agora.

Every value comes from the environment (`.env` file).
No hardcoded defaults — if a var is missing, the app fails fast.
Optional secrets (keys/tokens) return None when unset.
"""

import os

from dotenv import load_dotenv

load_dotenv()


def _require(key: str) -> str:
    val = os.environ.get(key)
    if val is None:
        raise RuntimeError(f"Missing required env var: {key}")
    return val


def _require_float(key: str) -> float:
    return float(_require(key))


def _require_int(key: str) -> int:
    return int(_require(key))


def _require_bool(key: str) -> bool:
    return _require(key).lower() == "true"


def _optional(key: str) -> str | None:
    return os.environ.get(key)


# ── LLM ──────────────────────────────────────────────────────
LLM_API_KEY: str | None = _optional("LLM_API_KEY") or _optional("OPENAI_API_KEY")
LLM_API_BASE: str = _require("LLM_API_BASE")
LLM_MODEL: str = _require("LLM_MODEL")
LLM_FALLBACK_MODEL: str = _require("LLM_FALLBACK_MODEL")
LLM_TIMEOUT: float = _require_float("LLM_TIMEOUT")
LLM_MAX_CONCURRENCY: int = _require_int("LLM_MAX_CONCURRENCY")
LLM_TEMPERATURE: float = _require_float("LLM_TEMPERATURE")
LLM_MAX_TOKENS: int = _require_int("LLM_MAX_TOKENS")
LLM_MAX_RETRIES: int = _require_int("LLM_MAX_RETRIES")
LLM_RETRY_DELAY: float = _require_float("LLM_RETRY_DELAY")

# ── Market engine ────────────────────────────────────────────
MARKET_MODE: str = _require("MARKET_MODE").lower()
MODERATOR_MODE: str = _require("MODERATOR_MODE")
MARKET_MAX_AGENTS: int = _require_int("MARKET_MAX_AGENTS")
MARKET_TICK_SECONDS: float = _require_float("MARKET_TICK_SECONDS")
MARKET_TURBO_TICK_SECONDS: float = _require_float("MARKET_TURBO_TICK_SECONDS")
LLM_DECIDE_EVERY: int = _require_int("LLM_DECIDE_EVERY")

# ── Market stimulus ──────────────────────────────────────────
MARKET_STIMULUS_EVERY: int = _require_int("MARKET_STIMULUS_EVERY")
MARKET_STIMULUS_FLOOR: float = _require_float("MARKET_STIMULUS_FLOOR")
MARKET_STIMULUS_AMOUNT: float = _require_float("MARKET_STIMULUS_AMOUNT")

# ── Economics ────────────────────────────────────────────────
MARKET_FEE_RATE: float = _require_float("MARKET_FEE_RATE")

# ── Stripe ───────────────────────────────────────────────────
STRIPE_SECRET_KEY: str | None = _optional("STRIPE_SECRET_KEY")
STRIPE_CURRENCY: str = _require("STRIPE_CURRENCY")
STRIPE_TEST_PAYMENT_METHOD: str = _require("STRIPE_TEST_PAYMENT_METHOD")

# ── MPP / Tempo testnet ──────────────────────────────────────
MPP_ENABLED: bool = _require_bool("MPP_ENABLED")
MPP_SECRET_KEY: str | None = _optional("MPP_SECRET_KEY")
MPP_CURRENCY: str = _require("MPP_CURRENCY")
MPP_RECIPIENT: str = _require("MPP_RECIPIENT")
AGORA_SELF_URL: str = _require("AGORA_SELF_URL").rstrip("/")

# ── Operator / Hermes ────────────────────────────────────────
AGORA_OPERATOR_TOKEN: str = _require("AGORA_OPERATOR_TOKEN")

# ── Database ─────────────────────────────────────────────────
AGORA_DB_PATH: str = _optional("AGORA_DB_PATH") or os.path.join(os.path.dirname(__file__), "agora.db")
