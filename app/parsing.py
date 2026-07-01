import json
import logging
import re
from typing import Any

logger = logging.getLogger("agora_server")

_ACTION_RE = re.compile(
    r"(LIST|BUY|DELIVER|VERIFY|FREEZE)\s*\(\s*([^)]*)\)|(\bWAIT\b)",
    re.IGNORECASE,
)

# Literal arg names the model often echoes from the prompt menu (e.g. "LIST(price)")
# before stating its real decision. These are not valid arguments.
_ACTION_PLACEHOLDERS = {"price", "listing_id", "trade_id", "agent_id", "id", "args", "..."}


def parse_action(action_str: str) -> dict[str, Any] | None:
    if not action_str:
        return None
    text = action_str.strip().replace("`", "")  # drop code fences/backticks

    try:
        json_match = re.search(r"\{.*\}", text, re.DOTALL)
        if json_match:
            data = json.loads(json_match.group(0))
            if isinstance(data, dict) and "action" in data:
                verb = str(data["action"]).upper()
                if verb == "WAIT":
                    return {"action": "WAIT"}
                elif verb == "LIST" and "price" in data:
                    return {"action": "LIST", "price": float(data["price"])}
                elif verb == "BUY" and "listing_id" in data:
                    return {"action": "BUY", "listing_id": int(data["listing_id"])}
                elif verb == "DELIVER" and "trade_id" in data:
                    return {"action": "DELIVER", "trade_id": int(data["trade_id"])}
                elif verb == "VERIFY" and "trade_id" in data:
                    return {"action": "VERIFY", "trade_id": int(data["trade_id"])}
                elif verb == "FREEZE" and "agent_id" in data:
                    return {"action": "FREEZE", "agent_id": str(data["agent_id"])}
    except Exception as e:
        logger.debug(f"JSON parsing attempt failed: {e}")

    # Regex fallback (e.g. BUY(123)). Models frequently echo the prompt's literal menu
    # ("LIST(price) or WAIT") before stating their real decision at the END of the
    # response. So scan ALL matches: skip placeholder/non-numeric args, and keep the
    # LAST concrete (non-WAIT) action found. Fall back to WAIT only if that's all there is.
    chosen: dict[str, Any] | None = None
    saw_wait = False
    for m in _ACTION_RE.finditer(text):
        if m.group(3):  # bare WAIT
            saw_wait = True
            continue
        verb = m.group(1).upper()
        arg = m.group(2).strip()
        if arg.lower() in _ACTION_PLACEHOLDERS:
            continue  # echoed prompt example, not a real decision
        try:
            if verb == "LIST":
                chosen = {"action": "LIST", "price": float(arg)}
            elif verb == "BUY":
                chosen = {"action": "BUY", "listing_id": int(arg)}
            elif verb == "DELIVER":
                chosen = {"action": "DELIVER", "trade_id": int(arg)}
            elif verb == "VERIFY":
                chosen = {"action": "VERIFY", "trade_id": int(arg)}
            elif verb == "FREEZE":
                chosen = {"action": "FREEZE", "agent_id": arg}
        except (ValueError, IndexError):
            # Non-numeric/garbage arg for this match, keep scanning for a valid one.
            logger.debug(f"Skipping unparseable action match '{m.group(0)}'")
            continue

    if chosen is not None:
        return chosen
    if saw_wait:
        return {"action": "WAIT"}
    logger.warning(f"No valid action found in response: '{action_str}'")
    return None
