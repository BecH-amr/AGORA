import os
import urllib.request
import json
import sys

def main():
    base_url = os.environ["AGORA_BASE_URL"].rstrip("/")
    token = os.environ["AGORA_OPERATOR_TOKEN"]
    
    url = f"{base_url.rstrip('/')}/moderator/state"
    
    try:
        req = urllib.request.Request(url)
        req.add_header("X-Operator-Token", token)
        
        with urllib.request.urlopen(req) as response:
            if response.status == 200:
                data = json.loads(response.read().decode('utf-8'))
                print(json.dumps(data, indent=2))
                sys.exit(0)
            else:
                print(f"Error: Server returned status {response.status}", file=sys.stderr)
                sys.exit(1)
    except Exception as e:
        print(f"Error fetching market state: {e}", file=sys.stderr)
        sys.exit(1)

if __name__ == "__main__":
    main()
