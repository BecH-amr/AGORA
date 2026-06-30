"""
verify_stack.py — One-shot check that the REAL hackathon stack works end-to-end:
  1. NVIDIA Nemotron 3 Ultra returns a parseable action (not a truncated think-block,
     and in the 'content' field that main.py actually reads).
  2. Stripe test-mode can create a real PaymentIntent.

Run:   ./.venv/Scripts/python.exe verify_stack.py
Reads config from .env. No secrets are printed (keys are masked).
The action regex mirrors _ACTION_RE in main.py so this tests the real parse path.
"""
import os
import re
import time
import httpx
from dotenv import load_dotenv

load_dotenv()

# Mirrors _ACTION_RE in main.py
_ACTION_RE = re.compile(
    r"(LIST|BUY|DELIVER|VERIFY|REPORT|FREEZE|SCORE)\s*\(\s*([^)]*)\)|(\bWAIT\b)",
    re.IGNORECASE,
)

GREEN, RED, YEL, RST = "\033[92m", "\033[91m", "\033[93m", "\033[0m"
def ok(m):   print(f"{GREEN}[PASS]{RST} {m}")
def bad(m):  print(f"{RED}[FAIL]{RST} {m}")
def warn(m): print(f"{YEL}[WARN]{RST} {m}")

def mask(key):
    return f"{key[:7]}...{key[-4:]}" if key and len(key) > 12 else "(missing)"


def test_llm() -> bool:
    print("\n=== 1. NVIDIA Nemotron 3 Ultra ===")
    api_key = os.getenv("LLM_API_KEY")
    base = (os.getenv("LLM_API_BASE") or "").rstrip("/")
    model = os.getenv("LLM_MODEL") or ""
    if not api_key:
        bad("LLM_API_KEY missing in .env")
        return False
    print(f"  key={mask(api_key)}  base={base}  model={model}")

    system = ("You are a buyer agent. Reply with EXACTLY one action and nothing else: "
              "BUY(listing_id), VERIFY(trade_id), or WAIT.")
    user = ("Open Listings:\n"
            "Listing ID: 4, Seller: MM_Seller_1, Price: $11.00\n"
            "Choose an action.")
    payload = {
        "model": model,
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": user}],
        "temperature": 0.2,
        "max_tokens": 1024,
    }
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    try:
        t0 = time.time()
        r = httpx.post(f"{base}/chat/completions", json=payload, headers=headers, timeout=90.0)
        dt = time.time() - t0
    except Exception as e:
        bad(f"Request error: {e}")
        return False

    if r.status_code != 200:
        bad(f"HTTP {r.status_code}: {r.text[:300]}")
        if r.status_code == 401:
            warn("401 = bad/expired key.")
        elif r.status_code == 404:
            warn("404 = wrong model id or base URL.")
        elif r.status_code == 429:
            warn("429 = rate limited (the throttle in Fix 1 keeps you under this in the app).")
        return False

    data = r.json()
    choices = data.get("choices")
    if not choices:
        bad("HTTP 200 but response envelope has no 'choices'.")
        return False
    msg = choices[0].get("message")
    if not msg:
        bad("HTTP 200 but first choice has no 'message'.")
        return False
    content = (msg.get("content") or "").strip()
    reasoning = (msg.get("reasoning_content") or "").strip()
    usage = data.get("usage", {})
    print(f"  HTTP 200 in {dt:.1f}s  tokens: {usage}")
    if reasoning:
        print(f"  reasoning_content (preview): {reasoning[:120]!r}")
    print(f"  content: {content[:200]!r}")

    m = _ACTION_RE.search(content.replace("`", ""))
    if m:
        ok(f"Action parsed from content: {m.group(0)}  -> real model answering, not mock.")
        return True

    # Action not in content — common with reasoning models that split the fields.
    if reasoning and _ACTION_RE.search(reasoning):
        bad("Action is in 'reasoning_content', NOT 'content'.")
        warn("main.py reads only message['content'] -> it would MISS this. Either read "
             "reasoning_content too, or disable thinking for action selection.")
        return False

    bad("HTTP 200 but no parseable action found.")
    warn("Inspect the content/reasoning above. If content is empty, reasoning ate the "
         "budget — raise max_tokens further or turn thinking off.")
    return False


def test_stripe() -> bool:
    print("\n=== 2. Stripe test-mode PaymentIntent ===")
    key = os.getenv("STRIPE_SECRET_KEY")
    if not key:
        bad("STRIPE_SECRET_KEY missing in .env")
        return False
    print(f"  key={mask(key)}")
    if key.startswith("pk_"):
        bad("This is a PUBLISHABLE key (pk_...). You need the SECRET key (sk_test_...).")
        warn("Stripe dashboard -> Developers -> API keys -> Secret key -> Reveal.")
        return False
    if key.startswith("sk_live_"):
        warn("This is a LIVE key — refusing to charge. Use sk_test_... for the hackathon.")
        return False
    if not key.startswith("sk_test_"):
        warn("Unexpected key prefix; attempting anyway.")

    try:
        import stripe
        stripe.api_key = key
        pi = stripe.PaymentIntent.create(
            amount=500, currency="usd", payment_method="pm_card_visa", confirm=True,
            automatic_payment_methods={"enabled": True, "allow_redirects": "never"},
            metadata={"source": "verify_stack"},
        )
        ok(f"PaymentIntent {pi.id} status={pi.status}")
        return pi.status in ("succeeded", "requires_capture")
    except Exception as e:
        bad(f"Stripe error: {e}")
        return False


if __name__ == "__main__":
    print("Agora stack verification")
    llm_ok = test_llm()
    stripe_ok = test_stripe()
    print("\n=== Summary ===")
    print(f"  LLM (Nemotron):  {'PASS' if llm_ok else 'FAIL'}")
    print(f"  Stripe:          {'PASS' if stripe_ok else 'FAIL'}")
    if llm_ok and stripe_ok:
        print(f"\n{GREEN}Real stack is live — safe to demo on real model + real Stripe.{RST}")
    else:
        print(f"\n{YEL}Fix the FAIL(s) above before relying on the real stack.{RST}")
