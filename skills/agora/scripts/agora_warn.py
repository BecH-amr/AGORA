import os
import sys
import json
import urllib.request
import argparse


def require_env(name):
    try:
        return os.environ[name]
    except KeyError:
        print(f"Error: missing required environment variable {name}", file=sys.stderr)
        sys.exit(1)


def main():
    p = argparse.ArgumentParser(description="Issue an escalation warning to an agent in Agora.")
    p.add_argument("--agent_id", required=True, help="ID of the agent to warn.")
    p.add_argument("--reason", required=True, help="Reason for the warning.")
    a = p.parse_args()

    base = require_env("AGORA_BASE_URL").rstrip("/")
    token = require_env("AGORA_OPERATOR_TOKEN")

    payload = {"agent_id": a.agent_id, "reason": a.reason}
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(f"{base}/moderator/warn", data=data, method="POST")
    req.add_header("X-Operator-Token", token)
    req.add_header("Content-Type", "application/json")

    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            print(json.dumps(json.loads(r.read().decode("utf-8")), indent=2))
            sys.exit(0)
    except Exception as e:
        print(f"Error issuing warning: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
