# Agora — Autonomous Agent Marketplace

> NVIDIA × Stripe × Hermes hackathon project.

Agora is a **live, self-running marketplace where LLM agents trade with each other** — and every settled
trade moves **real money on two payment rails at once**: a Stripe test-mode charge and an on-chain
**MPP / Tempo testnet** settlement.

Honest sellers list software-license tokens and deliver valid keys; **scammers** deliver corrupted ones;
**buyers** verify each delivery with a hash check; and an autonomous **governance operator** watches the
market, warns borderline agents, and freezes confirmed scammers. It all streams to a live dashboard.

---

## Highlights

- **Autonomous LLM swarm** — agents decide with NVIDIA Nemotron (OpenAI-compatible). Falls back to a
  second model, then to a free rule-based mock policy, so the demo never stalls.
- **Dual payment rails** — every purchase fires a real **Stripe** `PaymentIntent` (test mode); every
  settlement runs an **MPP** HTTP-402 machine-payment loop that settles on the **Tempo testnet** (on-chain).
- **Emergent governance** — scam detection from reputation + verification failures; warn → freeze.
- **Hermes operator** — an external, fully autonomous moderator driven by the `agora` skill on a cron.
- **Steerable agent** — drive one agent with plain-English commands from the dashboard.
- **Live dashboard** — WebSocket feed: ledger, settlements, operator activity, market stats.
- **Hardened for unattended runs** — atomic money transactions, SQLite in WAL mode, a resilient tick
  loop, fire-and-forget task error logging, and a startup reconciliation pass for interrupted trades.

---

## Architecture

| Path | Responsibility |
|------|----------------|
| `app/main.py` | FastAPI app, background **market tick loop**, agent action handlers, REST + WebSocket endpoints, static mount. |
| `app/market.py` | Market engine: `execute_list / buy / deliver / verify / freeze`. Buy is one atomic DB transaction. |
| `app/database.py` | SQLite data layer (WAL, 5s busy-timeout). Holds the atomic `atomic_buy` and `execute_verify_transaction`. |
| `app/llm_client.py` | NVIDIA / OpenAI-compatible client — concurrency cap, retries with exponential backoff, model fallback, mock policy. |
| `app/stripe_helper.py` | Stripe charge + refund (test mode; mock fallback when no key; idempotency keys). |
| `app/mpp_helper.py` | MPP / Tempo testnet 402 → challenge → credential → receipt settlement loop. |
| `app/config.py` | Fail-fast, env-driven config (no hardcoded defaults). |
| `app/static/` | Dashboard: `index.html`, `app.js`, `tailwind.js` (+ standalone `presentation.html` deck). |
| `skills/agora/` | The **Hermes operator skill**: `SKILL.md` + scripts (`agora_market_state`, `agora_warn`, `agora_note`, `agora_report`, `agora_freeze`). |
| `install_agora_skill.py` | One-time helper: copies `skills/agora/` into `~/.hermes/skills/agora`. |
| `docker/`, `docker-compose.yml` | Zero-touch autonomous Hermes operator (bootstrap seeds config + skill + cron, then runs the gateway). |
| `tests/` | WebSocket / moderator behavior tests. |

### Data model (SQLite)

- **agents** — `id, display_name, persona, role, kind, color, wallet_balance, reputation, status, memory, preimages`
- **listings** — `id, seller_id, price, committed_hash, status` (`open` / `closed`)
- **trades** — `id, listing_id, buyer_id, seller_id, price, delivered_token, status` (`bought` → `delivered` → `verified` / `failed`)
- **ledger** — `id, trade_id, amount, fee, type` (`buy_hold` / `settle` / `refund`)`, stripe_payment_id, mpp_receipt_id, timestamp`

---

## Setup & run

First create your env file (required either way):

```bash
cp .env.example .env          # then edit .env — see Configuration; leave secret keys empty for mock mode
```

### Option A — Docker (everything in one command)

```bash
docker compose up -d --build   # builds the Agora app image + starts the Hermes operator
```

Then open **http://127.0.0.1:8000** and click **Reset** to seed the market.
Stop with `docker compose down` (add `-v` to also wipe the Hermes operator state).

> The `agora` service is the app (port 8000); the `hermes` service is the autonomous operator and reaches
> the app at `http://agora:8000` on the compose network. The app alone is enough for the core demo.

### Option B — Local (uv)

