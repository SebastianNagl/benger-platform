"""
Shared Grok (xAI) service implementation.

Provides integration with xAI's Grok models including:
- Grok-2, Grok-3, Grok-4
- Support for chat completions and structured output via OpenAI-compatible API
"""

import json
import logging
import os
import random
import time
from datetime import datetime
from functools import wraps
from typing import Any, Dict, Optional

import aiohttp

from .base_service import (
    BaseAIService,
    classify_retryable,
    continuation_turns,
    derive_refusal,
    derive_truncated,
    require_model_name,
)
from .request_capture import record_request
from . import tool_calls
from .provider_capabilities import model_supports_seed
from .reasoning import chat_completion_reasoning
from .response_validator import ResponseValidator

logger = logging.getLogger(__name__)


def retry_with_exponential_backoff(
    max_retries: int = 5,
    base_delay: float = 2.0,
    max_delay: float = 60.0,
    exponential_base: float = 2.0,
    jitter: bool = True
):
    """Decorator for exponential backoff retry on rate limit errors."""
    def decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            retries = 0
            while True:
                try:
                    return func(*args, **kwargs)
                except Exception as e:
                    error_str = str(e).lower()
                    is_rate_limit = "429" in error_str or "rate limit" in error_str
                    # Back off only on what the shared classifier deems retryable:
                    # an exhausted quota is a 429 that no wait fixes.
                    backs_off = is_rate_limit and classify_retryable(e)

                    if not backs_off or retries >= max_retries:
                        raise

                    delay = min(base_delay * (exponential_base ** retries), max_delay)
                    if jitter:
                        delay = delay * (0.5 + random.random())

                    logger.warning(
                        f"Rate limit hit, retry {retries + 1}/{max_retries} in {delay:.1f}s"
                    )
                    time.sleep(delay)
                    retries += 1
        return wrapper
    return decorator


