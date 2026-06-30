"""
Hermes bootstrap — seeds the /opt/data volume so `docker compose up -d` needs
zero interactive steps.

Invoked explicitly via the interpreter (e.g. /opt/hermes/.venv/bin/python
/bootstrap.py) rather than through s6-overlay/entrypoint, so CRLF line endings
in the source do not break the shebang.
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


def write_env(env_path, api_key):
    """Write the model key to .env as mode 0600, owned by the gateway uid/gid."""
    with open(env_path, "w") as f:
        f.write(f"NVIDIA_API_KEY={api_key}\n")
    os.chmod(env_path, 0o600)
    try:
        os.chown(env_path, GATEWAY_UID, GATEWAY_GID)
    except (PermissionError, OSError):
        pass


def main():
    api_key = os.environ.get("LLM_API_KEY", "").strip()
    env_path = os.path.join(DATA, ".env")

    if os.path.exists(MARKER):
        # Reconcile a key supplied after the first bootstrap: if the .env never
        # got written (key absent at seed time) but one is present now, write it
        # so a key-then-restart isn't permanently skipped by the marker.
        if api_key and not os.path.exists(env_path):
            write_env(env_path, api_key)
            print("[bootstrap] Marker present but .env missing — wrote model key to .env (mode 0600).")
        else:
            print("[bootstrap] Volume already configured (.agora_bootstrapped present) — skipping.")
        return

    print("[bootstrap] First-time Agora operator setup — seeding volume...")

    # Bootstrapping without the skill must never report success: the seeded cron
    # job depends on it, so fail loudly before writing the completion marker.
    if not os.path.isdir(SKILL_SRC):
        raise SystemExit(
            f"[bootstrap] FATAL: agora skill source {SKILL_SRC} not found — "
            "is the /opt/agora-skill mount present? Aborting before marker write."
        )

    for d in ("cron", "skills", "logs", "memories", "sessions"):
        os.makedirs(os.path.join(DATA, d), exist_ok=True)

    config_path = os.path.join(DATA, "config.yaml")
    if not os.path.exists(config_path):
        # The API key is intentionally kept out of config.yaml (world-readable) and
        # lives only in the 0600 .env below.
        config_yaml = (
            "_config_version: 10\n"
            "model:\n"
            "  provider: custom\n"
            f"  model: {MODEL_ID}\n"
            f"  base_url: {BASE_URL}\n"
            "terminal:\n"
            "  backend: local\n"
            "tool_loop_guardrails:\n"
            "  hard_stop_enabled: true\n"
            "  hard_stop_after:\n"
            "    exact_failure: 5\n"
            "    idempotent_no_progress: 5\n"
            "fallback_model:\n"
            "  provider: custom\n"
            f"  model: {FALLBACK_MODEL}\n"
            f"  base_url: {BASE_URL}\n"
        )
        with open(config_path, "w") as f:
            f.write(config_yaml)
        print(f"[bootstrap] Seeded config.yaml -> {MODEL_ID}")

    # .env holds the model key (.env wins for API keys if both set).
    if api_key:
        write_env(env_path, api_key)
        print("[bootstrap] Wrote model key to .env (mode 0600)")
    else:
        print("[bootstrap] WARNING: LLM_API_KEY not set — operator will have no model credentials!")

    if not os.path.isdir(SKILL_DST):
        shutil.copytree(SKILL_SRC, SKILL_DST)
        print("[bootstrap] Installed agora-moderator skill -> /opt/data/skills/agora/")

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

    chown_tree(DATA, GATEWAY_UID, GATEWAY_GID)
    print("[bootstrap] Set ownership -> uid 10000")

    with open(MARKER, "w") as f:
        f.write("bootstrapped\n")
    try:
        os.chown(MARKER, GATEWAY_UID, GATEWAY_GID)
    except (PermissionError, OSError):
        pass

    print("[bootstrap] DONE — model + skill + cron seeded. Hermes operator is ready.")


if __name__ == "__main__":
    main()
