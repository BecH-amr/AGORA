import logging

from .config import (
    AGORA_SELF_URL,
    MPP_CURRENCY,
    MPP_ENABLED,
    MPP_RECIPIENT,
    MPP_SECRET_KEY,
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("mpp_helper")

_mpp = None  # server object (verifies charges)


def _init():
    """Lazy-init the MPP server object. Returns it or None on any failure."""
    global _mpp
    if not (MPP_ENABLED and MPP_SECRET_KEY):
        return None
    try:
        from mpp.methods.tempo import TESTNET_CHAIN_ID, ChargeIntent, tempo
        from mpp.server import Mpp

        if _mpp is None:
            _mpp = Mpp.create(
                method=tempo(
                    chain_id=TESTNET_CHAIN_ID,
                    currency=MPP_CURRENCY,
                    intents={"charge": ChargeIntent()},
                    recipient=MPP_RECIPIENT,
                ),
                secret_key=MPP_SECRET_KEY,
            )
        return _mpp
    except Exception as e:
        logger.error(f"MPP init failed (continuing without MPP): {e}")
        return None


def get_server():
    return _init()


async def charge_for_settlement(trade_id: int, amount: float) -> None:
    """Best-effort: run the internal MPP client against our own protected resource so a real
    Tempo-testnet 402 -> Challenge -> Credential -> Receipt loop completes for this settled trade.
    NEVER raises. The SERVER route records the receipt (see Part B); this just triggers the flow.
    """
    if not MPP_ENABLED:
        return
    try:
        from mpp.client import Client
        from mpp.methods.tempo import TESTNET_CHAIN_ID, ChargeIntent, TempoAccount, tempo

        base = AGORA_SELF_URL
        account = TempoAccount.from_env()
        async with Client(
            methods=[tempo(account=account, chain_id=TESTNET_CHAIN_ID, intents={"charge": ChargeIntent()})]
        ) as client:
            resp = await client.get(f"{base}/mpp/resource/{trade_id}")
            logger.info(f"MPP settle for trade #{trade_id} -> {getattr(resp, 'status_code', '?')}")
    except Exception as e:
        logger.error(f"MPP charge failed for trade #{trade_id} (continuing): {e}")