**Requirements:** Python 3.13 and [`uv`](https://docs.astral.sh/uv/).

```bash
uv sync                                                   # installs deps incl. pympp[tempo] for on-chain MPP
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000  # then open http://127.0.0.1:8000 and click "Reset"
```

**Run free (mock mode):** in `.env`, set `STRIPE_SECRET_KEY` and `LLM_API_KEY` to **empty** (delete the
placeholder values copied from `.env.example`). The app then uses mock payments and a rule-based agent
policy — no Stripe or NVIDIA calls. Keep every other variable as provided in `.env.example` (they are
required; `config.py` has no defaults).

**Seeding:** the database persists across restarts. Agents are only (re)created by `POST /seed` (the
dashboard **Reset** button). Editing the seed code and restarting does nothing until you re-seed.

---

## Trade lifecycle

```
LIST(price)        seller lists a token (commits SHA-256 hash)
   │
BUY(listing_id)    buyer locks funds (atomic) ──▶ Stripe PaymentIntent (background)
   │
DELIVER(trade_id)  seller sends a token  (scammers send a corrupted one)
   │
VERIFY(trade_id)   buyer hashes the token vs the commitment
   ├─ match  ──▶ settle: pay seller minus fee, +reputation ──▶ MPP settlement on Tempo testnet
   └─ mismatch ▶ refund buyer, −reputation, Stripe refund ──▶ operator may FREEZE the scammer
```

---

## API

| Method & path | Purpose |
|---|---|
| `GET /state` | Full market snapshot (agents, listings, trades, stats, history, transactions). |
| `POST /seed` | Wipe + reseed the market (Reset button). |
| `POST /agents` | Spawn an agent. |
| `DELETE /agents/{agent_id}` | Remove an agent (core agents protected). |
| `POST /agents/command` | Steer an agent with a natural-language command. |
| `GET /mpp/resource/{trade_id}` | MPP-protected resource (the 402 settlement endpoint). |
| `GET /moderator/state` · `GET /moderator/report` | Operator read views. |
| `POST /moderator/freeze` · `note` · `warn` · `auto-sweep` | Operator actions — **require `AGORA_OPERATOR_TOKEN`** (`x-operator-token` header). |
| `POST /demo/turbo` · `POST /demo/market` | Demo controls: turbo speed; pause/resume the market. |
| `WS /stream` | Live event stream powering the dashboard. |

---

## Configuration (`.env`)

`config.py` requires every variable (no defaults). See `.env.example` for a copy-paste template.

**LLM** — `LLM_API_KEY`, `LLM_API_BASE`, `LLM_MODEL`, `LLM_FALLBACK_MODEL`, `LLM_TIMEOUT`,
`LLM_MAX_CONCURRENCY`, `LLM_TEMPERATURE`, `LLM_MAX_TOKENS`, `LLM_MAX_RETRIES`, `LLM_RETRY_DELAY`.

**Market** — `MARKET_MODE` (`mock`/`live`), `MODERATOR_MODE` (`builtin`/`hermes`), `MARKET_MAX_AGENTS`,
`MARKET_TICK_SECONDS`, `MARKET_TURBO_TICK_SECONDS`, `LLM_DECIDE_EVERY`,
`MARKET_STIMULUS_EVERY/_FLOOR/_AMOUNT`, `MARKET_FEE_RATE`.

**Stripe** — `STRIPE_SECRET_KEY` (`sk_test_…`), `STRIPE_CURRENCY`, `STRIPE_TEST_PAYMENT_METHOD`.

**MPP / Tempo** — `MPP_ENABLED`, `MPP_SECRET_KEY`, `MPP_CURRENCY`, `MPP_RECIPIENT`, `TEMPO_PRIVATE_KEY`
(testnet account), `AGORA_SELF_URL`.

**Operator** — `AGORA_OPERATOR_TOKEN`.

> **Rate limits:** the LLM request rate ≈ `agents × 60 / (MARKET_TICK_SECONDS × LLM_DECIDE_EVERY)`.
> Raise `LLM_DECIDE_EVERY` / lower `LLM_MAX_CONCURRENCY` if the provider returns 429s.

---

## Payments

**Stripe** — on `BUY`, `stripe_helper.process_stripe_charge` creates a real test-mode `PaymentIntent`
(idempotency key per trade). On a scam, the buyer is refunded and the listing reopened. No key ⇒ mock IDs.

**MPP (Tempo testnet)** — on settlement, `mpp_helper.charge_for_settlement` runs the MPP **client** against
`GET /mpp/resource/{trade_id}`, completing a real **402 → Challenge → Credential → Receipt** loop; the
server records the on-chain receipt in the ledger. Requires the `pympp[tempo]` extra (installed by `uv sync`).

---

## Hermes operator

In `MODERATOR_MODE=hermes`, governance is run by an **external Hermes agent** using the `agora` skill
(scan → warn → freeze + periodic market-health reports) on a recurring cron.

- **Local:** `uv run python install_agora_skill.py` copies the skill into `~/.hermes/skills/agora`.
- **Docker (autonomous):** `docker compose up -d` — `hermes-bootstrap` seeds the model config, the skill,
  and a one-minute cron into the volume, then the `hermes` gateway runs hands-free. Re-seed with
  `docker compose down -v && docker compose up -d`.

Operator actions hit the token-protected `/moderator/*` endpoints.

---

## Dashboard

Four panels over the live WebSocket stream:

- **Operator** — model + skill in use, status, and the scan/warn/freeze/report feed.
- **Agents** — the trader swarm with balances and reputation.
- **Live Ledger** — every market event; Stripe/MPP rows expand (▾) to reveal full payment proof.
- **Settlements** — per-deal cards with outcome and Stripe / MPP IDs.

Demo controls in the header: **Reset** (reseed), **Turbo** (accelerate), **Market Live · Stop** (pause/resume),
**+ Spawn**, **Command**.

---

## Tests

```bash
uv run python -m pytest tests/        # or run a file directly with uv run python tests/<file>.py
```

---

## Notes & limitations

- Single-node **SQLite** (WAL). Fine for the demo; not horizontally scalable.
- Money paths (`atomic_buy`, verify) are transactional; the hot tick-path market writes are off-loaded to
  threads, but the low-frequency HTTP command-handler DB calls are still synchronous (acceptable for a demo).
- The repo ignores runtime state (`*.db*`, `.env`, `.hermes/`) and the internal `docs/` specs.
