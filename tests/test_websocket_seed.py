import asyncio
import httpx
import websockets
import json

OVERALL_DEADLINE = 15.0


async def test_live_feed():
    ws_url = "ws://127.0.0.1:8000/stream"
    seed_url = "http://127.0.0.1:8000/seed"

    async with websockets.connect(ws_url) as websocket:
        async with httpx.AsyncClient() as client:
            res = await client.post(seed_url)
            assert res.status_code == 200, f"/seed returned {res.status_code}"

        events_seen = 0
        start_time = asyncio.get_event_loop().time()
        while asyncio.get_event_loop().time() - start_time < OVERALL_DEADLINE:
            remaining = OVERALL_DEADLINE - (asyncio.get_event_loop().time() - start_time)
            try:
                msg = await asyncio.wait_for(websocket.recv(), timeout=min(5.0, max(0.1, remaining)))
            except asyncio.TimeoutError:
                continue
            data = json.loads(msg)
            events_seen += 1

            if data["type"] == "action":
                print(f"[Action] {data['agent_id']}: {data['action']} -> {data['detail']}")
            elif data["type"] == "stripe_payment":
                print(f"[Stripe Payment] Trade #{data['trade_id']} of ${data['amount']:.2f} processed. ID: {data['stripe_payment_id']}")
            elif data["type"] == "stripe_refund":
                print(f"[Stripe Refund] Trade #{data['trade_id']} of ${data['amount']:.2f} refunded. ID: {data['stripe_refund_id']}")
            elif data["type"] == "spawn":
                print(f"[Spawn] Deployed {data['role']} {data['agent_id']} with ${data['balance']:.2f}")
            else:
                print(f"[Event] {data}")

            # One real stream event after /seed is enough to prove the feed is live.
            break

        assert events_seen > 0, (
            f"No stream event arrived within {OVERALL_DEADLINE}s after /seed."
        )

if __name__ == "__main__":
    asyncio.run(test_live_feed())
