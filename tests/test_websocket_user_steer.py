import asyncio
import httpx
import websockets
import json

async def test_steerable_agent():
    ws_url = "ws://127.0.0.1:8000/stream"
    seed_url = "http://127.0.0.1:8000/seed"
    cmd_url = "http://127.0.0.1:8000/agents/command"
    
    print("Connecting to Agora WebSocket stream...")
    try:
        async with websockets.connect(ws_url) as websocket:
            print("WebSocket connected!")
            
            print("Sending POST /seed to reset and start simulation...")
            async with httpx.AsyncClient() as client:
                res = await client.post(seed_url)
                print(f"Seed Response: {res.status_code}")
                
                # Start steering integration test immediately
                
            print("\nWaiting for an open listing to appear in the market...")
            
            # Wait for listing to appear
            listing_id = None
            async for msg in websocket:
                data = json.loads(msg)
                if data["type"] == "action" and data["action"].startswith("LIST"):
                    # Extract listing ID by calling /state
                    async with httpx.AsyncClient() as client:
                        state_res = await client.get("http://127.0.0.1:8000/state")
                        listings = state_res.json()["listings"]
                        if listings:
                            listing_id = listings[0]["id"]
                            print(f"Found active listing: #{listing_id} @ ${listings[0]['price']:.2f}")
                            break
                            
            if not listing_id:
                print("No listing found. Aborting test.")
                return
                
            # Send steering command
            user_instruction = "buy the cheapest license token"
            print(f"\nSending command to Agent_User_Steerable: '{user_instruction}'...")
            
            async with httpx.AsyncClient(timeout=30.0) as client:
                cmd_res = await client.post(cmd_url, json={
                    "agent_id": "Agent_User_Steerable",
                    "command": user_instruction
                })
                print(f"Command response received: {cmd_res.status_code} - {cmd_res.json()}")
                
            print("\nMonitoring Command Console logs & Stripe events (10 seconds)...")
            
            start_time = asyncio.get_event_loop().time()
            while asyncio.get_event_loop().time() - start_time < 10.0:
                try:
                    msg = await asyncio.wait_for(websocket.recv(), timeout=1.0)
                    data = json.loads(msg)
                    
                    if data["type"] == "command_log" and data["agent_id"] == "Agent_User_Steerable":
                        print(f"[Console Desk Log] {data['message']}")
                    elif data["type"] == "stripe_payment":
                        print(f"[Stripe Success] Trade #{data['trade_id']}: Charge of ${data['amount']:.2f} settled. ID: {data['stripe_payment_id']}")
                    elif data["type"] == "action" and data["agent_id"] == "Agent_User_Steerable":
                        print(f"[User Agent Action] {data['action']} -> {data['detail']}")
                except asyncio.TimeoutError:
                    continue
                except Exception as e:
                    print(f"Error: {e}")
                    
    except Exception as e:
        print(f"Failed to verify steerable agent: {e}")

if __name__ == "__main__":
    asyncio.run(test_steerable_agent())
