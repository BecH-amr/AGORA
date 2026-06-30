"""
Hermes bootstrap — seeds the /opt/data volume so `docker compose up -d` needs
ZERO interactive steps: no setup wizard, no TUI, no manual /cron add.

Run as root in a one-shot container; chowns everything to uid 10000 for the gateway.
Invoked explicitly via:  /opt/hermes/.venv/bin/python /bootstrap.py
(Python source is CRLF-safe when the interpreter is called directly.)
"""
import json
import os
import shutil
from datetime import datetime, timezone, timedelta

DATA = "/opt/data"
MARKER = os.path.join(DATA, ".agora_bootstrapped")
SKILL_SRC = "/opt/agora-skill"
SKILL_DST = os.path.join(DATA, "skills", "agora")
GATEWAY_UID = 10000
GATEWAY_GID = 10000

MODEL_ID = "nvidia/nemotron-3-ultra-550b-a55b"
FALLBACK_MODEL = "nvidia/llama-3.3-nemotron-super-49b-v1"
BASE_URL = "https://integrate.api.nvidia.com/v1"

CRON_PROMPT = (
    "You are the autonomous Agora market moderator. "
    "Inspect the current market state using the agora-moderator skill tools. "
    "Freeze any ACTIVE agent whose reputation is below 0.5 or who has 2+ failed "
    "token verifications. Give a clear one-sentence reason for each freeze. "
    "If the market is clean, respond with [SILENT]."
)


def chown_tree(path, uid, gid):
    """Recursively chown so the gateway (uid 10000) can read/write everything."""
    for root, dirs, files in os.walk(path):
        for target in [root] + [os.path.join(root, n) for n in dirs + files]:
            try:
                os.chown(target, uid, gid)
            except (PermissionError, OSError):
                pass


def main():
    if os.path.exists(MARKER):
        print("[bootstrap] Volume already configured (.agora_bootstrapped present) — skipping.")
        return

    print("[bootstrap] First-time Agora operator setup — seeding volume...")
    for d in ("cron", "skills", "logs", "memories", "sessions"):
        os.makedirs(os.path.join(DATA, d), exist_ok=True)

    api_key = os.environ.get("LLM_API_KEY", "").strip()

    # ── 1. config.yaml — model + safe defaults (everything else uses built-in defaults) ──
    config_path = os.path.join(DATA, "config.yaml")
    if not os.path.exists(config_path):
        key_line = f'  api_key: "{api_key}"\n' if api_key else ""
        config_yaml = (
            "_config_version: 10\n"
            "model:\n"
            "  provider: custom\n"
            f"  model: {MODEL_ID}\n"
            f"  base_url: {BASE_URL}\n"
            f"{key_line}"
            "terminal:\n"
            "  backend: local\n"
            "tool_loop_guardrails:\n"
            "  hard_stop_enabled: true\n"
            "  hard_stop_after:\n"
            "    exact_failure: 5\n"
            "    idempotent_no_progress: 5\n"
            f"fallback_model:\n"
            f"  provider: custom\n"
            f"  model: {FALLBACK_MODEL}\n"
            f"  base_url: {BASE_URL}\n"
            f"{key_line.replace('  ', '  ', 1) if key_line else ''}"
        )
        with open(config_path, "w") as f:
            f.write(config_yaml)
        print(f"[bootstrap] Seeded config.yaml -> {MODEL_ID}")

    # ── 2. .env — also stash the key here (.env wins for API keys if both set) ──
    env_path = os.path.join(DATA, ".env")
    if api_key:
        with open(env_path, "w") as f:
            f.write(f"NVIDIA_API_KEY={api_key}\n")
        os.chmod(env_path, 0o600)
        print("[bootstrap] Wrote model key to .env (mode 0600)")
    else:
        print("[bootstrap] WARNING: LLM_API_KEY not set — operator will have no model credentials!")

    # ── 3. Install the agora-moderator skill into the volume ──
    if not os.path.isdir(SKILL_DST) and os.path.isdir(SKILL_SRC):
        shutil.copytree(SKILL_SRC, SKILL_DST)
        print("[bootstrap] Installed agora-moderator skill -> /opt/data/skills/agora/")

    # ── 4. Seed the recurring cron job (every minute) ──
    cron_path = os.path.join(DATA, "cron", "jobs.json")
    if not os.path.exists(cron_path):
        now = datetime.now(timezone.utc)
        next_run = (now + timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        job = {
            "id": "agoramod0001",
            "name": "agora-mod",
            "prompt": CRON_PROMPT,
            "schedule": {"kind": "cron", "expr": "* * * * *", "display": "* * * * *"},
            "skills": ["agora-moderator"],
            "deliver": "local",
            "repeat": {"times": None, "completed": 0},
            "state": "scheduled",
            "enabled": True,
            "next_run_at": next_run,
            "last_run_at": None,
            "last_status": None,
            "created_at": stamp,
            "model": None,
            "provider": None,
            "script": None,
        }
        with open(cron_path, "w") as f:
            json.dump([job], f, indent=2)
        print("[bootstrap] Seeded cron job 'agora-mod' (every minute, deliver=local)")

    # ── 5. Fix ownership for the gateway (uid/gid 10000) ──
    chown_tree(DATA, GATEWAY_UID, GATEWAY_GID)
    print("[bootstrap] Set ownership -> uid 10000")

    # ── 6. Mark done (idempotent on re-run) ──
    with open(MARKER, "w") as f:
        f.write("bootstrapped\n")
    try:
        os.chown(MARKER, GATEWAY_UID, GATEWAY_GID)
    except (PermissionError, OSError):
        pass

    print("[bootstrap] DONE — model + skill + cron seeded. Hermes operator is ready.")


if __name__ == "__main__":
    main()
