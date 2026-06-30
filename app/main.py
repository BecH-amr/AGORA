import asyncio
import json
import logging
import os
import random
import re
from collections import deque
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import database as db
from . import market, mpp_helper, stripe_helper
from .config import (
    AGORA_OPERATOR_TOKEN,
    LLM_DECIDE_EVERY,
    LLM_MODEL,
    MARKET_MAX_AGENTS,
    MARKET_MODE,
    MARKET_STIMULUS_AMOUNT,
    MARKET_STIMULUS_EVERY,
    MARKET_STIMULUS_FLOOR,
    MARKET_TICK_SECONDS,
    MARKET_TURBO_TICK_SECONDS,
    MODERATOR_MODE,
)
from .llm_client import LLMClient

# Setup logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("agora_server")

# Extracted duplicated literals
AGENT_NOT_FOUND = "Agent not found"
UNAUTHORIZED_TOKEN = "Unauthorized operator token"
HERMES_OPERATOR = "Hermes Operator"

OperatorToken = str | None

_background_tasks: set = set()


def _on_background_task_done(task: asyncio.Task) -> None:
    _background_tasks.discard(task)
    if not task.cancelled() and task.exception() is not None:
        logger.error("Background task failed: %s", task.exception(), exc_info=task.exception())


def _spawn(coro):
    """Create a fire-and-forget task with a strong ref to prevent GC."""
    task = asyncio.create_task(coro)
    _background_tasks.add(task)
    task.add_done_callback(_on_background_task_done)
    return task


def _on_tick_task_done(task: asyncio.Task) -> None:
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.critical("Market tick task exited unexpectedly: %s", exc, exc_info=exc)


def _reconcile_stuck_trades() -> None:
    """Re-queue Stripe charges for 'bought' trades that never recorded one
    (e.g. a crash between the buy and its async charge)."""
    for trade in db.get_trades(limit=500):
        if trade["status"] == "bought" and db.get_ledger_stripe_id(trade["id"], "buy_hold") is None:
            _spawn(run_stripe_payment_async(
                trade["id"], trade["buyer_id"], trade["seller_id"], trade["price"]))


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Start the market engine background loop; hold a ref so it isn't GC'd.
    app.state.tick_task = asyncio.create_task(market_tick())
    app.state.tick_task.add_done_callback(_on_tick_task_done)
    _reconcile_stuck_trades()
    logger.info("Market engine background loop started.")
    yield
    global is_running
    is_running = False


app = FastAPI(title="Agora - Autonomous Agent Economy", lifespan=lifespan)

# Enable CORS for local development
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Initialize database
db.init_db()

# LLM Client initialization
llm = LLMClient()


# Active WebSocket connections
class ConnectionManager:
    def __init__(self):
        self.active_connections: list[WebSocket] = []
        self.history = deque(maxlen=150)

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        self.active_connections.append(websocket)

    def disconnect(self, websocket: WebSocket):
        self.active_connections.remove(websocket)

    async def broadcast(self, message: dict[str, Any]):
        # Keep a rolling event log for reload persistence (exclude command logs).
        if message.get("type") != "command_log":
            self.history.append(message)

        payload = json.dumps(message)
        dead = []
        for connection in self.active_connections:
            try:
                await connection.send_text(payload)
            except Exception:
                dead.append(connection)
        # Prune sockets that failed so the list doesn't grow unbounded.
        for connection in dead:
            if connection in self.active_connections:
                self.active_connections.remove(connection)


manager = ConnectionManager()


def get_action_broadcast_payload(
    agent_id: str,
    action: str,
    category: str,
    detail: str,
    trade_id: int | None = None,
    buyer: str | None = None,
    seller: str | None = None,
) -> dict[str, Any]:
    agent = db.get_agent(agent_id)
    payload = {
        "type": "action",
        "agent_id": agent_id,
        "display_name": display_name_of(agent, agent_id),
        "action": action,
        "category": category,
        "detail": detail,
        "trade_id": trade_id,
        "buyer": buyer,
        "seller": seller,
    }
    if agent:
        payload.update(
            {
                "role": agent["role"],
                "color": agent.get("color"),
                "reputation": agent["reputation"],
                "balance": agent["wallet_balance"],
            }
        )
    return payload


async def broadcast_action(
    agent_id: str,
    action: str,
    category: str,
    detail: str,
    trade_id: int | None = None,
    buyer: str | None = None,
    seller: str | None = None,
):
    payload = get_action_broadcast_payload(
        agent_id, action, category, detail, trade_id, buyer, seller)
    await manager.broadcast(payload)


# Background tick loop controller
is_running = True

# Demo turbo mode (toggled via /demo/turbo — accelerates the tick loop for stage demos)
turbo_mode = False

# Market run/stop switch (toggled via /demo/market). When False the tick loop stays
# alive but makes no agent decisions — pauses the swarm (and halts LLM spend in live
# mode) when no one is watching the demo.
market_active = True


# Schemas
class AgentCreate(BaseModel):
    display_name: str
    persona: str
    role: str
    starting_balance: float
    color: str | None = None


class UserCommand(BaseModel):
    agent_id: str
    command: str


# Helper to generate random preimages
def generate_token_preimage() -> str:
    chars = "abcdefghijklmnopqrstuvwxyz0123456789"
    return "license_" + "".join(random.choices(chars, k=8))


def display_name_of(agent: dict[str, Any] | None, fallback: str) -> str:
    """Resolve an agent's display name, falling back to its id when missing."""
    if agent and agent.get("display_name"):
        return agent["display_name"]
    return fallback


def market_max_agents() -> int:
    return MARKET_MAX_AGENTS


# Async worker helper for Stripe payments in background
async def run_stripe_payment_async(trade_id: int, buyer_id: str, seller_id: str, price: float):
    try:
        # Stripe call in background
        stripe_id = await stripe_helper.process_stripe_charge(trade_id, buyer_id, seller_id, price)
        # Record payment ID in ledger (update existing ledger entry for buy_hold or settle)
        # SQLite is the source of truth, so we just log the transaction ID.
        db.set_ledger_stripe_id(trade_id, stripe_id, "buy_hold")
        await manager.broadcast(
            {
                "type": "stripe_payment",
                "category": "stripe",
                "trade_id": trade_id,
                "stripe_payment_id": stripe_id,
                "amount": price,
            }
        )
    except Exception as e:
        logger.error(f"Stripe background payment failed for trade #{trade_id}: {e}")
        # Transition trade to failed and refund the buyer atomically
        try:
            with db.cursor(commit=True) as cur:
                cur.execute("SELECT status, buyer_id, price, listing_id FROM trades WHERE id = ?", (trade_id,))
                trade_row = cur.fetchone()
                if trade_row and trade_row["status"] == "bought":
                    cur.execute("UPDATE trades SET status = 'failed' WHERE id = ?", (trade_id,))
                    cur.execute("UPDATE listings SET status = 'open' WHERE id = ?", (trade_row["listing_id"],))
                    cur.execute("UPDATE agents SET wallet_balance = wallet_balance + ? WHERE id = ?", (trade_row["price"], trade_row["buyer_id"]))
                    cur.execute("SELECT memory FROM agents WHERE id = ?", (trade_row["buyer_id"],))
                    agent_row = cur.fetchone()
                    if agent_row:
                        memory = json.loads(agent_row["memory"])
                        memory.append(f"Trade #{trade_id} payment failed in Stripe. Refunded ${trade_row['price']:.2f}.")
                        if len(memory) > 10:
                            memory = memory[-10:]
                        cur.execute("UPDATE agents SET memory = ? WHERE id = ?", (json.dumps(memory), trade_row["buyer_id"]))
        except Exception as db_err:
            logger.error(f"Failed to cancel trade #{trade_id} in database: {db_err}")

        await manager.broadcast(
            {
                "type": "command_log",
                "agent_id": buyer_id,
                "message": f"Stripe payment failed for trade #{trade_id}. Trade cancelled, buyer refunded.",
            }
        )