class GrokService(BaseAIService):
    COST_PROVIDER = "grok"
    """Service for handling xAI Grok API interactions"""

    SUPPORTS_TOOL_CALLS = True

    # Display names of the catalog's Grok rows -> API ids. Any other name is
    # sent as given (``MODEL_MAPPING.get(name, name)``), so an id needs no
    # entry. xAI retired every Grok 2, Grok 3 and Grok 4.0/4.1 id on
    # 2026-05-15 (its retired slugs are answered by grok-4.3 at grok-4.3
    # rates), so none is listed.
    MODEL_MAPPING = {
        "Grok 4.7": "grok-4.7",
        "Grok 4.6": "grok-4.6",
        "Grok 4.5": "grok-4.5",
        "Grok 4.3": "grok-4.3",
    }

    def __init__(self, api_key: Optional[str] = None):
        """
        Initialize Grok service.

        Args:
            api_key: xAI API key (optional, defaults to XAI_API_KEY env var)
        """
        self.api_key = api_key or os.getenv("XAI_API_KEY") or os.getenv("GROK_API_KEY")
        self.base_url = "https://api.x.ai/v1"
        super().__init__(self.api_key)

    def _initialize_client(self):
        """Initialize the xAI Grok client."""
        if not self.api_key:
            logger.debug(
                "Global XAI_API_KEY not set - will use user-specific keys"
            )
            self.client = None
        else:
            # xAI uses OpenAI-compatible API, so we just need the API key
            self.client = True  # Flag to indicate we have API key
            logger.info("Grok client initialized")

    def is_available(self) -> bool:
        """Check if Grok service is available (API key set)"""
        return self.client != None

    @retry_with_exponential_backoff(max_retries=5, base_delay=2.0)
    def generate(
        self,
        prompt: str,
        system_prompt: str = "",
        model_name: Optional[str] = None,
        max_tokens: int = 1500,
        temperature: float = 0.0,
        **kwargs
    ) -> Dict[str, Any]:
        """
        Generate a response using xAI Grok API.

        Args:
            prompt: User prompt
            system_prompt: System instructions
            model_name: Grok model to use
            max_tokens: Maximum response tokens
            temperature: Response creativity (0.0-1.0)
            **kwargs: Additional parameters

        Returns:
            Dict with response data including content, metadata, and usage stats
        """
        model_name = require_model_name(model_name, "Grok")
        import asyncio
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            return loop.run_until_complete(
                self._generate_async(prompt, system_prompt, model_name, max_tokens, temperature, **kwargs)
            )
        finally:
            loop.close()

    async def _generate_async(
        self,
        prompt: str,
        system_prompt: str = "",
        model_name: Optional[str] = None,
        max_tokens: int = 1500,
        temperature: float = 0.0,
        **kwargs
    ) -> Dict[str, Any]:
        """Async implementation of generate."""
        model_name = require_model_name(model_name, "Grok")
        requested_seed = kwargs.get("seed", 42)

        canned = self._tool_turn_preflight(model_name, max_tokens, temperature, kwargs)
        if canned is not None:
            return canned

        # E2E Test Mode: Return mock response
        if os.getenv("E2E_TEST_MODE") == "true":
            logger.info(f"E2E Test Mode: Returning mock response for {model_name}")
            return self._create_response_dict(
                content="Mock Grok response for E2E testing. This is a simulated answer generated during automated testing.",
                model=model_name,
                usage={
                    "prompt_tokens": 100,
                    "completion_tokens": 50,
                    "total_tokens": 150,
                },
                metadata={
                    "temperature": temperature,
                    "max_tokens": max_tokens,
                    "response_time_ms": 100,
                    "finish_reason": "stop",
                    "truncated": False,
                    "refusal": False,
                    "error_type": None,
                    "seed": requested_seed,
                    "created_at": datetime.now().isoformat(),
                    "e2e_test_mode": True,
                    **self.get_invocation_provenance(),
                },
                success=True,
                error=None,
            )

        if not self.is_available():
            raise ValueError("Grok service is not available - check XAI_API_KEY configuration")

        try:
            start_time = datetime.now()

            # Map display name to API model name
            api_model_name = self.MODEL_MAPPING.get(model_name, model_name)

            # Build messages list
            tool_request = tool_calls.tool_request(kwargs)
            messages = []
            if system_prompt:
                messages.append({"role": "system", "content": system_prompt})
            messages.append({"role": "user", "content": prompt})
            messages.extend(tool_calls.chat_continuation(tool_request, kwargs))

            # Prepare payload (OpenAI-compatible format). Phase 6.6 (#7):
            # only forward seed when this model accepts it.
            supports_seed_here = model_supports_seed("grok", model_name)
            payload = {
                "model": api_model_name,
                "messages": messages,
                "max_tokens": max_tokens,
                "temperature": temperature,
            }
            if supports_seed_here:
                payload["seed"] = requested_seed
            payload.update(tool_calls.chat_tool_fields(tool_request))

            # Add reasoning_effort for grok-3-mini models
            reasoning_effort = kwargs.get("reasoning_effort")
            if "mini" in model_name.lower() and reasoning_effort:
                valid_efforts = ["low", "high"]
                if reasoning_effort in valid_efforts:
                    payload["reasoning_effort"] = reasoning_effort
                    logger.info(f"Using reasoning_effort={reasoning_effort} for {model_name}")

            headers = {
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            }

            # The body below is json.dumps(payload): record exactly that.
            record_request("Grok", "chat.completions", payload)

            # Make xAI API call
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    f"{self.base_url}/chat/completions",
                    headers=headers,
                    json=payload,
                    timeout=aiohttp.ClientTimeout(total=300),
                ) as response:
                    response.raise_for_status()
                    result = await response.json()

            end_time = datetime.now()
            response_time_ms = int((end_time - start_time).total_seconds() * 1000)

            # Extract response text
            content = ""
            tool_fields: Dict[str, Any] = {}
            if result.get("choices") and len(result["choices"]) > 0:
                message = result["choices"][0]["message"]
                if tool_request:
                    # An answer that only calls tools has no content.
                    content = (message.get("content") or "").strip()
                    tool_fields = tool_calls.chat_response_fields(
                        tool_request, content, message
                    )
                else:
                    content = message["content"].strip()
            elif tool_request:
                tool_fields = tool_calls.response_fields(content, [])
            # grok-3-mini returns its reasoning in message.reasoning_content.
            reasoning = chat_completion_reasoning(result)

            # Get usage stats
            usage = result.get("usage", {})
            prompt_tokens = usage.get("prompt_tokens", 0)
            completion_tokens = usage.get("completion_tokens", 0)
            total_tokens = usage.get("total_tokens", prompt_tokens + completion_tokens)

            logger.info(f"Grok Generation: {model_name}")
            logger.info(
                f"Usage: {prompt_tokens} prompt + "
                f"{completion_tokens} completion = "
                f"{total_tokens} total tokens"
            )
            logger.info(f"Response time: {response_time_ms}ms")

            finish_reason = (
                result["choices"][0].get("finish_reason") if result.get("choices") else None
            )

            return self._create_response_dict(
                content=content,
                model=model_name,
                usage={
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                    "total_tokens": total_tokens,
                },
                metadata={
                    "temperature": temperature,
                    "max_tokens": max_tokens,
                    "response_time_ms": response_time_ms,
                    "finish_reason": finish_reason,
                    "truncated": derive_truncated(finish_reason),
                    # Grok is OpenAI-compatible: a content-policy block surfaces
                    # as the "content_filter" finish_reason (mapped by derive_refusal).
                    "refusal": derive_refusal(finish_reason),
                    "error_type": None,
                    "seed": requested_seed if supports_seed_here else None,
                    "created_at": end_time.isoformat(),
                    **self.get_invocation_provenance(),
                    **(tool_request.metadata() if tool_request else {}),
                },
                success=True,
                error=None,
                reasoning=reasoning,
                **tool_fields,
            )

        except Exception as e:
            return self._create_error_response(e, model_name, "Grok")

    @retry_with_exponential_backoff(max_retries=5, base_delay=2.0)
    def generate_structured(
        self,
        prompt: str,
        system_prompt: str,
        json_schema: Dict[str, Any],
        model_name: Optional[str] = None,
        max_tokens: int = 1500,
        temperature: float = 0.0,
        **kwargs
    ) -> Dict[str, Any]:
        """
        Generate a structured JSON response using Grok's OpenAI-compatible API.

        Grok supports JSON mode via the OpenAI-compatible API.

        Args:
            prompt: User prompt
            system_prompt: System instructions
            json_schema: JSON Schema defining the expected response structure
            model_name: Grok model to use
            max_tokens: Maximum response tokens
            temperature: Response creativity (0.0-1.0)

        Returns:
            Dict with response data. The 'content' field will be a JSON string.
        """
        model_name = require_model_name(model_name, "Grok")
        import asyncio
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            return loop.run_until_complete(
                self._generate_structured_async(prompt, system_prompt, json_schema, model_name, max_tokens, temperature, **kwargs)
            )
        finally:
            loop.close()

    async def _generate_structured_async(
        self,
        prompt: str,
        system_prompt: str,
        json_schema: Dict[str, Any],
        model_name: Optional[str] = None,
        max_tokens: int = 1500,
        temperature: float = 0.0,
        **kwargs
    ) -> Dict[str, Any]:
        """Async implementation of generate_structured."""
        model_name = require_model_name(model_name, "Grok")
        requested_seed = kwargs.get("seed", 42)

        # E2E Test Mode: Return mock structured response
        if os.getenv("E2E_TEST_MODE") == "true":
            logger.info(f"E2E Test Mode: Returning mock structured response for {model_name}")
            mock_response = {}
            for field_name, field_schema in json_schema.get("properties", {}).items():
                if field_schema.get("enum"):
                    mock_response[field_name] = field_schema["enum"][0]
                elif field_schema.get("type") == "integer":
                    mock_response[field_name] = field_schema.get("minimum", 1)
                elif field_schema.get("type") == "number":
                    mock_response[field_name] = 0.0
                else:
                    mock_response[field_name] = "Mock E2E test answer"
            return self._create_response_dict(
                content=json.dumps(mock_response, ensure_ascii=False),
                model=model_name,
                usage={"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
                metadata={
                    "temperature": temperature,
                    "max_tokens": max_tokens,
                    "response_time_ms": 100,
                    "finish_reason": "stop",
                    "truncated": False,
                    "refusal": False,
                    "error_type": None,
                    "seed": requested_seed,
                    "structured_output": True,
                    "e2e_test_mode": True,
                    **self.get_invocation_provenance(),
                },
                success=True,
            )

        if not self.is_available():
            raise ValueError("Grok service is not available - check XAI_API_KEY configuration")

        try:
            start_time = datetime.now()

            # Map display name to API model name
            api_model_name = self.MODEL_MAPPING.get(model_name, model_name)

            # Add format instructions to system prompt
            format_instructions = f"""

## Output Format
You MUST respond with a valid JSON object matching this schema:
{json.dumps(json_schema, indent=2)}

Your response must be ONLY the JSON object, no other text before or after.
"""
            enhanced_system_prompt = system_prompt + format_instructions

            # Build messages list
            messages = []
            if enhanced_system_prompt:
                messages.append({"role": "system", "content": enhanced_system_prompt})
            messages.append({"role": "user", "content": prompt})
            messages.extend(continuation_turns(kwargs))

            # Prepare payload with JSON mode. Phase 6.6 (#7): gate seed.
            supports_seed_here = model_supports_seed("grok", model_name)
            payload = {
                "model": api_model_name,
                "messages": messages,
                "max_tokens": max_tokens,
                "temperature": temperature,
                "response_format": {"type": "json_object"},
            }
            if supports_seed_here:
                payload["seed"] = requested_seed

            headers = {
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            }

            # The body below is json.dumps(payload): record exactly that.
            record_request("Grok", "chat.completions", payload)

            # Make xAI API call
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    f"{self.base_url}/chat/completions",
                    headers=headers,
                    json=payload,
                    timeout=aiohttp.ClientTimeout(total=300),
                ) as response:
                    response.raise_for_status()
                    result = await response.json()

            end_time = datetime.now()
            response_time_ms = int((end_time - start_time).total_seconds() * 1000)

            # Extract response text
            raw_content = ""
            if result.get("choices") and len(result["choices"]) > 0:
                raw_content = result["choices"][0]["message"]["content"].strip()
            reasoning = chat_completion_reasoning(result)

            # Get usage stats
            usage = result.get("usage", {})
            prompt_tokens = usage.get("prompt_tokens", 0)
            completion_tokens = usage.get("completion_tokens", 0)
            total_tokens = usage.get("total_tokens", prompt_tokens + completion_tokens)

            logger.info(f"Grok Structured Generation: {model_name}")
            logger.info(f"Usage: {prompt_tokens} prompt + {completion_tokens} completion = {total_tokens} total tokens")
            logger.info(f"Response time: {response_time_ms}ms")

            # Validate and extract JSON using ResponseValidator
            validator = ResponseValidator(strict=True)
            validation_result = validator.validate_response(
                raw_content,
                json_schema,
            )

            finish_reason = (
                result["choices"][0].get("finish_reason") if result.get("choices") else None
            )

            result_metadata = {
                "temperature": temperature,
                "max_tokens": max_tokens,
                "response_time_ms": response_time_ms,
                "structured_output": True,
                "finish_reason": finish_reason,
                "truncated": derive_truncated(finish_reason),
                "refusal": derive_refusal(finish_reason),
                "error_type": None,
                "seed": requested_seed if supports_seed_here else None,
                "created_at": end_time.isoformat(),
                **self.get_invocation_provenance(),
            }

            if validation_result.valid and validation_result.data != None:
                content = json.dumps(validation_result.data, ensure_ascii=False)
                result_metadata["validation_status"] = "valid"
                result_metadata["schema_validated"] = True
            elif validation_result.extracted_json:
                content = validation_result.extracted_json
                result_metadata["validation_status"] = "extracted_only"
                result_metadata["schema_validated"] = False
                result_metadata["validation_errors"] = validation_result.errors
                logger.warning(f"Grok response extracted but not schema-valid: {validation_result.errors}")
            else:
                content = raw_content
                result_metadata["validation_status"] = "invalid"
                result_metadata["schema_validated"] = False
                result_metadata["validation_errors"] = validation_result.errors
                logger.warning(f"Grok response not valid JSON: {validation_result.errors}")

            return self._create_response_dict(
                content=content,
                model=model_name,
                usage={
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                    "total_tokens": total_tokens,
                },
                metadata=result_metadata,
                success=True,
                error=None,
                reasoning=reasoning,
            )

        except Exception as e:
            return self._create_error_response(e, model_name, "Grok")


# Global service instance for backward compatibility
grok_service = GrokService()
