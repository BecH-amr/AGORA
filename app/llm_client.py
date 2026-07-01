import asyncio
import logging
import random
import re

import httpx

from .config import (
    LLM_API_BASE,
    LLM_API_KEY,
    LLM_COST_PER_1M_TOKENS,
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
        self.total_prompt_tokens = 0
        self.total_completion_tokens = 0
        self.total_calls = 0

        if not self.api_key:
            logger.warning("No LLM_API_KEY or OPENAI_API_KEY found. Running in MOCK/SIMULATION mode.")

    def cost_usd(self) -> float:
        """Estimated inference spend so far, blended $/1M tokens from config."""
        tokens = self.total_prompt_tokens + self.total_completion_tokens
        return tokens / 1_000_000 * LLM_COST_PER_1M_TOKENS

    def reset_usage(self) -> None:
        self.total_prompt_tokens = 0
        self.total_completion_tokens = 0
        self.total_calls = 0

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
            usage = data.get("usage") or {}
            self.total_prompt_tokens += usage.get("prompt_tokens", 0) or 0
            self.total_completion_tokens += usage.get("completion_tokens", 0) or 0
            self.total_calls += 1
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
        is_buyer = "buyer" in system_prompt.lower()
        is_seller = "seller" in system_prompt.lower()
        is_moderator = "moderator" in system_prompt.lower()

        if "User Instruction:" in user_prompt:
            instr_match = re.search(r"User Instruction:\s*'([^']+)'", user_prompt)
            if instr_match:
                instruction = instr_match.group(1).lower()

                if "buy" in instruction:
                    listings = re.findall(
                        r"Listing ID:\s*(\d+),\s*Seller:\s*[^,]+,\s*Price:\s*\$(\d+\.\d+)", user_prompt
                    )
                    if listings:
                        cheapest_listing = min(listings, key=lambda item: float(item[1]))
                        return f"BUY({cheapest_listing[0]})"

                elif "list" in instruction or "sell" in instruction:
                    price_match = re.search(r"\b(\d+)\b", instruction)
                    price = float(price_match.group(1)) if price_match else 20.0
                    return f"LIST({price})"

                elif "deliver" in instruction or "send" in instruction:
                    trade_match = re.search(_TRADE_ID_RE, user_prompt)
                    if trade_match:
                        return f"DELIVER({trade_match.group(1)})"

                elif "verify" in instruction or "check" in instruction:
                    trade_match = re.search(_TRADE_ID_RE, user_prompt)
                    if trade_match:
                        return f"VERIFY({trade_match.group(1)})"

                return "WAIT"

        if is_buyer:
            if "Trade needing verification:" in user_prompt:
                match = re.search(_TRADE_ID_RE, user_prompt)
                if match:
                    return f"VERIFY({match.group(1)})"
            if "Open Listings" in user_prompt:
                matches = re.findall(r"Listing ID:\s*(\d+)", user_prompt)
                if matches:
                    return f"BUY({matches[0]})"
            return "WAIT"

        elif is_seller:
            if "Trade needing delivery:" in user_prompt:
                match = re.search(_TRADE_ID_RE, user_prompt)
                if match:
                    return f"DELIVER({match.group(1)})"
            if "You have no active listings" in user_prompt or "Your active listings: []" in user_prompt:
                price = round(random.uniform(10.0, 25.0), 2)
                return f"LIST({price})"
            return "WAIT"

        elif is_moderator:
            if "Suspicious agents:" in user_prompt:
                match = re.search(r"Agent ID:\s*(\w+)", user_prompt)
                if match:
                    return f"FREEZE({match.group(1)})"
            return "WAIT"

        return "WAIT"