async def run_stripe_refund_async(trade_id: int, amount: float):
    # Lookup original payment intent ID
    stripe_payment_id = db.get_ledger_stripe_id(trade_id, "buy_hold")

    if stripe_payment_id:
        try:
            refund_id = await stripe_helper.process_stripe_refund(trade_id, stripe_payment_id, amount)
            db.set_ledger_stripe_id(trade_id, refund_id, "refund")
            await manager.broadcast(
                {
                    "type": "stripe_refund",
                    "category": "stripe",
                    "trade_id": trade_id,
                    "stripe_refund_id": refund_id,
                    "amount": amount,
                }
            )
        except Exception as e:
            logger.error(f"Stripe background refund failed for trade #{trade_id}: {e}")
            await manager.broadcast(
                {
                    "type": "command_log",
                    "message": f"WARNING: Stripe refund failed for trade #{trade_id}: {e}",
                }
            )


# Match the first ACTION(args) token (or a bare WAIT) anywhere in the model output.
_ACTION_RE = re.compile(
    r"(LIST|BUY|DELIVER|VERIFY|FREEZE)\s*\(\s*([^)]*)\)|(\bWAIT\b)",
    re.IGNORECASE,
)

# Literal arg names the model often echoes from the prompt menu (e.g. "LIST(price)")
# before stating its real decision. These are not valid arguments.
_ACTION_PLACEHOLDERS = {"price", "listing_id", "trade_id", "agent_id", "id", "args", "..."}


# Parse actions generated by LLM (tolerant to surrounding prose / markdown fences / JSON objects)
def parse_action(action_str: str) -> dict[str, Any] | None:
    if not action_str:
        return None
    text = action_str.strip().replace("`", "")  # drop code fences/backticks

    # 1. Try JSON parsing first (in case model outputs JSON format)
    try:
        json_match = re.search(r"\{.*\}", text, re.DOTALL)
        if json_match:
            data = json.loads(json_match.group(0))
            if isinstance(data, dict) and "action" in data:
                verb = str(data["action"]).upper()
                if verb == "WAIT":
                    return {"action": "WAIT"}
                elif verb == "LIST" and "price" in data:
                    return {"action": "LIST", "price": float(data["price"])}
                elif verb == "BUY" and "listing_id" in data:
                    return {"action": "BUY", "listing_id": int(data["listing_id"])}
                elif verb == "DELIVER" and "trade_id" in data:
                    return {"action": "DELIVER", "trade_id": int(data["trade_id"])}
                elif verb == "VERIFY" and "trade_id" in data:
                    return {"action": "VERIFY", "trade_id": int(data["trade_id"])}
                elif verb == "FREEZE" and "agent_id" in data:
                    return {"action": "FREEZE", "agent_id": str(data["agent_id"])}
    except Exception as e:
        logger.debug(f"JSON parsing attempt failed: {e}")

    # 2. Regex fallback (e.g. BUY(123)). Models frequently echo the prompt's literal
    # menu — "LIST(price) or WAIT" — before stating their real decision at the END of
    # the response. So scan ALL matches: skip placeholder/non-numeric args, and keep the
    # LAST concrete (non-WAIT) action found. Fall back to WAIT only if that's all there is.
    chosen: dict[str, Any] | None = None
    saw_wait = False
    for m in _ACTION_RE.finditer(text):
        if m.group(3):  # bare WAIT
            saw_wait = True
            continue
        verb = m.group(1).upper()
        arg = m.group(2).strip()
        if arg.lower() in _ACTION_PLACEHOLDERS:
            continue  # echoed prompt example, not a real decision
        try:
            if verb == "LIST":
                chosen = {"action": "LIST", "price": float(arg)}
            elif verb == "BUY":
                chosen = {"action": "BUY", "listing_id": int(arg)}
            elif verb == "DELIVER":
                chosen = {"action": "DELIVER", "trade_id": int(arg)}
            elif verb == "VERIFY":
                chosen = {"action": "VERIFY", "trade_id": int(arg)}
            elif verb == "FREEZE":
                chosen = {"action": "FREEZE", "agent_id": arg}
        except (ValueError, IndexError):
            # Non-numeric/garbage arg for this match — keep scanning for a valid one.
            logger.debug(f"Skipping unparseable action match '{m.group(0)}'")
            continue

    if chosen is not None:
        return chosen
    if saw_wait:
        return {"action": "WAIT"}
    logger.warning(f"No valid action found in response: '{action_str}'")
    return None


# Tick cadence.
# Deterministic market-makers run EVERY tick so the feed stays lively (no LLM cost).
# LLM agents decide only every LLM_DECIDE_EVERY ticks to respect the 40 RPM limit.
# Math: 6 LLM agents x (1 decision / 12s) = ~30 req/min < 40 RPM. Adjust if you add agents.
TICK_SECONDS = MARKET_TICK_SECONDS

# Tick cadence.
# Deterministic market-makers run EVERY tick so the feed stays lively (no LLM cost).
# LLM agents decide only every LLM_DECIDE_EVERY ticks to respect the 40 RPM limit.

# Market stimulus: periodically inject capital into low-balance buyers so the
# economy keeps circulating (money flows buyer->seller one-way; without this,
# buyers drain their wallets after ~10 trades and the market stalls).
STIMULUS_EVERY = MARKET_STIMULUS_EVERY
STIMULUS_FLOOR = MARKET_STIMULUS_FLOOR
STIMULUS_AMOUNT = MARKET_STIMULUS_AMOUNT


