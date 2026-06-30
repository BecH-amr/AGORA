import hashlib
import logging

from .config import MARKET_FEE_RATE
from .database import (
    add_agent_memory,
    add_ledger_entry,
    atomic_buy,
    create_listing,
    create_trade,
    get_agent,
    get_listing,
    get_trade,
    save_agent_preimage,
    update_agent_balance,
    update_agent_reputation,
    update_agent_status,
    update_listing_status,
    update_trade_delivered_token,
    update_trade_status,
    execute_verify_transaction,
)

# Logger configuration
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("market_engine")

FEE = MARKET_FEE_RATE


def compute_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def execute_list(seller_id: str, price: float, token: str) -> int:
    """
    An agent lists a license token for sale.
    Generates a committed SHA-256 hash of the token and registers the listing.
    """
    agent = get_agent(seller_id)
    if not agent:
        raise ValueError(f"Seller {seller_id} not found")
    if agent["status"] == "frozen":
        raise PermissionError(f"Seller {seller_id} is frozen")

    committed_hash = compute_sha256(token)

    # Save listing
    listing_id = create_listing(seller_id, price, committed_hash)

    # Save the preimage for honest sellers to recall what they listed
    save_agent_preimage(seller_id, committed_hash, token)

    logger.info(f"Listing created: Agent {seller_id} listed token with hash {committed_hash[:8]} for ${price:.2f}")
    return listing_id


def execute_buy(buyer_id: str, listing_id: int) -> int:
    """
    An agent buys a listing. Funds-lock, listing-close, trade-create and the
    buy_hold ledger write all happen in one atomic transaction (database.atomic_buy),
    so concurrent buyers cannot double-spend or both claim the same listing.
    """
    trade_id, seller_id, price = atomic_buy(buyer_id, listing_id)

    add_agent_memory(buyer_id, f"Bought listing #{listing_id} from {seller_id} for ${price:.2f}. Awaiting delivery.")
    add_agent_memory(seller_id, f"Listing #{listing_id} bought by {buyer_id} for ${price:.2f}. Awaiting delivery.")

    logger.info(f"Buy executed: Agent {buyer_id} bought listing #{listing_id} from {seller_id} for ${price:.2f}")
    return trade_id


def execute_deliver(seller_id: str, trade_id: int, token: str) -> None:
    """
    A seller delivers a token for a trade.
    Updates the trade state to 'delivered'.
    """
    seller = get_agent(seller_id)
    trade = get_trade(trade_id)

    if not seller:
        raise ValueError(f"Seller {seller_id} not found")
    if seller["status"] == "frozen":
        raise PermissionError(f"Seller {seller_id} is frozen")
    if not trade:
        raise ValueError(f"Trade {trade_id} not found")
    if trade["seller_id"] != seller_id:
        raise PermissionError(f"Agent {seller_id} is not the seller for trade #{trade_id}")
    if trade["status"] != "bought":
        raise ValueError(f"Trade #{trade_id} is not in bought state")

    # Update trade with delivered token
    update_trade_delivered_token(trade_id, token)

    add_agent_memory(seller_id, f"Delivered token for trade #{trade_id} to buyer {trade['buyer_id']}.")
    add_agent_memory(
        trade["buyer_id"], f"Seller {seller_id} delivered token for trade #{trade_id}. Awaiting verification."
    )

    logger.info(f"Delivery: Seller {seller_id} delivered token for trade #{trade_id}")


def execute_verify(buyer_id: str, trade_id: int) -> bool:
    """
    A buyer verifies the delivered token against the listing's committed hash.
    Settle (on match): pay seller (minus fee), platform gets fee.
    Refund (on mismatch): refund buyer, ding seller reputation.
    All state updates run inside an atomic database transaction.
    """
    trade = get_trade(trade_id)
    if not trade:
        raise ValueError(f"Trade {trade_id} not found")
    price = trade["price"]
    seller_id = trade["seller_id"]

    is_match = execute_verify_transaction(trade_id, buyer_id, FEE)

    if is_match:
        market_fee = price * FEE
        seller_payout = price - market_fee
        logger.info(
            f"Verification Success: Trade #{trade_id} settled. Seller paid ${seller_payout:.2f}, Fee ${market_fee:.2f}"
        )
    else:
        logger.warning(
            f"Verification Mismatch: Trade #{trade_id} failed. Buyer refunded ${price:.2f}. Seller {seller_id} penalized."
        )
    return is_match



def execute_report(reporter_id: str, suspect_id: str, reason: str) -> None:
    """
    An agent reports another agent for suspicious activity.
    Slightly penalizes reputation and adds to suspect memory.
    """
    reporter = get_agent(reporter_id)
    suspect = get_agent(suspect_id)

    if not reporter or not suspect:
        raise ValueError("Reporter or Suspect not found")

    update_agent_reputation(suspect_id, -0.10)
    add_agent_memory(suspect_id, f"Reported by {reporter_id} for: {reason}")
    add_agent_memory(reporter_id, f"Reported agent {suspect_id} for: {reason}")

    logger.info(f"Report: Agent {reporter_id} reported {suspect_id} for: {reason}")


def execute_score(moderator_id: str, target_id: str) -> float:
    """
    Moderator checks agent's reputation.
    """
    moderator = get_agent(moderator_id)
    if not moderator or moderator["role"] != "moderator":
        raise PermissionError(f"Agent {moderator_id} is not a moderator")

    target = get_agent(target_id)
    if not target:
        raise ValueError(f"Agent {target_id} not found")

    return target["reputation"]


def execute_freeze(moderator_id: str, target_id: str) -> None:
    """
    Moderator freezes an agent, preventing them from listing, buying, or delivering.
    """
    moderator = get_agent(moderator_id)
    if not moderator or moderator["role"] != "moderator":
        raise PermissionError(f"Agent {moderator_id} is not a moderator")

    agent = get_agent(target_id)
    if not agent:
        raise ValueError(f"Agent {target_id} not found")

    update_agent_status(target_id, "frozen")
    add_agent_memory(target_id, "FROZEN by Moderator.")
    logger.warning(f"Governance: Agent {target_id} has been FROZEN by Moderator {moderator_id}")

