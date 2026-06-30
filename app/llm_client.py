import asyncio
import logging
import random
import re

import httpx

from .config import (
    LLM_API_BASE,
    LLM_API_KEY,
    LLM_FALLBACK_MODEL,
    LLM_MAX_CONCURRENCY,
    LLM_MAX_RETRIES,
    LLM_MAX_TOKENS,
    LLM_MODEL,
    LLM_RETRY_DELAY,
    LLM_TEMPERATURE,
    LLM_TIMEOUT,
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("llm_client")

_TRADE_ID_RE = r"Trade ID:\s*(\d+)"


class LLMClient:
    def __init__(self):
        self.api_key = LLM_API_KEY
        self.api_base = LLM_API_BASE
        self.model = LLM_MODEL
        self.semaphore = asyncio.Semaphore(LLM_MAX_CONCURRENCY)

        if not self.api_key:
            logger.warning("No LLM_API_KEY or OPENAI_API_KEY found. Running in MOCK/SIMULATION mode.")

    async def _try_model(self, model: str, system_prompt: str, user_prompt: str) -> str:
        """Single attempt against one model. Returns content or raises."""
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": LLM_TEMPERATURE,
            "max_tokens": LLM_MAX_TOKENS,
        }
        url = f"{self.api_base.rstrip('/')}/chat/completions"
        async with httpx.AsyncClient(timeout=LLM_TIMEOUT) as client:
            response = await client.post(url, json=payload, headers=headers)
            response.raise_for_status()
            data = response.json()
            msg = data["choices"][0]["message"]
            content = (msg.get("content") or "").strip()
            if not content:
                content = (msg.get("reasoning_content") or "").strip()
            return content

    async def prompt_agent_decision(self, system_prompt: str, user_prompt: str) -> str:
        """
        Sends agent system prompt and market state description to the LLM.
        Returns a command string (e.g. "BUY(5)").
        Tries primary model -> fallback model -> mock.
        """
        if not self.api_key:
            return self._mock_decision(system_prompt, user_prompt)

        last_err = None
        async with self.semaphore:
            models = [self.model]
            if self.model != LLM_FALLBACK_MODEL:
                models.append(LLM_FALLBACK_MODEL)

            for model in models:
                for attempt in range(LLM_MAX_RETRIES):
                    try:
                        if attempt > 0:
                            await asyncio.sleep(LLM_RETRY_DELAY * (2 ** (attempt - 1)) + random.uniform(0, 0.5))
                        return await self._try_model(model, system_prompt, user_prompt)
                    except Exception as e:
                        last_err = e
                        logger.warning(f"LLM [{model}] attempt {attempt + 1} failed: {e}")
                if len(models) > 1:
                    logger.warning(f"Model {model} exhausted — trying next fallback")

        logger.error(
            "LLM API FAILED for all models (%s). FALLING BACK TO MOCK DECISIONS.",
            last_err,
        )
        return self._mock_decision(system_prompt, user_prompt)

    def _mock_decision(self, system_prompt: str, user_prompt: str) -> str:
        """
        Mock LLM decisions in the absence of an API key to guarantee a runnable demo spine.
        Parses prompts for buyer/seller role and outputs a valid action from the fixed set.
        """
        # Determine role from system prompt
        is_buyer = "buyer" in system_prompt.lower()
        is_seller = "seller" in system_prompt.lower()
        is_moderator = "moderator" in system_prompt.lower()

        # Check if this is a user command steering prompt
        if "User Instruction:" in user_prompt:
            instr_match = re.search(r"User Instruction:\s*'([^']+)'", user_prompt)
            if instr_match:
                instruction = instr_match.group(1).lower()

                # Command: BUY
                if "buy" in instruction:
                    # Find open listings
                    listings = re.findall(
                        r"Listing ID:\s*(\d+),\s*Seller:\s*[^,]+,\s*Price:\s*\$(\d+\.\d+)", user_prompt
                    )
                    if listings:
                        # Find the cheapest
                        cheapest_listing = min(listings, key=lambda item: float(item[1]))
                        return f"BUY({cheapest_listing[0]})"

                # Command: LIST
                elif "list" in instruction or "sell" in instruction:
                    # Extract price if present
                    price_match = re.search(r"\b(\d+)\b", instruction)
                    price = float(price_match.group(1)) if price_match else 20.0
                    return f"LIST({price})"

                # Command: DELIVER
                elif "deliver" in instruction or "send" in instruction:
                    # Find trade ID
                    trade_match = re.search(_TRADE_ID_RE, user_prompt)
                    if trade_match:
                        return f"DELIVER({trade_match.group(1)})"

                # Command: VERIFY
                elif "verify" in instruction or "check" in instruction:
                    # Find trade ID
                    trade_match = re.search(_TRADE_ID_RE, user_prompt)
                    if trade_match:
                        return f"VERIFY({trade_match.group(1)})"

                return "WAIT"

        # Simple string scanning of user_prompt for market state context
        if is_buyer:
            # If there's a trade needing verification, verify it
            if "Trade needing verification:" in user_prompt:
                # Find the trade ID in the prompt
                match = re.search(_TRADE_ID_RE, user_prompt)
                if match:
                    return f"VERIFY({match.group(1)})"
            # If there is an open listing, buy it
            if "Open Listings" in user_prompt:
                # Find listing IDs
                matches = re.findall(r"Listing ID:\s*(\d+)", user_prompt)
                if matches:
                    return f"BUY({matches[0]})"
            return "WAIT"

        elif is_seller:
            # If there's an active trade needing delivery, deliver
            if "Trade needing delivery:" in user_prompt:
                match = re.search(_TRADE_ID_RE, user_prompt)
                if match:
                    # Honest or scammer? The engine will dictate what token gets passed, but LLM outputs command
                    return f"DELIVER({match.group(1)})"
            # If no open listing, create one
            if "You have no active listings" in user_prompt or "Your active listings: []" in user_prompt:
                price = round(random.uniform(10.0, 25.0), 2)
                return f"LIST({price})"
            return "WAIT"

        elif is_moderator:
            # Check for suspicious agents
            if "Suspicious agents:" in user_prompt:
                match = re.search(r"Agent ID:\s*(\w+)", user_prompt)
                if match:
                    return f"FREEZE({match.group(1)})"
            return "WAIT"

        return "WAIT"