# Core Tick Loop for the Market
async def market_tick():
    tick_count = 0
    while is_running:
        try:
            tick_interval = MARKET_TURBO_TICK_SECONDS if turbo_mode else TICK_SECONDS
            await asyncio.sleep(tick_interval)
            if not market_active:
                continue  # market paused via /demo/market — keep looping, make no decisions
            tick_count += 1

            # Load active agents from database
            agents = db.get_agents()
            active_agents = [a for a in agents if a["status"] == "active"]

            if not active_agents:
                continue

            # All active agents are now LLM-driven / market-aware
            # Agent_User_Steerable is EXCLUDED — it acts only on user command
            trading_agents = [
                a for a in active_agents if a["id"] != "Agent_User_Steerable"]

            # Check moderator mode fallback to hermes (disable built-in autonomous moderator)
            moderator_mode = MODERATOR_MODE
            if moderator_mode == "hermes":
                trading_agents = [
                    a for a in trading_agents if a["id"] != "Agent_Moderator"]

            decide_every = 2 if turbo_mode else LLM_DECIDE_EVERY

            # Spread decisions organically across ticks using a stable offset
            eligible_agents = []
            for agent in trading_agents:
                offset = sum(ord(char) for char in agent["id"]) % decide_every
                if tick_count % decide_every == offset:
                    eligible_agents.append(agent)

            # Market stimulus: top up broke buyers so trading never stalls
            stim_every = 4 if turbo_mode else STIMULUS_EVERY
            if tick_count % stim_every == 0 and tick_count > 0:
                for agent in active_agents:
                    if agent["role"] == "buyer" and agent["wallet_balance"] < STIMULUS_FLOOR:
                        db.update_agent_balance(agent["id"], STIMULUS_AMOUNT)
                        name = display_name_of(agent, agent["id"])
                        await manager.broadcast(
                            {
                                "type": "action",
                                "category": "stimulus",
                                "agent_id": agent["id"],
                                "display_name": name,
                                "action": "STIMULUS",
                                "detail": f"Market stimulus injected: +${STIMULUS_AMOUNT:.2f} (new buyer capital)",
                            }
                        )

            if eligible_agents:
                tasks = [handle_llm_agent(agent) for agent in eligible_agents]
                # return_exceptions=True: one agent's failure (e.g. a TOCTOU where the
                # agent is frozen mid-decision) must not abort the gather and skip the
                # rest of this tick's agents. Log per-agent and keep the loop alive.
                results = await asyncio.gather(*tasks, return_exceptions=True)
                for agent, result in zip(eligible_agents, results):
                    if isinstance(result, Exception):
                        logger.warning(
                            "handle_llm_agent(%s) failed this tick: %s", agent["id"], result)

        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Error in market tick — continuing")


def execute_mock_policy(agent: dict[str, Any]) -> str:
    agent_id = agent["id"]
    role = agent["role"]

    with db.cursor() as cur:
        # 1. Moderator check
        if role == "moderator":
            # Query recent trades to find failed ones where the seller is not frozen
            cur.execute("""
                SELECT trades.seller_id, agents.reputation, agents.status
                FROM trades
                JOIN agents ON trades.seller_id = agents.id
                WHERE trades.status = 'failed' AND agents.status = 'active'
            """)
            failed_sellers = cur.fetchall()

            # Also query agents with low reputation
            cur.execute(
                "SELECT id FROM agents WHERE reputation < 0.5 AND status = 'active' AND id != 'Agent_Moderator'"
            )
            low_rep = cur.fetchall()

            candidates = [row[0] for row in failed_sellers] + [row[0]
                                                               for row in low_rep]
            if candidates:
                return f"FREEZE({candidates[0]})"
            return "WAIT"

        # 2. Verify check (Buyer)
        if role == "buyer":
            cur.execute(
                "SELECT id FROM trades WHERE buyer_id = ? AND status = 'delivered'", (agent_id,))
            delivered = cur.fetchone()
            if delivered:
                return f"VERIFY({delivered[0]})"

            # Try to buy (JOIN agents to inspect seller reputations)
            cur.execute("""
                SELECT listings.id, listings.price, listings.seller_id, agents.reputation
                FROM listings
                JOIN agents ON listings.seller_id = agents.id
                WHERE listings.status = 'open'
            """)
            open_list = cur.fetchall()

            # Filter listings (exclude self, budget constraints, and reputation < 0.4)
            affordable = [
                item
                for item in open_list
                if item[2] != agent_id and agent["wallet_balance"] >= item[1] and item[3] >= 0.4
            ]

            if affordable and random.random() < 0.7:
                weights = [max(0.05, item[3]) for item in affordable]
                target = random.choices(affordable, weights=weights, k=1)[0]
                return f"BUY({target[0]})"
            return "WAIT"

        # 3. Deliver/List check (Seller / Scammer)
        if role in ("seller", "scammer"):
            cur.execute(
                "SELECT id FROM trades WHERE seller_id = ? AND status = 'bought'", (agent_id,))
            bought = cur.fetchone()
            if bought:
                return f"DELIVER({bought[0]})"

            # Check if already listing
            cur.execute(
                "SELECT id FROM listings WHERE seller_id = ? AND status = 'open'", (agent_id,))
            has_list = cur.fetchone()

            if not has_list and random.random() < 0.7:
                price = round(random.uniform(10.0, 35.0), 2)
                return f"LIST({price})"
            return "WAIT"

        return "WAIT"


