import asyncio
import httpx
import websockets
import json

WS_URL = "ws://127.0.0.1:8000/stream"
SEED_URL = "http://127.0.0.1:8000/seed"
CMD_URL = "http://127.0.0.1:8000/agents/command"
STATE_URL = "http://127.0.0.1:8000/state"
STEERED_AGENT = "Agent_User_Steerable"

# Overall deadline for the whole steering flow so a quiet/broken market
# cannot hang the test forever.
OVERALL_DEADLINE_S = 15.0
LISTING_WAIT_S = 8.0
DOWNSTREAM_WAIT_S = 10.0


async def test_steerable_agent():
    deadline = asyncio.get_event_loop().time() + OVERALL_DEADLINE_S

    def remaining():
        return deadline - asyncio.get_event_loop().time()

    async with websockets.connect(WS_URL) as websocket:
        async with httpx.AsyncClient() as client:
            res = await client.post(SEED_URL)
            assert res.status_code == 200, f"/seed failed: HTTP {res.status_code}"

        # Wait for an open listing to appear, bounded by both a per-phase
        # timeout and the overall deadline.
        listing_id = None
        listing_budget = min(LISTING_WAIT_S, remaining())
        listing_deadline = asyncio.get_event_loop().time() + listing_budget
        while listing_id is None:
            wait = listing_deadline - asyncio.get_event_loop().time()
            if wait <= 0:
                break
            msg = await asyncio.wait_for(websocket.recv(), timeout=wait)
            data = json.loads(msg)
            if data["type"] == "action" and data["action"].startswith("LIST"):
                async with httpx.AsyncClient() as client:
                    state_res = await client.get(STATE_URL)
                listings = state_res.json()["listings"]
                if listings:
                    listing_id = listings[0]["id"]
                    print(f"Found active listing: #{listing_id} @ ${listings[0]['price']:.2f}")

        assert listing_id is not None, "No open listing appeared within the time budget"

        user_instruction = "buy the cheapest license token"
        async with httpx.AsyncClient(timeout=min(30.0, max(1.0, remaining()))) as client:
            cmd_res = await client.post(CMD_URL, json={
                "agent_id": STEERED_AGENT,
                "command": user_instruction,
            })
        assert cmd_res.status_code == 200, (
            f"/agents/command failed: HTTP {cmd_res.status_code} - {cmd_res.text[:300]}"
        )
        print(f"Command accepted: {cmd_res.status_code} - {cmd_res.json()}")

        # Require at least one downstream event attributable to the steered
        # agent (command_log / action / payment) before declaring success.
        observed = False
        downstream_budget = min(DOWNSTREAM_WAIT_S, max(0.0, remaining()))
        downstream_deadline = asyncio.get_event_loop().time() + downstream_budget
        while not observed:
            wait = downstream_deadline - asyncio.get_event_loop().time()
            if wait <= 0:
                break
            try:
                msg = await asyncio.wait_for(websocket.recv(), timeout=wait)
            except asyncio.TimeoutError:
                break
            data = json.loads(msg)
            if data["type"] == "command_log" and data.get("agent_id") == STEERED_AGENT:
                print(f"[Console Desk Log] {data['message']}")
                observed = True
            elif data["type"] == "stripe_payment":
                print(f"[Stripe Success] Trade #{data['trade_id']}: "
                      f"${data['amount']:.2f} settled. ID: {data['stripe_payment_id']}")
                observed = True
            elif data["type"] == "action" and data.get("agent_id") == STEERED_AGENT:
                print(f"[User Agent Action] {data['action']} -> {data['detail']}")
                observed = True

        assert observed, (
            f"No downstream event from {STEERED_AGENT} observed after steering command"
        )


if __name__ == "__main__":
    asyncio.run(test_steerable_agent())
