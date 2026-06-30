import asyncio
import httpx
import websockets
import json

async def test_moderator_freeze():
    ws_url = "ws://127.0.0.1:8000/stream"
    seed_url = "http://127.0.0.1:8000/seed"
    
    print("Connecting to Agora WebSocket stream...")
    try:
        async with websockets.connect(ws_url) as websocket:
            print("WebSocket connected!")
            
            print("Sending POST /seed to reset and start simulation...")
            async with httpx.AsyncClient() as client:
                res = await client.post(seed_url)
                print(f"Seed Response: {res.status_code}")
                
            print("\nMonitoring market stream for verification failures and moderator freezes (45 seconds)...")
            
            scams_detected = 0
            scammer_frozen = False
            
            # Read messages in loop
            start_time = asyncio.get_event_loop().time()
            while asyncio.get_event_loop().time() - start_time < 45.0:
                try:
                    msg = await asyncio.wait_for(websocket.recv(), timeout=1.0)
                    data = json.loads(msg)
                    
                    if data["type"] == "action":
                        print(f"[Action] {data['agent_id']}: {data['action']} -> {data['detail']}")
                        if "Verification failed" in data['detail']:
                            scams_detected += 1
                        if "FREEZE" in data['action']:
                            scammer_frozen = True
                            print("\nSUCCESS: Moderator has frozen the scammer agent! Emergent governance verified.")
                            break
                    elif data["type"] == "stripe_refund":
                        print(f"[Stripe Refund] Trade #{data['trade_id']} of ${data['amount']:.2f} refunded.")
                except asyncio.TimeoutError:
                    continue
                except Exception as e:
                    print(f"Error: {e}")
                    
            if not scammer_frozen:
                print(f"\nFinished monitoring. Scams detected: {scams_detected}. Scammer frozen: {scammer_frozen}")
                
    except Exception as e:
        print(f"Failed to verify moderator freeze: {e}")

if __name__ == "__main__":
    asyncio.run(test_moderator_freeze())