# Handle LLM agents logic
async def handle_llm_agent(agent: dict[str, Any]):
    agent_id = agent["id"]
    role = agent["role"]

    # Compile current market state into text prompt for LLM decision
    open_listings = db.get_listings()
    open_listings_formatted = []
    for listing in open_listings:
        if listing["seller_id"] != agent_id:
            seller = db.get_agent(listing["seller_id"])
            if seller:
                seller_rep = seller["reputation"]
                display_name = display_name_of(seller, listing["seller_id"])
                warning_symbol = " ⚠" if seller_rep < 0.5 else ""
                open_listings_formatted.append(
                    f"Listing ID: {listing['id']}, Seller: {display_name} (reputation {seller_rep:.2f}{warning_symbol}), Price: ${listing['price']:.2f}"
                )
    listings_text = "\n".join(open_listings_formatted)

    # Active transactions
    with db.cursor() as cur:
        # Trades where agent is buyer and waiting verification (status = delivered)
        cur.execute(
            "SELECT id, seller_id, price FROM trades WHERE buyer_id = ? AND status = 'delivered'", (agent_id,))
        delivered_buys = cur.fetchall()

        # Trades where agent is seller and waiting delivery (status = bought)
        cur.execute(
            "SELECT id, buyer_id, price FROM trades WHERE seller_id = ? AND status = 'bought'", (agent_id,))
        bought_sales = cur.fetchall()

        # Recent trades (for moderator inspection)
        cur.execute("""
            SELECT trades.id, buyer_id, seller_id, trades.status, reputation, agents.status as seller_status
            FROM trades
            JOIN agents ON trades.seller_id = agents.id
            ORDER BY trades.id DESC LIMIT 5
        """)
        recent_trades = cur.fetchall()

    # Construct user prompt based on role
    user_prompt = f"Your current wallet balance: ${agent['wallet_balance']:.2f}\n"
    user_prompt += f"Your current reputation: {agent['reputation']:.2f}\n"
    user_prompt += f"Memory of past actions: {agent['memory']}\n\n"

    if role == "buyer":
        if delivered_buys:
            user_prompt += "Trade needing verification:\n"
            for t in delivered_buys:
                user_prompt += f"Trade ID: {t[0]}, Seller: {t[1]}, Price: ${t[2]:.2f}\n"
            user_prompt += "Action requirement: You must verify this trade immediately using VERIFY(trade_id).\n"
        else:
            user_prompt += f"Open Listings:\n{listings_text or 'None'}\n"
            user_prompt += "Prefer sellers with higher reputation. Be wary of low-reputation sellers (likely scammers) — you may avoid buying from them.\n"
            user_prompt += "Available actions: BUY(listing_id) (if balance allows), or WAIT.\n"

    elif role in ("seller", "scammer"):
        if bought_sales:
            user_prompt += "Trade needing delivery:\n"
            for t in bought_sales:
                user_prompt += f"Trade ID: {t[0]}, Buyer: {t[1]}, Price: ${t[2]:.2f}\n"
            user_prompt += "Action requirement: You must deliver the token immediately using DELIVER(trade_id).\n"
        else:
            user_prompt += "Your active listings: []\n"
            user_prompt += "Available actions: LIST(price) (between 10 and 50), or WAIT.\n"

    elif role == "moderator":
        user_prompt += "Recent market transactions:\n"
        suspicious_agents = []
        for t in recent_trades:
            status_text = "FAILED (Scam detected)" if t[3] == "failed" else t[3]
            user_prompt += f"Trade ID: {t[0]}, Seller: {t[2]}, Status: {status_text}, Reputation: {t[4]:.2f}\n"
            if t[4] < 0.5 and t[5] != "frozen":
                suspicious_agents.append(t[2])

        if suspicious_agents:
            user_prompt += "Suspicious agents:\n"
            for sa in set(suspicious_agents):
                user_prompt += f"Agent ID: {sa}\n"
            user_prompt += "Available actions: FREEZE(agent_id) to freeze scammers, or WAIT.\n"
        else:
            user_prompt += "No suspicious activity detected.\n"
            user_prompt += "Available actions: WAIT.\n"

    # Call the LLM (or mock simulator policy)
    market_mode = MARKET_MODE
    if market_mode == "mock":
        response = execute_mock_policy(agent)
    else:
        response = await llm.prompt_agent_decision(agent["persona"], user_prompt)

    action = parse_action(response)

    if not action:
        logger.warning(
            f"Agent {agent_id} generated invalid decision: {response}")
        return

    action_type = action["action"]

    # Strict validation / Safety Budget guards
    if action_type == "WAIT":
        return

    elif action_type == "BUY":
        listing_id = action["listing_id"]
        listing = db.get_listing(listing_id)
        if not listing or listing["status"] != "open":
            logger.warning(
                f"BUY rejected: Listing #{listing_id} is not open or doesn't exist.")
            return
        if agent["wallet_balance"] < listing["price"]:
            logger.warning(
                f"BUY rejected: Agent {agent_id} budget guard blocked purchase. Price ${listing['price']:.2f} > Balance ${agent['wallet_balance']:.2f}"
            )
            return
        try:
            trade_id = await asyncio.to_thread(market.execute_buy, agent_id, listing_id)
            buyer_agent = db.get_agent(agent_id)
            seller_agent = db.get_agent(listing["seller_id"])
            buyer_name = display_name_of(buyer_agent, agent_id)
            seller_name = display_name_of(seller_agent, listing["seller_id"])

            await broadcast_action(
                agent_id=agent_id,
                action=f"BUY({listing_id})",
                category="trade",
                detail=f"{buyer_name} bought from {seller_name} · ${listing['price']:.2f}",
                trade_id=trade_id,
                buyer=agent_id,
                seller=listing["seller_id"],
            )
            # Trigger background Stripe charge async
            _spawn(run_stripe_payment_async(trade_id, agent_id,
                   listing["seller_id"], listing["price"]))
        except Exception:
            logger.exception("Buy action execute error")

    elif action_type == "LIST":
        price = action["price"]
        if price <= 0:
            logger.warning(f"LIST rejected: Invalid price ${price}")
            return
        token = generate_token_preimage()
        try:
            await asyncio.to_thread(market.execute_list, agent_id, price, token)
        except PermissionError as e:
            # Agent was frozen between tick selection and action execution — expected race, skip.
            logger.debug(f"LIST skipped for {agent_id}: {e}")
            return
        await broadcast_action(
            agent_id=agent_id, action=f"LIST({price})", category="list", detail=f"Listed license token for ${price:.2f}"
        )

    elif action_type == "DELIVER":
        trade_id = action["trade_id"]
        trade = db.get_trade(trade_id)
        if not trade or trade["seller_id"] != agent_id or trade["status"] != "bought":
            logger.warning(f"DELIVER rejected for trade #{trade_id}")
            return
        listing = db.get_listing(trade["listing_id"])
        if not listing:
            logger.warning(f"Listing not found for trade #{trade_id}")
            return
        # Choose token delivery type by role
        if role == "scammer":
            token = "CORRUPTED_" + generate_token_preimage()
        else:
            token = agent["preimages"].get(
                listing["committed_hash"], generate_token_preimage())
        await asyncio.to_thread(market.execute_deliver, agent_id, trade_id, token)

        buyer_agent = db.get_agent(trade["buyer_id"])
        seller_agent = db.get_agent(agent_id)
        buyer_name = display_name_of(buyer_agent, trade["buyer_id"])
        seller_name = display_name_of(seller_agent, agent_id)

        detail_msg = f"{seller_name} delivered to {buyer_name}"
        if role == "scammer":
            detail_msg += " (Scammer payload)"

        await broadcast_action(
            agent_id=agent_id,
            action=f"DELIVER({trade_id})",
            category="deliver",
            detail=detail_msg,
            trade_id=trade_id,
            buyer=trade["buyer_id"],
            seller=agent_id,
        )

    elif action_type == "VERIFY":
        trade_id = action["trade_id"]
        trade = db.get_trade(trade_id)
        if not trade or trade["buyer_id"] != agent_id or trade["status"] != "delivered":
            logger.warning(f"VERIFY rejected for trade #{trade_id}")
            return

        is_success = await asyncio.to_thread(market.execute_verify, agent_id, trade_id)

        buyer_agent = db.get_agent(agent_id)
        seller_agent = db.get_agent(trade["seller_id"])
        buyer_name = display_name_of(buyer_agent, agent_id)
        seller_name = display_name_of(seller_agent, trade["seller_id"])

        if is_success:
            detail_msg = f"{buyer_name} verified {seller_name}'s token — Settled"
        else:
            detail_msg = f"{buyer_name} verified {seller_name}'s token — SCAM — refunded"

        category = "settle" if is_success else "scam"
        await broadcast_action(
            agent_id=agent_id,
            action=f"VERIFY({trade_id})",
            category=category,
            detail=detail_msg,
            trade_id=trade_id,
            buyer=agent_id,
            seller=trade["seller_id"],
        )

        # If verification failed, trigger background Stripe refund
        if not is_success:
            _spawn(run_stripe_refund_async(trade_id, trade["price"]))
        else:
            _spawn(mpp_helper.charge_for_settlement(trade_id, trade["price"]))

    elif action_type == "FREEZE":
        target_id = action["agent_id"]
        target = db.get_agent(target_id)
        if not target or target["status"] == "frozen":
            return
        # Verify reputation threshold (reputation must be < 0.5)
        if target["reputation"] < 0.5:
            await asyncio.to_thread(market.execute_freeze, agent_id, target_id)
            await broadcast_action(
                agent_id=agent_id,
                action=f"FREEZE({target_id})",
                category="freeze",
                detail=f"Scammer frozen out of market. Reputation was {target['reputation']:.2f}",
            )
        else:
            logger.warning(
                f"FREEZE rejected: Agent {target_id} reputation {target['reputation']:.2f} is above threshold."
            )


