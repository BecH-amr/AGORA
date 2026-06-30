import asyncio
import httpx
import websockets
import json

async def test_live_feed():
    ws_url = "ws://127.0.0.1:8000/stream"
    seed_url = "http://127.0.0.1:8000/seed"
    
    print("Connecting to Agora WebSocket stream...")
    try:
        async with websockets.connect(ws_url) as websocket:
            print("WebSocket connected successfully!")
            
            # Post /seed request to populate and start market tick
            print("Sending POST /seed request to trigger agent initialization...")
            async with httpx.AsyncClient() as client:
                res = await client.post(seed_url)
                print(f"Seed Response: {res.status_code} - {res.json()}")
                
            print("\nListening to live market stream (10 seconds)...")
            
            async def receive_messages():
                try:
                    # Run loop to read events for 10 seconds
                    for _ in range(15):
                        msg = await asyncio.wait_for(websocket.recv(), timeout=5.0)
                        data = json.loads(msg)
                        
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
                except asyncio.TimeoutError:
                    print("Timeout waiting for WebSocket message.")
                except Exception as e:
                    print(f"Error reading message: {e}")
                    
            await receive_messages()
            
    except Exception as e:
        print(f"Failed to complete live feed verification: {e}")

if __name__ == "__main__":
    asyncio.run(test_live_feed())
