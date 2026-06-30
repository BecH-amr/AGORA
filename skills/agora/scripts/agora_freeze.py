import os
import urllib.request
import json
import sys
import argparse

def main():
    parser = argparse.ArgumentParser(description="Freeze a target agent in Agora.")
    parser.add_argument("--agent_id", required=True, help="ID of the agent to freeze.")
    parser.add_argument("--reason", default="Suspicious behavior", help="Reason for freezing the agent.")
    args = parser.parse_args()
    
    try:
        base_url = os.environ["AGORA_BASE_URL"].rstrip("/")
        token = os.environ["AGORA_OPERATOR_TOKEN"]
    except KeyError as e:
        print(f"Error: missing required environment variable {e.args[0]}", file=sys.stderr)
        sys.exit(1)

    url = f"{base_url.rstrip('/')}/moderator/freeze"
    payload = {
        "agent_id": args.agent_id,
        "reason": args.reason,
        "actor": "Hermes Operator"
    }
    
    try:
        data_bytes = json.dumps(payload).encode('utf-8')
        req = urllib.request.Request(url, data=data_bytes, method='POST')
        req.add_header("X-Operator-Token", token)
        req.add_header("Content-Type", "application/json")
        
        with urllib.request.urlopen(req, timeout=15) as response:
            if response.status == 200:
                res = json.loads(response.read().decode('utf-8'))
                print(json.dumps(res, indent=2))
                sys.exit(0)
            else:
                print(f"Error: Server returned status {response.status}", file=sys.stderr)
                sys.exit(1)
    except Exception as e:
        print(f"Error executing freeze: {e}", file=sys.stderr)
        sys.exit(1)

if __name__ == "__main__":
    main()