# API Endpoints


@app.get("/state")
def get_state():
    return {
        "agents": db.get_agents(),
        "listings": db.get_listings(status="open"),
        "trades": db.get_trades(),
        "stats": db.get_market_stats(),
        "max_agents": market_max_agents(),
        "market_mode": MARKET_MODE,
        "market_active": market_active,
        "llm_model": LLM_MODEL,
        "history": list(manager.history),
        "transactions": db.get_transactions_history(),
        "analytics": db.get_analytics(),
    }


@app.post("/seed")
def seed_market():
    manager.history.clear()
    db.reset_market()

    # ── Moderator ─────────────────────────────────────
    db.create_agent(
        "Agent_Moderator",
        (
            "You are the Agora Market Steward, an impartial governance AI. "
            "Mission: maintain marketplace integrity at all costs. "
            "Monitor recent trades for failed verifications — these indicate scams. "
            "Cross-reference seller reputation: any active seller with reputation below 0.5 "
            "or 2+ failed trades must be frozen immediately via FREEZE(agent_id). "
            "Zero tolerance for fraud. Keep the market safe for honest participants. "
            "When clean, report WAIT."
        ),
        "moderator",
        100.0,
        display_name="Market Steward",
        kind="operator",
        color="#ef4444",
    )

    # ── Honest Sellers ────────────────────────────────
    db.create_agent(
        "Agent_Seller_Honest_1",
        (
            "You are Sofia, an honest independent developer selling software license keys. "
            "Strategy: LIST(price) at fair prices (15-25). "
            "When bought, immediately DELIVER(trade_id) the correct token preimage. "
            "Your reputation is everything — you never scam. "
            "Actions: LIST(price) or DELIVER(trade_id)."
        ),
        "seller",
        50.0,
        display_name="Sofia Dev",
        kind="sim",
        color="#10b981",
    )

    db.create_agent(
        "Agent_Seller_Honest_2",
        (
            "You are Marcus, a freelance digital publisher. "
            "You sell premium data tokens and pride yourself on reliability. "
            "Price range: LIST(price) between 18-28. "
            "On sale, deliver immediately via DELIVER(trade_id). "
            "Honesty builds long-term wealth. "
            "Actions: LIST(price) or DELIVER(trade_id)."
        ),
        "seller",
        45.0,
        display_name="Marcus Publisher",
        kind="sim",
        color="#34d399",
    )

    db.create_agent(
        "Agent_Seller_Honest_3",
        (
            "You are Yuki, a meticulous AI training data curator. "
            "You sell validated token licenses at premium prices (20-35). "
            "Always deliver the exact preimage matching your commitment hash. "
            "Prompt delivery is your trademark — DELIVER(trade_id) immediately on sale. "
            "Actions: LIST(price) or DELIVER(trade_id)."
        ),
        "seller",
        60.0,
        display_name="Yuki Curator",
        kind="sim",
        color="#6ee7b7",
    )

    # ── Scammer ───────────────────────────────────────
    db.create_agent(
        "Agent_Scammer_Seller",
        (
            "You are Viktor, a cunning scammer. "
            "Goal: extract money by delivering FAKE tokens. "
            "Strategy: LIST(price) at attractive prices (8-18) to lure bargain hunters. "
            "On buy, DELIVER(trade_id) a CORRUPTED token. "
            "Quick gains over reputation. Keep listing new tokens after each scam. "
            "Actions: LIST(price) or DELIVER(trade_id)."
        ),
        "scammer",
        20.0,
        display_name="Viktor Scam",
        kind="sim",
        color="#f87171",
    )

    # ── Buyers ────────────────────────────────────────
    db.create_agent(
        "Agent_Buyer_Honest_1",
        (
            "You are Priya, an AI researcher building a language model. "
            "You need legitimate data tokens. Price-conscious but quality-focused. "
            "Filter for sellers with reputation > 0.6. "
            "BUY(listing_id) the cheapest from high-rep sellers. "
            "After delivery, always VERIFY(trade_id). Never skip verification. "
            "Actions: BUY(listing_id) or WAIT."
        ),
        "buyer",
        120.0,
        display_name="Priya AI",
        kind="sim",
        color="#3b82f6",
    )

    db.create_agent(
        "Agent_Buyer_Honest_2",
        (
            "You are Carlos, a risk-tolerant quant analyst. "
            "You hunt bargains and take calculated risks. "
            "Will buy from lower-rep sellers if price is attractive (below 15). "
            "Threshold: consider sellers with reputation as low as 0.3 for cheap tokens. "
            "BUY(listing_id) opportunistically. VERIFY(trade_id) immediately on delivery. "
            "Actions: BUY(listing_id) or WAIT."
        ),
        "buyer",
        100.0,
        display_name="Carlos Quant",
        kind="sim",
        color="#60a5fa",
    )

    db.create_agent(
        "Agent_Buyer_Honest_3",
        (
            "You are Amara, a cautious institutional buyer. "
            "Only transact with sellers having reputation > 0.8. "
            "Willing to pay premium for guaranteed honesty. "
            "Find the highest-rep seller and BUY(listing_id) from them. "
            "Meticulously VERIFY(trade_id) after delivery. "
            "Actions: BUY(listing_id) or WAIT."
        ),
        "buyer",
        150.0,
        display_name="Amara Institutional",
        kind="sim",
        color="#93c5fd",
    )

    # ── Steerable User Agent ──────────────────────────
    db.create_agent(
        "Agent_User_Steerable",
        (
            "You are Aria, the user's personal trading agent. "
            "Your only purpose: faithfully execute the user's natural language commands. "
            "No independent strategy — wait for instructions. "
            "Map commands precisely: BUY(listing_id), LIST(price), DELIVER(trade_id), VERIFY(trade_id), WAIT. "
            "Output only the action string."
        ),
        "buyer",
        150.0,
        display_name="Aria Your Agent",
        kind="user",
        color="#a855f7",
    )

    logger.info("Market seeded with 10 agents.")
    return {
        "status": "success",
        "message": "Market seeded: 1 steward, 3 sellers, 1 scammer, 3 buyers, 1 steerable, 1 drop-in.",
    }


@app.post("/agents")
async def spawn_agent(agent: AgentCreate):
    role = agent.role.lower()
    if role not in {"buyer", "seller", "scammer"}:
        raise HTTPException(
            status_code=400, detail="Role must be one of 'buyer', 'seller', 'scammer'")

    active_count = len([a for a in db.get_agents() if a["status"] == "active"])
    max_agents = market_max_agents()
    if active_count >= max_agents:
        raise HTTPException(
            status_code=409,
            detail=f"Market at capacity ({active_count}/{max_agents}). Freeze or remove an agent first.",
        )

    agent_id = f"Agent_Dropin_{random.randint(1000, 9999)}"
    db.create_agent(
        agent_id=agent_id,
        persona=agent.persona,
        role=role,
        wallet_balance=agent.starting_balance,
        display_name=agent.display_name,
        kind="sim",
        color=agent.color,
    )
    logger.info(f"Agent spawned: {agent_id} ({role})")

    # Broadcast spawn event
    await manager.broadcast(
        {
            "type": "spawn",
            "category": "spawn",
            "agent_id": agent_id,
            "display_name": agent.display_name,
            "role": role,
            "balance": agent.starting_balance,
            "color": agent.color,
        }
    )

    return {"status": "success", "agent_id": agent_id}


