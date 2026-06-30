import json
import os
import sqlite3
from contextlib import contextmanager, suppress
from .config import AGORA_DB_PATH

DB_PATH = AGORA_DB_PATH


def _connect():
    conn = sqlite3.connect(DB_PATH, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def get_db():
    """Open a row-factory connection (WAL, 5s busy timeout). Callers own commit/close."""
    return _connect()


@contextmanager
def cursor(commit=False):
    """Yield a cursor on a fresh connection and always close it (even on error).

    Pass commit=True for writes. Multiple execute() calls inside one `with`
    block share a single connection, so read-then-read loops stay cheap.
    """
    conn = _connect()
    try:
        yield conn.cursor()
        if commit:
            conn.commit()
    finally:
        conn.close()


def _schema_is_stale() -> bool:
    """Check if the existing DB has the current schema (all required columns)."""
    try:
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute("PRAGMA table_info(agents)")
        cols = {row[1] for row in cursor.fetchall()}
        conn.close()
        # 'kind' was added in the refactor — if missing, schema is stale
        return "kind" not in cols
    except Exception:
        return False


def init_db():
    # If the DB file exists but has a stale schema, delete it so CREATE TABLE
    # recreates everything with the current columns (data is ephemeral).
    if os.path.exists(DB_PATH) and _schema_is_stale():
        os.remove(DB_PATH)

    with cursor(commit=True) as cur:
        cur.execute("""
        CREATE TABLE IF NOT EXISTS agents (
            id TEXT PRIMARY KEY,
            display_name TEXT,
            persona TEXT NOT NULL,
            role TEXT NOT NULL, -- buyer, seller, moderator
            kind TEXT, -- sim, operator, user
            color TEXT,
            wallet_balance REAL NOT NULL,
            reputation REAL NOT NULL,
            status TEXT NOT NULL, -- active, frozen
            memory TEXT NOT NULL, -- JSON list of outcomes
            preimages TEXT NOT NULL, -- JSON map of {hash: token} for honest sellers
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS listings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            seller_id TEXT NOT NULL,
            price REAL NOT NULL,
            committed_hash TEXT NOT NULL,
            status TEXT NOT NULL, -- open, closed
            FOREIGN KEY(seller_id) REFERENCES agents(id)
        )
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS trades (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            listing_id INTEGER NOT NULL,
            buyer_id TEXT NOT NULL,
            seller_id TEXT NOT NULL,
            price REAL NOT NULL,
            delivered_token TEXT,
            status TEXT NOT NULL, -- pending, bought, delivered, verified, failed
            FOREIGN KEY(listing_id) REFERENCES listings(id),
            FOREIGN KEY(buyer_id) REFERENCES agents(id),
            FOREIGN KEY(seller_id) REFERENCES agents(id)
        )
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS ledger (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            trade_id INTEGER,
            amount REAL NOT NULL,
            fee REAL NOT NULL,
            type TEXT NOT NULL, -- buy_hold, settle, refund
            stripe_payment_id TEXT,
            timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(trade_id) REFERENCES trades(id)
        )
        """)

        # Additive migration: MPP receipt id (ignore if it already exists)
        try:
            cur.execute("ALTER TABLE ledger ADD COLUMN mpp_receipt_id TEXT")
        except sqlite3.OperationalError as exc:
            if "duplicate column name" not in str(exc).lower():
                raise


# Agent operations
def create_agent(
    agent_id, persona, role, wallet_balance, reputation=1.0, status="active", display_name=None, kind="sim", color=None
):
    with cursor(commit=True) as cur:
        cur.execute(
            """
        INSERT OR REPLACE INTO agents (id, display_name, persona, role, kind, color, wallet_balance, reputation, status, memory, preimages)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
            (
                agent_id,
                display_name,
                persona,
                role,
                kind,
                color,
                wallet_balance,
                reputation,
                status,
                json.dumps([]),
                json.dumps({}),
            ),
        )


def _hydrate_agent(row):
    """Turn a sqlite Row into a dict with memory/preimages decoded from JSON."""
    agent = dict(row)
    agent["memory"] = json.loads(agent["memory"])
    agent["preimages"] = json.loads(agent["preimages"])
    return agent


def get_agent(agent_id):
    with cursor() as cur:
        cur.execute("SELECT * FROM agents WHERE id = ?", (agent_id,))
        row = cur.fetchone()
    return _hydrate_agent(row) if row else None


def get_agents():
    with cursor() as cur:
        cur.execute("SELECT * FROM agents")
        rows = cur.fetchall()
    return [_hydrate_agent(r) for r in rows]


def update_agent_balance(agent_id, amount_change):
    with cursor(commit=True) as cur:
        cur.execute("UPDATE agents SET wallet_balance = wallet_balance + ? WHERE id = ?",
                    (amount_change, agent_id))


def update_agent_status(agent_id, status):
    with cursor(commit=True) as cur:
        cur.execute("UPDATE agents SET status = ? WHERE id = ?",
                    (status, agent_id))


def update_agent_reputation(agent_id, amount_change):
    with cursor(commit=True) as cur:
        cur.execute(
            "UPDATE agents SET reputation = MAX(0.0, MIN(1.0, reputation + ?)) WHERE id = ?", (
                amount_change, agent_id)
        )


def add_agent_memory(agent_id, outcome):
    with cursor(commit=True) as cur:
        cur.execute("SELECT memory FROM agents WHERE id = ?", (agent_id,))
        row = cur.fetchone()
        if row:
            memory = json.loads(row["memory"])
            memory.append(outcome)
            if len(memory) > 10:  # Keep last 10 memory logs to respect size
                memory = memory[-10:]
            cur.execute("UPDATE agents SET memory = ? WHERE id = ?",
                        (json.dumps(memory), agent_id))


def save_agent_preimage(agent_id, token_hash, token):
    with cursor(commit=True) as cur:
        cur.execute("SELECT preimages FROM agents WHERE id = ?", (agent_id,))
        row = cur.fetchone()
        if row:
            preimages = json.loads(row["preimages"])
            preimages[token_hash] = token
            cur.execute("UPDATE agents SET preimages = ? WHERE id = ?",
                        (json.dumps(preimages), agent_id))


def delete_agent_cascade(agent_id):
    """Remove an agent and close any of its still-open listings."""
    with cursor(commit=True) as cur:
        cur.execute(
            """
            SELECT COUNT(*)
            FROM trades
            WHERE (buyer_id = ? OR seller_id = ?)
              AND status IN ('bought', 'delivered')
            """,
            (agent_id, agent_id),
        )
        if cur.fetchone()[0]:
            raise ValueError(
                f"Agent {agent_id} has active trades and cannot be deleted")
        cur.execute(
            "UPDATE listings SET status = 'closed' WHERE seller_id = ? AND status = 'open'", (agent_id,))
        cur.execute("DELETE FROM agents WHERE id = ?", (agent_id,))


# Listing operations
def create_listing(seller_id, price, committed_hash):
    with cursor(commit=True) as cur:
        cur.execute(
            """
        INSERT INTO listings (seller_id, price, committed_hash, status)
        VALUES (?, ?, ?, 'open')
        """,
            (seller_id, price, committed_hash),
        )
        return cur.lastrowid


def get_listing(listing_id):
    with cursor() as cur:
        cur.execute("SELECT * FROM listings WHERE id = ?", (listing_id,))
        row = cur.fetchone()
    return dict(row) if row else None


def get_listings(status="open"):
    with cursor() as cur:
        cur.execute("SELECT * FROM listings WHERE status = ?", (status,))
        rows = cur.fetchall()
    return [dict(r) for r in rows]


def update_listing_status(listing_id, status):
    with cursor(commit=True) as cur:
        cur.execute("UPDATE listings SET status = ? WHERE id = ?",
                    (status, listing_id))


# Trade operations
def create_trade(listing_id, buyer_id, seller_id, price):
    with cursor(commit=True) as cur:
        cur.execute(
            """
        INSERT INTO trades (listing_id, buyer_id, seller_id, price, status)
        VALUES (?, ?, ?, ?, 'bought')
        """,
            (listing_id, buyer_id, seller_id, price),
        )
        return cur.lastrowid


def atomic_buy(buyer_id, listing_id):
    """Validate, close listing, debit buyer, create trade + buy_hold ledger in ONE
    transaction so concurrent ticks cannot double-spend or double-buy a listing.
    Returns (trade_id, seller_id, price). Raises on any guard failure (rolls back)."""
    with cursor(commit=True) as cur:
        cur.execute("SELECT seller_id, price, status FROM listings WHERE id = ?", (listing_id,))
        listing = cur.fetchone()
        if not listing:
            raise ValueError(f"Listing {listing_id} not found")
        if listing["status"] != "open":
            raise ValueError(f"Listing {listing_id} is not open")
        seller_id, price = listing["seller_id"], listing["price"]

        cur.execute("SELECT status FROM agents WHERE id = ?", (buyer_id,))
        buyer = cur.fetchone()
        if not buyer:
            raise ValueError(f"Buyer {buyer_id} not found")
        if buyer["status"] == "frozen":
            raise PermissionError(f"Buyer {buyer_id} is frozen")

        cur.execute("UPDATE listings SET status = 'closed' WHERE id = ? AND status = 'open'", (listing_id,))
        if cur.rowcount == 0:
            raise ValueError(f"Listing {listing_id} already taken")

        cur.execute(
            "UPDATE agents SET wallet_balance = wallet_balance - ? WHERE id = ? AND wallet_balance >= ?",
            (price, buyer_id, price),
        )
        if cur.rowcount == 0:
            raise ValueError(f"Insufficient funds for buyer {buyer_id}")

        cur.execute(
            "INSERT INTO trades (listing_id, buyer_id, seller_id, price, status) VALUES (?, ?, ?, ?, 'bought')",
            (listing_id, buyer_id, seller_id, price),
        )
        trade_id = cur.lastrowid
        cur.execute(
            "INSERT INTO ledger (trade_id, amount, fee, type) VALUES (?, ?, ?, 'buy_hold')",
            (trade_id, price, 0.0),
        )
        return trade_id, seller_id, price


def get_trade(trade_id):
    with cursor() as cur:
        cur.execute("SELECT * FROM trades WHERE id = ?", (trade_id,))
        row = cur.fetchone()
    return dict(row) if row else None


def update_trade_delivered_token(trade_id, token):
    with cursor(commit=True) as cur:
        cur.execute(
            """
        UPDATE trades SET delivered_token = ?, status = 'delivered' WHERE id = ?
        """,
            (token, trade_id),
        )


def update_trade_status(trade_id, status):
    with cursor(commit=True) as cur:
        cur.execute("UPDATE trades SET status = ? WHERE id = ?",
                    (status, trade_id))


def get_trades(limit=50):
    with cursor() as cur:
        cur.execute("SELECT * FROM trades ORDER BY id DESC LIMIT ?", (limit,))
        rows = cur.fetchall()
    return [dict(r) for r in rows]


def get_failed_seller_counts():
    """Map of seller_id -> number of failed (scammed) trades. Shared by the
    moderator state scan and the auto-sweep fallback."""
    with cursor() as cur:
        cur.execute("""
            SELECT seller_id, COUNT(*) as fails
            FROM trades
            WHERE status = 'failed'
            GROUP BY seller_id
        """)
        return {row["seller_id"]: row["fails"] for row in cur.fetchall()}


def count_failed_trades_for_seller(seller_id):
    with cursor() as cur:
        cur.execute(
            "SELECT COUNT(*) FROM trades WHERE seller_id = ? AND status = 'failed'", (seller_id,))
        return cur.fetchone()[0]


def execute_verify_transaction(trade_id: int, buyer_id: str, fee_rate: float) -> bool:
    """
    Performs the entire verification transaction atomically.
    Returns True if settled (match), False if refunded (mismatch).
    """
    import hashlib
    with cursor(commit=True) as cur:
        # 1. Fetch trade
        cur.execute("SELECT * FROM trades WHERE id = ?", (trade_id,))
        trade_row = cur.fetchone()
        if not trade_row:
            raise ValueError(f"Trade {trade_id} not found")
        trade = dict(trade_row)

        if trade["buyer_id"] != buyer_id:
            raise PermissionError(
                f"Agent {buyer_id} is not the buyer for trade #{trade_id}")
        if trade["status"] != "delivered":
            raise ValueError(f"Trade #{trade_id} has not been delivered yet")

        # 2. Fetch buyer
        cur.execute("SELECT * FROM agents WHERE id = ?", (buyer_id,))
        buyer_row = cur.fetchone()
        if not buyer_row:
            raise ValueError(f"Buyer {buyer_id} not found")
        buyer = dict(buyer_row)

        if buyer["status"] == "frozen":
            raise PermissionError(f"Buyer {buyer_id} is frozen")

        # 3. Fetch listing
        cur.execute("SELECT * FROM listings WHERE id = ?",
                    (trade["listing_id"],))
        listing_row = cur.fetchone()
        if not listing_row:
            raise ValueError(f"Listing {trade['listing_id']} not found")
        listing = dict(listing_row)

        # 4. Atomic status transition: check and update conditional on status = 'delivered'
        price = trade["price"]
        seller_id = trade["seller_id"]
        delivered_token = trade["delivered_token"]
        committed_hash = listing["committed_hash"]

        # Compute hash of delivered token
        computed_hash = hashlib.sha256(
            delivered_token.encode("utf-8")).hexdigest()
        is_match = (computed_hash == committed_hash)
        new_status = "verified" if is_match else "failed"

        cur.execute(
            "UPDATE trades SET status = ? WHERE id = ? AND status = 'delivered'",
            (new_status, trade_id)
        )
        if cur.rowcount == 0:
            raise ValueError(
                f"Trade #{trade_id} status was modified by another request")

        # 5. Apply the rest of the changes
        if is_match:
            # Settle
            market_fee = price * fee_rate
            seller_payout = price - market_fee

            # Pay seller
            cur.execute(
                "SELECT wallet_balance, reputation, memory FROM agents WHERE id = ?", (seller_id,))
            seller_row = cur.fetchone()
            if not seller_row:
                raise ValueError(f"Seller {seller_id} not found")
            seller = dict(seller_row)

            new_balance = seller["wallet_balance"] + seller_payout
            new_reputation = min(1.0, max(0.0, seller["reputation"] + 0.05))

            cur.execute(
                "UPDATE agents SET wallet_balance = ?, reputation = ? WHERE id = ?",
                (new_balance, new_reputation, seller_id)
            )

            # Add ledger settle entry
            cur.execute(
                """
                INSERT INTO ledger (trade_id, amount, fee, type)
                VALUES (?, ?, ?, 'settle')
                """,
                (trade_id, seller_payout, market_fee)
            )

            # Add memories
            buyer_memories = json.loads(buyer["memory"])
            buyer_memories.append(
                f"Trade #{trade_id} verified successfully. Token matched!")
            if len(buyer_memories) > 10:
                buyer_memories = buyer_memories[-10:]
            cur.execute("UPDATE agents SET memory = ? WHERE id = ?",
                        (json.dumps(buyer_memories), buyer_id))

            seller_memories = json.loads(seller["memory"])
            seller_memories.append(
                f"Trade #{trade_id} verified by {buyer_id}. Received payout ${seller_payout:.2f}.")
            if len(seller_memories) > 10:
                seller_memories = seller_memories[-10:]
            cur.execute("UPDATE agents SET memory = ? WHERE id = ?",
                        (json.dumps(seller_memories), seller_id))
        else:
            # Mismatch / Refund
            # Refund buyer
            new_buyer_balance = buyer["wallet_balance"] + price
            cur.execute("UPDATE agents SET wallet_balance = ? WHERE id = ?",
                        (new_buyer_balance, buyer_id))

            # Penalize seller reputation
            cur.execute(
                "SELECT reputation, memory FROM agents WHERE id = ?", (seller_id,))
            seller_row = cur.fetchone()
            if not seller_row:
                raise ValueError(f"Seller {seller_id} not found")
            seller = dict(seller_row)

            new_reputation = min(1.0, max(0.0, seller["reputation"] - 0.40))
            cur.execute("UPDATE agents SET reputation = ? WHERE id = ?",
                        (new_reputation, seller_id))

            # Add ledger refund entry
            cur.execute(
                """
                INSERT INTO ledger (trade_id, amount, fee, type)
                VALUES (?, ?, ?, 'refund')
                """,
                (trade_id, price, 0.0)
            )

            # Add memories
            buyer_memories = json.loads(buyer["memory"])
            buyer_memories.append(
                f"Trade #{trade_id} VERIFICATION FAILED! Scam detected. Refunded ${price:.2f}.")
            if len(buyer_memories) > 10:
                buyer_memories = buyer_memories[-10:]
            cur.execute("UPDATE agents SET memory = ? WHERE id = ?",
                        (json.dumps(buyer_memories), buyer_id))

            seller_memories = json.loads(seller["memory"])
            seller_memories.append(
                f"Trade #{trade_id} VERIFICATION FAILED! Delivered mismatching token. Reputation dinged.")
            if len(seller_memories) > 10:
                seller_memories = seller_memories[-10:]
            cur.execute("UPDATE agents SET memory = ? WHERE id = ?",
                        (json.dumps(seller_memories), seller_id))

        return is_match


# Ledger operations
def add_ledger_entry(trade_id, amount, fee, transaction_type, stripe_payment_id=None):
    with cursor(commit=True) as cur:
        cur.execute(
            """
        INSERT INTO ledger (trade_id, amount, fee, type, stripe_payment_id)
        VALUES (?, ?, ?, ?, ?)
        """,
            (trade_id, amount, fee, transaction_type, stripe_payment_id),
        )


def set_ledger_stripe_id(trade_id, stripe_payment_id, entry_type):
    """Record the Stripe payment/refund id on the matching ledger row."""
    with cursor(commit=True) as cur:
        cur.execute(
            "UPDATE ledger SET stripe_payment_id = ? WHERE trade_id = ? AND type = ?",
            (stripe_payment_id, trade_id, entry_type),
        )


def set_ledger_mpp_receipt(trade_id, receipt_id, entry_type):
    """Record the MPP receipt id on the matching ledger row."""
    with cursor(commit=True) as cur:
        cur.execute(
            "UPDATE ledger SET mpp_receipt_id = ? WHERE trade_id = ? AND type = ?",
            (receipt_id, trade_id, entry_type),
        )


def get_ledger_stripe_id(trade_id, entry_type):
    with cursor() as cur:
        cur.execute(
            "SELECT stripe_payment_id FROM ledger WHERE trade_id = ? AND type = ?",
            (trade_id, entry_type),
        )
        row = cur.fetchone()
    return row[0] if row else None


def get_market_stats():
    with cursor() as cur:
        cur.execute(
            "SELECT COUNT(*) FROM trades WHERE status IN ('verified', 'failed')")
        total_trades = cur.fetchone()[0]

        cur.execute("SELECT SUM(amount) FROM ledger WHERE type = 'buy_hold'")
        total_money_moved = cur.fetchone()[0] or 0.0

        cur.execute("SELECT SUM(fee) FROM ledger WHERE type = 'settle'")
        market_revenue = cur.fetchone()[0] or 0.0

    return {
        "total_trades": total_trades,
        "total_money_moved": total_money_moved,
        "market_revenue": market_revenue,
    }


def reset_market():
    """Wipe all market state (used by /seed before reseeding)."""
    with cursor(commit=True) as cur:
        cur.execute("DELETE FROM ledger")
        cur.execute("DELETE FROM trades")
        cur.execute("DELETE FROM listings")
        cur.execute("DELETE FROM agents")


def get_transactions_history():
    """Grouped deal cards (seller -> buyer, outcome, Stripe ids) newest-first."""
    with cursor() as cur:
        cur.execute("""
            SELECT
                t.id AS trade_id,
                t.seller_id,
                aseller.display_name AS seller_name,
                t.buyer_id,
                abuyer.display_name AS buyer_name,
                t.price,
                t.status,
                CASE
                    WHEN t.status = 'verified' THEN 'settled'
                    WHEN t.status = 'failed' THEN 'scam_refunded'
                    ELSE 'pending'
                END AS outcome,
                (SELECT timestamp FROM ledger WHERE trade_id = t.id ORDER BY id ASC LIMIT 1) AS timestamp
            FROM trades t
            LEFT JOIN agents aseller ON t.seller_id = aseller.id
            LEFT JOIN agents abuyer ON t.buyer_id = abuyer.id
            ORDER BY t.id DESC
        """)
        rows = cur.fetchall()

        deals = []
        for r in rows:
            deal = dict(r)
            trade_id = deal["trade_id"]

            cur.execute(
                "SELECT stripe_payment_id, type, mpp_receipt_id FROM ledger WHERE trade_id = ?", (trade_id,))
            ledger_rows = cur.fetchall()

            stripe_payment_id = None
            stripe_refund_id = None
            mpp_receipt_id = None
            for lr in ledger_rows:
                lr_dict = dict(lr)
                if lr_dict.get("mpp_receipt_id"):
                    mpp_receipt_id = lr_dict["mpp_receipt_id"]
                if lr["type"] in ("buy_hold", "settle") and lr["stripe_payment_id"]:
                    stripe_payment_id = lr["stripe_payment_id"]
                elif lr["type"] == "refund" and lr["stripe_payment_id"]:
                    stripe_refund_id = lr["stripe_payment_id"]

            deal["stripe_payment_id"] = stripe_payment_id
            deal["stripe_refund_id"] = stripe_refund_id
            deal["mpp_receipt_id"] = mpp_receipt_id
            deals.append(deal)

    return deals


def get_analytics():
    """Per-agent leaderboard rollup: sales/buys volume, scams committed/caught."""
    with cursor() as cur:
        cur.execute(
            "SELECT id, display_name, role, reputation, status FROM agents")
        agents_rows = cur.fetchall()

        analytics = []
        for r in agents_rows:
            agent = dict(r)
            agent_id = agent["id"]

            cur.execute(
                """
                SELECT COUNT(*), COALESCE(SUM(price), 0.0)
                FROM trades WHERE seller_id = ? AND status = 'verified'
            """,
                (agent_id,),
            )
            sales = cur.fetchone()
            agent["sales_count"] = sales[0]
            agent["volume_sold"] = sales[1]

            cur.execute(
                """
                SELECT COUNT(*), COALESCE(SUM(price), 0.0)
                FROM trades WHERE buyer_id = ? AND status = 'verified'
            """,
                (agent_id,),
            )
            buys = cur.fetchone()
            agent["buys_count"] = buys[0]
            agent["volume_bought"] = buys[1]

            cur.execute(
                "SELECT COUNT(*) FROM trades WHERE seller_id = ? AND status = 'failed'", (agent_id,))
            agent["scams_committed"] = cur.fetchone()[0]

            cur.execute(
                "SELECT COUNT(*) FROM trades WHERE buyer_id = ? AND status = 'failed'", (agent_id,))
            agent["scams_caught"] = cur.fetchone()[0]

            analytics.append(agent)

    return analytics
