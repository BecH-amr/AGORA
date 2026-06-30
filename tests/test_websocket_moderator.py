import asyncio
import httpx
import websockets
import json

OVERALL_DEADLINE = 45.0


async def test_moderator_freeze():
    ws_url = "ws://127.0.0.1:8000/stream"
    seed_url = "http://127.0.0.1:8000/seed"

    async with websockets.connect(ws_url) as websocket:
        async with httpx.AsyncClient() as client:
            res = await client.post(seed_url)
            assert res.status_code == 200, f"/seed returned {res.status_code}"

        scams_detected = 0
        scammer_frozen = False

        start_time = asyncio.get_event_loop().time()
        while asyncio.get_event_loop().time() - start_time < OVERALL_DEADLINE:
            try:
                msg = await asyncio.wait_for(websocket.recv(), timeout=1.0)
            except asyncio.TimeoutError:
                continue
            data = json.loads(msg)

            if data["type"] == "action":
                print(f"[Action] {data['agent_id']}: {data['action']} -> {data['detail']}")
                if "Verification failed" in data["detail"]:
                    scams_detected += 1
                if "FREEZE" in data["action"]:
                    scammer_frozen = True
                    print("Moderator froze the scammer agent; emergent governance verified.")
                    break
            elif data["type"] == "stripe_refund":
                print(f"[Stripe Refund] Trade #{data['trade_id']} of ${data['amount']:.2f} refunded.")

        assert scammer_frozen, (
            f"No FREEZE / scammer-frozen event observed within {OVERALL_DEADLINE}s "
            f"(scams detected: {scams_detected})."
        )


if __name__ == "__main__":
    asyncio.run(test_moderator_freeze())
