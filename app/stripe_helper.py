import asyncio
import logging
from decimal import Decimal, ROUND_HALF_UP

import stripe

from .config import STRIPE_CURRENCY, STRIPE_SECRET_KEY, STRIPE_TEST_PAYMENT_METHOD

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("stripe_helper")

if STRIPE_SECRET_KEY:
    stripe.api_key = STRIPE_SECRET_KEY
else:
    logger.warning("No STRIPE_SECRET_KEY found. Payments will run in MOCK/TEST mode locally.")


def _amount_to_cents(amount: float) -> int:
    cents = int((Decimal(str(amount)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    if cents <= 0:
        raise ValueError("Stripe amount must be positive")
    return cents


async def process_stripe_charge(trade_id: int, buyer_id: str, seller_id: str, amount: float) -> str:
    """
    Simulates or executes a Stripe test payment.
    Attempts Stripe MPP or standard PaymentIntent. Runs asynchronously to prevent blocking.
    """
    if not STRIPE_SECRET_KEY:
        # Simulate API latency
        await asyncio.sleep(0.5)
        mock_id = f"pi_mock_{hash(str(trade_id) + buyer_id + seller_id) % 10000000:08d}"
        logger.info(f"Mock Payment success for trade #{trade_id}: Charge of ${amount:.2f} processed. ID: {mock_id}")
        return mock_id

    try:
        # Run synchronous stripe SDK calls in an async thread pool
        loop = asyncio.get_running_loop()

        # We will attempt standard PaymentIntent as a safe default for Stripe Test Mode
        amount_cents = _amount_to_cents(amount)

        payment_intent = await loop.run_in_executor(
            None,
            lambda: stripe.PaymentIntent.create(
                amount=amount_cents,
                currency=STRIPE_CURRENCY,
                payment_method=STRIPE_TEST_PAYMENT_METHOD,
                confirm=True,
                automatic_payment_methods={"enabled": True, "allow_redirects": "never"},
                metadata={"trade_id": str(trade_id), "buyer_id": buyer_id, "seller_id": seller_id},
                idempotency_key=f"stripe_payment_trade_{trade_id}",
            ),
        )
        logger.info(f"Stripe Payment success for trade #{trade_id}. ID: {payment_intent.id}")
        return payment_intent.id

    except Exception as e:
        logger.exception(f"Stripe Payment failed for trade #{trade_id}")
        raise e


async def process_stripe_refund(trade_id: int, stripe_payment_id: str, amount: float) -> str:
    """
    Simulates or executes a Stripe refund on a failed transaction (e.g. scam verification).
    """
    if not STRIPE_SECRET_KEY or stripe_payment_id.startswith("pi_mock") or stripe_payment_id.startswith("pi_err_fallback"):
        await asyncio.sleep(0.5)
        mock_refund_id = f"re_mock_{hash(stripe_payment_id) % 10000000:08d}"
        logger.info(f"Mock Refund success for trade #{trade_id}. ID: {mock_refund_id}")
        return mock_refund_id

    try:
        loop = asyncio.get_running_loop()

        amount_cents = _amount_to_cents(amount)

        # Call Stripe Refund API
        refund = await loop.run_in_executor(
            None,
            lambda: stripe.Refund.create(
                payment_intent=stripe_payment_id,
                amount=amount_cents,
                idempotency_key=f"stripe_refund_trade_{trade_id}",
            ),
        )
        logger.info(f"Stripe Refund success for trade #{trade_id}. ID: {refund.id}")
        return refund.id

    except Exception as e:
        logger.exception(f"Stripe Refund failed for trade #{trade_id}")
        raise e