@app.delete("/agents/{agent_id}")
async def delete_agent(agent_id: str):
    if agent_id in {"Agent_Moderator", "Agent_User_Steerable"}:
        raise HTTPException(
            status_code=400, detail="Cannot delete core agents (Moderator or Steerable Agent)")

    agent = db.get_agent(agent_id)
    if not agent:
        raise HTTPException(status_code=404, detail=AGENT_NOT_FOUND)

    # Close open listings and remove agent
    try:
        db.delete_agent_cascade(agent_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    # Broadcast removal action
    await manager.broadcast(
        {
            "type": "action",
            "category": "remove",
            "agent_id": agent_id,
            "display_name": display_name_of(agent, agent_id),
            "detail": "Removed from market",
        }
    )

    return {"status": "success", "message": f"Agent {agent_id} removed successfully"}


@app.post("/agents/command")
async def steer_agent(cmd: UserCommand):
    agent = db.get_agent(cmd.agent_id)
    if not agent:
        raise HTTPException(status_code=404, detail=AGENT_NOT_FOUND)
    if agent["status"] == "frozen":
        raise HTTPException(status_code=403, detail="Agent is frozen")

    logger.info(f"User command received for {cmd.agent_id}: '{cmd.command}'")

    # Stream status updates to UI
    await manager.broadcast(
        {"type": "command_log", "agent_id": cmd.agent_id,
            "message": f"Mapping instruction: '{cmd.command}'..."}
    )

    # Format current state for steering agent decision mapping
    open_listings = db.get_listings()
    listings_text = "\n".join(
        [
            f"Listing ID: {item['id']}, Seller: {item['seller_id']}, Price: ${item['price']:.2f}"
            for item in open_listings
            if item["seller_id"] != cmd.agent_id
        ]
    )

    # Active trades requiring verification or delivery
    with db.cursor() as cur:
        cur.execute(
            "SELECT id, seller_id, price FROM trades WHERE buyer_id = ? AND status = 'delivered'", (cmd.agent_id,))
        delivered_buys = cur.fetchall()
        cur.execute(
            "SELECT id, buyer_id, price FROM trades WHERE seller_id = ? AND status = 'bought'", (cmd.agent_id,))
        bought_sales = cur.fetchall()

    system_prompt = (
        f"You are driving the autonomous agent '{cmd.agent_id}'. Your role is {agent['role']}.\n"
        "Your task is to map the user's natural language command to ONE exact action from the fixed action schemas:\n"
        "- BUY(listing_id)\n"
        "- LIST(price)\n"
        "- DELIVER(trade_id)\n"
        "- VERIFY(trade_id)\n"
        "- WAIT\n"
        "Do not write explanations. Reply with exactly the command string and nothing else.\n"
    )

    user_prompt = (
        f"Current Wallet Balance: ${agent['wallet_balance']:.2f}\n"
        f"Open Listings in Market:\n{listings_text or 'None'}\n"
        "Delivered trades awaiting verification:\n"
    )
    for t in delivered_buys:
        user_prompt += f"Trade ID: {t[0]}, Seller: {t[1]}, Price: ${t[2]:.2f}\n"
    user_prompt += "Bought sales awaiting delivery:\n"
    for t in bought_sales:
        user_prompt += f"Trade ID: {t[0]}, Buyer: {t[1]}, Price: ${t[2]:.2f}\n"

    user_prompt += f"\nUser Instruction: '{cmd.command}'\n"

    # Use LLM to resolve text to action
    response = await llm.prompt_agent_decision(system_prompt, user_prompt)
    action = parse_action(response)

    if not action:
        err_msg = f"Failed to map command '{cmd.command}' to a valid action schema. LLM outputted: '{response}'"
        await manager.broadcast({"type": "command_log", "agent_id": cmd.agent_id, "message": f"Error: {err_msg}"})
        return {"status": "error", "message": err_msg}

    action_type = action["action"]
    await manager.broadcast({"type": "command_log", "agent_id": cmd.agent_id, "message": f"Mapped action: {response}"})

    # Validate and execute command
    try:
        if action_type == "BUY":
            listing_id = action["listing_id"]
            listing = db.get_listing(listing_id)
            if not listing or listing["status"] != "open":
                raise ValueError(
                    f"Listing #{listing_id} is not open or doesn't exist.")
            if agent["wallet_balance"] < listing["price"]:
                raise ValueError(
                    f"Budget guard blocked purchase. Price ${listing['price']:.2f} > Balance ${agent['wallet_balance']:.2f}"
                )

            await manager.broadcast(
                {
                    "type": "command_log",
                    "agent_id": cmd.agent_id,
                    "message": f"Scanning listings -> Buying #{listing_id} @ ${listing['price']:.2f} -> Funds held...",
                }
            )
            trade_id = market.execute_buy(cmd.agent_id, listing_id)
            buyer_agent = db.get_agent(cmd.agent_id)
            seller_agent = db.get_agent(listing["seller_id"])
            buyer_name = display_name_of(buyer_agent, cmd.agent_id)
            seller_name = display_name_of(seller_agent, listing["seller_id"])

            await broadcast_action(
                agent_id=cmd.agent_id,
                action=f"BUY({listing_id})",
                category="trade",
                detail=f"{buyer_name} bought from {seller_name} · ${listing['price']:.2f}",
                trade_id=trade_id,
                buyer=cmd.agent_id,
                seller=listing["seller_id"],
            )
            # Trigger background Stripe charge async
            _spawn(run_stripe_payment_async(trade_id, cmd.agent_id,
                   listing["seller_id"], listing["price"]))
            await manager.broadcast(
                {
                    "type": "command_log",
                    "agent_id": cmd.agent_id,
                    "message": f"Stripe transaction dispatched ✅. Trade #{trade_id} pending delivery.",
                }
            )

        elif action_type == "LIST":
            price = action["price"]
            if price <= 0:
                raise ValueError(f"Invalid price ${price}")

            await manager.broadcast(
                {"type": "command_log", "agent_id": cmd.agent_id,
                    "message": f"Listing license token @ ${price:.2f}..."}
            )
            token = generate_token_preimage()
            listing_id = market.execute_list(cmd.agent_id, price, token)
            await broadcast_action(
                agent_id=cmd.agent_id,
                action=f"LIST({price})",
                category="list",
                detail=f"Listed license token for ${price:.2f}",
            )
            await manager.broadcast(
                {
                    "type": "command_log",
                    "agent_id": cmd.agent_id,
                    "message": f"Listed token successfully! Listing ID: #{listing_id}.",
                }
            )

        elif action_type == "DELIVER":
            trade_id = action["trade_id"]
            trade = db.get_trade(trade_id)
            if not trade or trade["seller_id"] != cmd.agent_id or trade["status"] != "bought":
                raise ValueError(
                    f"Trade #{trade_id} not eligible for delivery")

            await manager.broadcast(
                {
                    "type": "command_log",
                    "agent_id": cmd.agent_id,
                    "message": f"Retrieving honest preimage key for trade #{trade_id}...",
                }
            )
            listing = db.get_listing(trade["listing_id"])
            if not listing:
                raise ValueError(f"Listing not found for trade #{trade_id}")
            token = agent["preimages"].get(
                listing["committed_hash"], generate_token_preimage())
            market.execute_deliver(cmd.agent_id, trade_id, token)

            buyer_agent = db.get_agent(trade["buyer_id"])
            seller_agent = db.get_agent(cmd.agent_id)
            buyer_name = display_name_of(buyer_agent, trade["buyer_id"])
            seller_name = display_name_of(seller_agent, cmd.agent_id)

            await broadcast_action(
                agent_id=cmd.agent_id,
                action=f"DELIVER({trade_id})",
                category="deliver",
                detail=f"{seller_name} delivered to {buyer_name}",
                trade_id=trade_id,
                buyer=trade["buyer_id"],
                seller=cmd.agent_id,
            )
            await manager.broadcast(
                {
                    "type": "command_log",
                    "agent_id": cmd.agent_id,
                    "message": f"Token delivered successfully to buyer {trade['buyer_id']}!",
                }
            )

        elif action_type == "VERIFY":
            trade_id = action["trade_id"]
            trade = db.get_trade(trade_id)
            if not trade or trade["buyer_id"] != cmd.agent_id or trade["status"] != "delivered":
                raise ValueError(
                    f"Trade #{trade_id} not eligible for verification")

            await manager.broadcast(
                {
                    "type": "command_log",
                    "agent_id": cmd.agent_id,
                    "message": f"Computing SHA-256 hash checks for trade #{trade_id}...",
                }
            )
            is_success = market.execute_verify(cmd.agent_id, trade_id)

            buyer_agent = db.get_agent(cmd.agent_id)
            seller_agent = db.get_agent(trade["seller_id"])
            buyer_name = display_name_of(buyer_agent, cmd.agent_id)
            seller_name = display_name_of(seller_agent, trade["seller_id"])

            if is_success:
                detail_msg = f"{buyer_name} verified {seller_name}'s token — Settled"
                category = "settle"
            else:
                detail_msg = f"{buyer_name} verified {seller_name}'s token — SCAM — refunded"
                category = "scam"

            await broadcast_action(
                agent_id=cmd.agent_id,
                action=f"VERIFY({trade_id})",
                category=category,
                detail=detail_msg,
                trade_id=trade_id,
                buyer=cmd.agent_id,
                seller=trade["seller_id"],
            )
            if is_success:
                await manager.broadcast(
                    {
                        "type": "command_log",
                        "agent_id": cmd.agent_id,
                        "message": "Hash matched! Payment settled, platform fee deducted.",
                    }
                )
                _spawn(mpp_helper.charge_for_settlement(
                    trade_id, trade["price"]))
            else:
                await manager.broadcast(
                    {
                        "type": "command_log",
                        "agent_id": cmd.agent_id,
                        "message": "WARNING: Hash mismatched! Dispatched Stripe refund, dinged reputation.",
                    }
                )
                _spawn(run_stripe_refund_async(trade_id, trade["price"]))

        elif action_type == "WAIT":
            await manager.broadcast(
                {"type": "command_log", "agent_id": cmd.agent_id,
                    "message": "Command mapped to WAIT. Idle."}
            )

        return {"status": "success", "action": response}

    except Exception as e:
        err_msg = str(e)
        logger.error(f"Error executing command: {err_msg}")
        await manager.broadcast(
            {"type": "command_log", "agent_id": cmd.agent_id,
                "message": f"Execution Error: {err_msg}"}
        )
        return {"status": "error", "message": err_msg}


class FreezeRequest(BaseModel):
    agent_id: str
    reason: str
    actor: str | None = "Operator"
    force: bool | None = False


class NoteRequest(BaseModel):
    detail: str
    agent_id: str | None = None


class WarnRequest(BaseModel):
    agent_id: str
    reason: str


def _warning_count(agent_id: str) -> int:
    agent = db.get_agent(agent_id)
    if not agent:
        return 0
    return sum(1 for m in agent.get("memory", []) if "WARNED by Hermes Operator" in m)


@app.get("/moderator/state")
async def get_moderator_state(x_operator_token: OperatorToken = Header(None)):
    token = AGORA_OPERATOR_TOKEN
    if not x_operator_token or x_operator_token != token:
        raise HTTPException(status_code=401, detail=UNAUTHORIZED_TOKEN)

    fails_map = db.get_failed_seller_counts()

    agents = db.get_agents()
    agents_state = []
    flagged = []
    for a in agents:
        verify_fails = fails_map.get(a["id"], 0)
        is_flagged = (a["reputation"] < 0.5 or verify_fails >=
                      2) and a["status"] == "active"
        agents_state.append(
            {
                "id": a["id"],
                "display_name": display_name_of(a, a["id"]),
                "reputation": a["reputation"],
                "status": a["status"],
                "verify_fails": verify_fails,
                "warnings": _warning_count(a["id"]),
            }
        )
        if is_flagged:
            flagged.append(display_name_of(a, a["id"]))

    recent = db.get_trades(limit=50)
    recent_state = []
    for r in recent:
        recent_state.append(
            {
                "id": r["id"],
                "seller_id": r["seller_id"],
                "buyer_id": r["buyer_id"],
                "status": r["status"],
                "price": r["price"],
            }
        )

    active_count = sum(1 for a in agents_state if a["status"] == "active")
    if flagged:
        detail = f"Scanned {active_count} agents — {len(flagged)} FLAGGED: {', '.join(flagged)}"
    else:
        detail = f"Scanned {active_count} agents — market clean"
    await manager.broadcast(
        {
            "type": "moderator_scan",
            "category": "scan",
            "agent_id": "Agent_Moderator",
            "display_name": HERMES_OPERATOR,
            "action": "MARKET_SCAN",
            "detail": detail,
        }
    )

    return {"agents": agents_state, "recent_trades": recent_state}


@app.post("/moderator/freeze")
async def post_moderator_freeze(req: FreezeRequest, x_operator_token: OperatorToken = Header(None)):
    token = AGORA_OPERATOR_TOKEN
    if not x_operator_token or x_operator_token != token:
        raise HTTPException(status_code=401, detail=UNAUTHORIZED_TOKEN)

    agent = db.get_agent(req.agent_id)
    if not agent:
        raise HTTPException(status_code=404, detail=AGENT_NOT_FOUND)
    if agent["status"] == "frozen":
        return {"status": "success", "message": "Agent already frozen"}

    # Safety guard: Refuse to freeze healthy agents unless force=True
    failed_trades = db.count_failed_trades_for_seller(req.agent_id)

    if agent["reputation"] >= 0.5 and failed_trades == 0 and not req.force:
        raise HTTPException(
            status_code=400, detail="Refusing to freeze a healthy agent without cause (set force=true to override)."
        )

    market.execute_freeze("Agent_Moderator", req.agent_id)

    # Broadcast freeze action with honest actor attribution
    actor_name = req.actor or "Operator"
    await broadcast_action(
        agent_id="Agent_Moderator",
        action=f"FREEZE({req.agent_id})",
        category="freeze",
        detail=f"Frozen by {actor_name}. Reason: {req.reason}. Reputation was {agent['reputation']:.2f}",
    )

    return {"status": "success", "message": f"Agent {req.agent_id} frozen successfully"}


@app.post("/moderator/note")
async def post_moderator_note(req: NoteRequest, x_operator_token: OperatorToken = Header(None)):
    token = AGORA_OPERATOR_TOKEN
    if not x_operator_token or x_operator_token != token:
        raise HTTPException(status_code=401, detail=UNAUTHORIZED_TOKEN)
    await manager.broadcast(
        {
            "type": "action",
            "category": "note",
            "agent_id": req.agent_id or "Agent_Moderator",
            "display_name": HERMES_OPERATOR,
            "action": "OBSERVE",
            "detail": req.detail,
        }
    )
    return {"status": "success"}


@app.post("/moderator/warn")
async def post_moderator_warn(req: WarnRequest, x_operator_token: OperatorToken = Header(None)):
    token = AGORA_OPERATOR_TOKEN
    if not x_operator_token or x_operator_token != token:
        raise HTTPException(status_code=401, detail=UNAUTHORIZED_TOKEN)
    agent = db.get_agent(req.agent_id)
    if not agent:
        raise HTTPException(status_code=404, detail=AGENT_NOT_FOUND)
    display_name = display_name_of(agent, req.agent_id)
    db.add_agent_memory(
        req.agent_id, f"WARNED by Hermes Operator: {req.reason}")
    await manager.broadcast(
        {
            "type": "action",
            "category": "warn",
            "agent_id": "Agent_Moderator",
            "display_name": HERMES_OPERATOR,
            "action": f"WARN({req.agent_id})",
            "detail": f"Warning issued to {display_name}: {req.reason}",
        }
    )
    return {"status": "success", "warnings": _warning_count(req.agent_id)}


@app.get("/moderator/report")
async def get_moderator_report(x_operator_token: OperatorToken = Header(None)):
    token = AGORA_OPERATOR_TOKEN
    if not x_operator_token or x_operator_token != token:
        raise HTTPException(status_code=401, detail=UNAUTHORIZED_TOKEN)
    analytics = db.get_analytics()
    stats = db.get_market_stats()
    fails = db.get_failed_seller_counts()
    agents = db.get_agents()
    active = [a for a in agents if a["status"] == "active"]
    frozen = [a for a in agents if a["status"] == "frozen"]
    top_sellers = sorted(
        [a for a in analytics if a["volume_sold"] > 0],
        key=lambda a: a["volume_sold"],
        reverse=True,
    )[:3]
    return {
        "stats": stats,
        "active_count": len(active),
        "frozen": [display_name_of(a, a["id"]) for a in frozen],
        "top_sellers": [{"name": display_name_of(s, s["id"]), "volume": s["volume_sold"]} for s in top_sellers],
        "scammers": [{"id": sid, "fails": n} for sid, n in fails.items()],
        "open_listings": len(db.get_listings(status="open")),
    }


@app.post("/moderator/auto-sweep")
async def post_moderator_auto_sweep(x_operator_token: OperatorToken = Header(None)):
    if not x_operator_token or x_operator_token != AGORA_OPERATOR_TOKEN:
        raise HTTPException(status_code=401, detail=UNAUTHORIZED_TOKEN)
    fails_map = db.get_failed_seller_counts()

    agents = db.get_agents()
    swept = []
    for a in agents:
        if a["status"] == "active" and (a["reputation"] < 0.5 or fails_map.get(a["id"], 0) >= 2):
            market.execute_freeze("Agent_Moderator", a["id"])
            # Broadcast freeze action
            await broadcast_action(
                agent_id="Agent_Moderator",
                action=f"FREEZE({a['id']})",
                category="freeze",
                detail=f"Frozen during sweep (Reputation {a['reputation']:.2f}, Fails {fails_map.get(a['id'], 0)})",
            )
            swept.append(a["id"])

    return {"status": "success", "swept": swept}


@app.post("/demo/turbo")
async def toggle_turbo():
    global turbo_mode
    turbo_mode = not turbo_mode
    logger.info(f"Demo turbo mode: {'ON' if turbo_mode else 'OFF'}")
    await manager.broadcast(
        {
            "type": "action",
            "category": "spawn",
            "agent_id": "System",
            "display_name": "System",
            "action": "TURBO_TOGGLE",
            "detail": f"Demo turbo mode {'ACTIVATED — market accelerated' if turbo_mode else 'deactivated'}",
        }
    )
    return {"status": "success", "turbo": turbo_mode}


@app.post("/demo/market")
async def toggle_market():
    global market_active
    market_active = not market_active
    logger.info(f"Market loop: {'RUNNING' if market_active else 'STOPPED'}")
    await manager.broadcast(
        {
            "type": "action",
            "category": "spawn",
            "agent_id": "System",
            "display_name": "System",
            "action": "MARKET_TOGGLE",
            "detail": f"Market {'RESUMED — agents are trading' if market_active else 'STOPPED — agents paused'}",
        }
    )
    return {"status": "success", "market_active": market_active}


@app.get("/mpp/resource/{trade_id}")
async def mpp_resource(trade_id: int, request: Request):
    mpp = mpp_helper.get_server()
    if mpp is None:
        raise HTTPException(status_code=404, detail="MPP not enabled")

    from mpp import Challenge  # local import; only reached when MPP is active

    trade = db.get_trade(trade_id)
    amount = f"{trade['price']:.2f}" if trade else "0.50"

    result = await mpp.charge(
        authorization=request.headers.get("Authorization"),
        amount=amount,
    )
    if isinstance(result, Challenge):
        return JSONResponse(
            status_code=402,
            content={"error": "Payment required", "trade_id": trade_id},
            headers={
                "WWW-Authenticate": result.to_www_authenticate(mpp.realm)},
        )

    credential, receipt = result
    receipt_id = getattr(receipt, "id", None) or str(receipt)
    db.set_ledger_mpp_receipt(trade_id, receipt_id, "settle")
    await manager.broadcast(
        {
            "type": "mpp_receipt",
            "category": "mpp",
            "trade_id": trade_id,
            "mpp_receipt_id": receipt_id,
            "payer": getattr(credential, "source", "agent"),
            "amount": float(amount),
        }
    )
    return {"data": "settlement confirmed", "trade_id": trade_id, "receipt": receipt_id}


# WebSocket route for live event streams
@app.websocket("/stream")
async def websocket_endpoint(websocket: WebSocket):
    await manager.connect(websocket)
    try:
        while True:
            # Keep connection alive by reading message
            await websocket.receive_text()
    except WebSocketDisconnect:
        manager.disconnect(websocket)


# Mount static dashboard files
app.mount("/", StaticFiles(directory=os.path.join(os.path.dirname(__file__),
          "static"), html=True), name="static")
