"""
Shared DeepInfra service implementation.
"""

import asyncio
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
    RetryableUpstreamError,
    _http_status,
    classify_retryable,
    continuation_turns,
    derive_refusal,
    derive_truncated,
    is_job_time_limit,
    is_transient_upstream_error,
)
from .call_deadline import remaining_seconds
from system_profile import openai_compatible_reasoning_payload, reasoning_params_sent

from .provider_capabilities import (
    calculate_cost,
    model_reasoning_config,
    model_supports_seed,
)
from .request_capture import record_request
from .reasoning import chat_completion_reasoning
from .response_validator import ResponseValidator



# Phase 6.2: shared retry-history contextvar (defined in base_service).
from .base_service import _retry_history_ctx, get_retry_history_snapshot  # noqa: F401


logger = logging.getLogger(__name__)

# Seam for tests: backoff sleeps go through this module attribute so suites
# can patch it instant instead of waiting out real exponential delays.
_sleep = asyncio.sleep

# Wall-clock budget for a single DeepInfra completion. Long-form generations
# (a full Klausur from a reasoning model at max_tokens=16000) legitimately run
# for several minutes, and DeepInfra's latency drifts with its own load. When
# the ceiling is too low the request is killed mid-stream, classified as a
# transient upstream error, and retried – each retry burning another full
# timeout – so a slow-but-healthy provider turns into permanent cell failures
# and a collapsed throughput. Keep this comfortably above the slowest
# legitimate generation; override per-deployment when a model needs longer.
DEEPINFRA_REQUEST_TIMEOUT_S = int(os.getenv("DEEPINFRA_REQUEST_TIMEOUT_S", "900"))


#: Retries a timed-out attempt gets, whatever ``max_retries`` allows. A call
#: that timed out once usually times out again (the model is too slow for the
#: limit, or the endpoint hangs), and every further try costs the whole
#: timeout: five retries of a 300 s timeout burned a generation job's entire
#: 30-minute time limit before it could report anything.
MAX_TIMEOUT_RETRIES = 1


def _is_timeout(exc: BaseException) -> bool:
    """A read, connect or total timeout (aiohttp's timeout errors and the
    clients' own subclasses derive from ``asyncio.TimeoutError``)."""
    return isinstance(exc, (asyncio.TimeoutError, TimeoutError))


# The transient-error rule this module's retry decorator backs off on (and the
# one the Custom endpoint service inherits through the decorator), vetoed by
# classify_retryable. It lives in base_service so classify_retryable builds
# every provider's uniform ``metadata.retryable`` flag on the same rules.
_is_retryable_error = is_transient_upstream_error


def _system_key_fields(sent: Dict[str, Any], provider_model_id: Any, response_model: Any) -> Dict[str, Any]:
    """The response metadata the system key reads (the reasoning knobs as
    sent, the model id sent to and reported by DeepInfra). They belong to
    the variant_experiments flag (core 2.75): off, none are recorded."""
    from feature_flags.registry import VARIANT_EXPERIMENTS
    from feature_flags.scope import scoped_flag

    if not scoped_flag(VARIANT_EXPERIMENTS):
        return {}
    return {
        "reasoning_params_sent": sent,
        "provider_model_id": provider_model_id,
        "response_model": response_model,
    }


def async_retry_with_exponential_backoff(
    max_retries: int = 5,
    base_delay: float = 2.0,
    max_delay: float = 60.0,
    exponential_base: float = 2.0,
    jitter: bool = True
):
    """Async decorator for exponential backoff retry on transient upstream
    errors (rate limits, 5xx, timeouts, connection failures). An error
    :func:`classify_retryable` marks non-retryable, such as an exhausted
    quota sent as HTTP 429, fails fast on the first attempt.

    A timeout is retried at most :data:`MAX_TIMEOUT_RETRIES` times. No error
    is retried when the job's deadline (:mod:`call_deadline`) cannot hold
    the backoff plus another attempt as long as the failed one. A call that
    ends for either reason is stamped ``_retry_stop_reason``, and its error
    response says it is not retryable. The worker's
    own time limit (``SoftTimeLimitExceeded``) is never retried or recorded:
    it is raised on to the job at once.

    Records attempts in the shared retry-history contextvar (Phase 6.2) and
    stamps the final exception with ``_retry_history`` so callers can rebuild
    provenance after this scope resets the contextvar (see
    ``BaseAIService._error_response_with_history``).
    """
    def decorator(func):
        @wraps(func)
        async def wrapper(*args, **kwargs):
            history: list = []
            token = _retry_history_ctx.set(history)
            try:
                retries = 0
                timeout_retries = 0
                while True:
                    attempt_start = time.time()
                    try:
                        return await func(*args, **kwargs)
                    except Exception as e:
                        if is_job_time_limit(e):
                            raise
                        error_str = str(e).lower()
                        is_rate_limit = (
                            "429" in error_str
                            or "rate limit" in error_str
                            or "too many requests" in error_str
                        )
                        # Back off only on what the shared classifier also
                        # deems retryable: an exhausted quota is a 429 that
                        # no wait fixes.
                        retryable = _is_retryable_error(e) and classify_retryable(e)
                        latency_s = time.time() - attempt_start
                        delay = min(base_delay * (exponential_base ** retries), max_delay)
                        if jitter:
                            delay = delay * (0.5 + random.random())
                        timed_out = _is_timeout(e)
                        remaining = remaining_seconds()
                        will_retry = (
                            retryable
                            and retries < max_retries
                            and not (timed_out and timeout_retries >= MAX_TIMEOUT_RETRIES)
                            # Another attempt like this one has to fit in
                            # what is left of the job.
                            and (remaining is None or remaining > delay + latency_s)
                        )
                        # Scrub BEFORE truncating so a cut-off endpoint host
                        # can't survive the provider's sanitizer.
                        error_text = str(e) or type(e).__name__
                        if args and hasattr(args[0], "_sanitize_error_text"):
                            error_text = args[0]._sanitize_error_text(error_text)
                        history.append({
                            "attempt": retries + 1,
                            "error": error_text[:200],
                            "is_rate_limit": is_rate_limit,
                            "retryable": retryable,
                            "latency_ms": int(latency_s * 1000),
                            "retried": will_retry,
                        })

                        if not will_retry:
                            e._retry_history = list(history)
                            if retryable and retries < max_retries:
                                # Retryable, but this call spent its chance:
                                # it timed out again, or the job has no time
                                # for another try. The error response then
                                # tells callers with their own retry loop
                                # (generation chains, judges) not to call
                                # again (base_service._create_error_response).
                                e._retry_stop_reason = (
                                    "timeout_retried"
                                    if timed_out and timeout_retries >= MAX_TIMEOUT_RETRIES
                                    else "job_deadline"
                                )
                            raise

                        if timed_out:
                            timeout_retries += 1

                        # Name the cause: the exception class, the HTTP
                        # status when the error carries one, and the
                        # scrubbed message, so a retry storm says why.
                        status = _http_status(e)
                        logger.warning(
                            f"⏳ Transient upstream error ({type(e).__name__}"
                            f"{f', HTTP {status}' if status is not None else ''}): "
                            f"{error_text[:200]}; retry {retries + 1}/{max_retries} in {delay:.1f}s"
                        )
                        await _sleep(delay)
                        retries += 1
            finally:
                try:
                    _retry_history_ctx.reset(token)
                except ValueError:
                    # Reset from another Context (the event loop was torn
                    # down under the call, e.g. by the worker's time limit).
                    # Raising here masked the real error: prod logged
                    # "<Token ...> was created in a different Context" as the
                    # call's failure. Clearing is equivalent.
                    _retry_history_ctx.set(None)
        return wrapper
    return decorator


class DeepInfraService(BaseAIService):
    """Service for handling DeepInfra API interactions"""

    # Short display names -> DeepInfra ids, for callers that pass a name
    # instead of an id. Any other name is sent as given, so an id needs no
    # entry. Only models DeepInfra still serves are listed.
    model_mapping = {
        "DeepSeek-V3.2": "deepseek-ai/DeepSeek-V3.2",
        "DeepSeek-V3.1": "deepseek-ai/DeepSeek-V3.1",
        "DeepSeek-R1": "deepseek-ai/DeepSeek-R1-0528",
        "Qwen3-235B Instruct": "Qwen/Qwen3-235B-A22B-Instruct-2507",
        "Llama 3.3 70B Turbo": "meta-llama/Llama-3.3-70B-Instruct-Turbo",
        "Llama 4 Scout": "meta-llama/Llama-4-Scout-17B-16E-Instruct",
        "GLM-4.7": "zai-org/GLM-4.7",
    }

    def __init__(self, api_key: Optional[str] = None):
        """
        Initialize DeepInfra service.

        Args:
            api_key: DeepInfra API key (optional, defaults to DEEPINFRA_API_KEY env var)
        """
        self.api_key = api_key or os.getenv("DEEPINFRA_API_KEY")
        self.base_url = "https://api.deepinfra.com/v1/openai"
        super().__init__(self.api_key)

    def _initialize_client(self):
        """Initialize the DeepInfra client."""
        if not self.api_key or self.api_key == "your-deepinfra-api-key-here":
            logger.debug(
                "Global DEEPINFRA_API_KEY not set - will use user-specific keys"
            )
            self.client = None
        else:
            self.client = True  # Simple flag to indicate we have API key
            logger.info("✅ DeepInfra client initialized")

    def is_available(self) -> bool:
        """Check if DeepInfra service is available (API key set)"""
        return self.client != None

    async def _generate_async(
        self,
        prompt: str,
        system_prompt: str = "",
        model_name: str = "meta-llama/Llama-3.3-70B-Instruct",
        max_tokens: int = 1000,
        temperature: float = 0.0,
        **kwargs
    ) -> Dict[str, Any]:
        """
        Generate a response using DeepInfra API.

        Args:
            prompt: User prompt
            system_prompt: System instructions
            model_name: DeepInfra model to use
            max_tokens: Maximum response tokens
            temperature: Response creativity (0.0-1.0)
            **kwargs: Additional parameters

        Returns:
            Dict with response data including content, metadata, and usage stats
        """
        # E2E Test Mode: Return mock response
        if os.getenv("E2E_TEST_MODE") == "true":
            logger.info(f"🧪 E2E Test Mode: Returning mock response for {model_name}")
            return self._create_response_dict(
                content="Mock DeepInfra response for E2E testing. This is a simulated answer generated during automated testing.",
                model=model_name,
                usage={
                    "prompt_tokens": 105,
                    "completion_tokens": 52,
                    "total_tokens": 157,
                },
                metadata={
                    "temperature": temperature,
                    "max_tokens": max_tokens,
                    "response_time_ms": 110,
                    "cost_usd": 0.0,
                    "provider": "DeepInfra",
                    "finish_reason": "stop",
                    "truncated": False,
                    "refusal": False,
                    "error_type": None,
                    # Most DeepInfra-hosted models do not support a seed
                    # parameter; we don't send one.
                    "seed": None,
                    **_system_key_fields(
                        reasoning_params_sent(
                            openai_compatible_reasoning_payload(
                                model_reasoning_config(model_name), kwargs
                            )
                        ),
                        self.model_mapping.get(model_name, model_name),
                        None,
                    ),
                    "created_at": datetime.now().isoformat(),
                    "e2e_test_mode": True,
                    **self.get_invocation_provenance(),
                },
                success=True,
                error=None,
            )

        try:
            return await self._generate_async_attempts(
                prompt,
                system_prompt=system_prompt,
                model_name=model_name,
                max_tokens=max_tokens,
                temperature=temperature,
                **kwargs,
            )
        except Exception as e:
            # Terminal failure (non-retryable, or retries exhausted) — callers
            # expect the standard error dict, never an exception out of
            # generate().
            return self._error_response_with_history(e, model_name, "DeepInfra")

    @async_retry_with_exponential_backoff(max_retries=5, base_delay=2.0)
    async def _generate_async_attempts(
        self,
        prompt: str,
        system_prompt: str = "",
        model_name: str = "meta-llama/Llama-3.3-70B-Instruct",
        max_tokens: int = 1000,
        temperature: float = 0.0,
        **kwargs
    ) -> Dict[str, Any]:
        """One HTTP attempt; raises on failure. HTTP 429/5xx raise
        RetryableUpstreamError so the decorator backs off; everything else
        fails fast to the outer error-dict conversion."""
        if not self.is_available():
            raise ValueError(
                "DeepInfra service is not available - check DEEPINFRA_API_KEY configuration"
            )

        # Phase 6.6 (#7): per-model seed support. Many DeepInfra-hosted
        # models (vLLM/SGLang backed: DeepSeek-V3.x, Llama 4, Qwen3, GLM,
        # ...) DO accept the OpenAI-compatible ``seed`` parameter even
        # though the provider-level default is conservative. The YAML's
        # ``constraints.seed.supported`` per-model override drives this.
        requested_seed = kwargs.get("seed", 42)
        supports_seed_here = model_supports_seed("deepinfra", model_name)

        start_time = datetime.now()

        # Map display name to API model name
        api_model_name = self.model_mapping.get(model_name, model_name)
        logger.info(f"🔄 Model mapping: '{model_name}' -> '{api_model_name}'")

        # Prepare the request payload (OpenAI-compatible format)
        payload = {
            "model": api_model_name,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": prompt},
                *continuation_turns(kwargs),
            ],
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": False,
        }
        if supports_seed_here:
            payload["seed"] = requested_seed
        # The reasoning knob the catalog declares for this model
        # (reasoning_effort for gpt-oss, enable_thinking for Qwen, Gemma and
        # Nemotron chat templates), with the run's value or the declared
        # default. Undeclared knobs are never sent.
        payload.update(
            openai_compatible_reasoning_payload(
                model_reasoning_config(model_name), kwargs
            )
        )

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

        # The body below is json.dumps(payload): record exactly that.
        record_request("DeepInfra", "chat.completions", payload)

        # Make DeepInfra API call
        async with aiohttp.ClientSession() as session:
            async with session.post(
                f"{self.base_url}/chat/completions",
                headers=headers,
                json=payload,
                timeout=aiohttp.ClientTimeout(total=DEEPINFRA_REQUEST_TIMEOUT_S),
            ) as response:
                if response.status >= 400:
                    error_body = await response.text()
                    message = f"HTTP {response.status}: {error_body[:500]}"
                    if response.status == 429 or response.status >= 500:
                        raise RetryableUpstreamError(
                            message, status=response.status
                        )
                    raise Exception(message)
                result = await response.json()

        end_time = datetime.now()
        response_time_ms = int((end_time - start_time).total_seconds() * 1000)

        # Extract response text
        response_text = ""
        if result.get("choices") and len(result["choices"]) > 0:
            response_text = result["choices"][0]["message"]["content"]
        # Reasoning models (DeepSeek-R1, Qwen thinking, gpt-oss, GLM, Kimi)
        # return their reasoning beside the answer in reasoning_content.
        reasoning = chat_completion_reasoning(result)

        # Calculate token usage
        usage = result.get("usage", {})
        input_tokens = usage.get("prompt_tokens", 0)
        output_tokens = usage.get("completion_tokens", 0)
        total_tokens = usage.get("total_tokens", input_tokens + output_tokens)

        # Phase 6.6 (#9): cost from llm_models.yaml — DeepInfra
        # hosts ~25 distinct model families with very different
        # pricing (DeepSeek-V3 vs Llama-4 vs GLM-5 vs Kimi). The
        # old hardcoded Llama-tier estimate misreported by 2-10x
        # for most rows.
        cost_usd = calculate_cost("deepinfra", model_name, input_tokens, output_tokens) or 0.0

        logger.info(f"🤖 DeepInfra Generation: {model_name}")
        logger.info(f"📊 Tokens: {input_tokens} input + {output_tokens} output = {total_tokens}")
        logger.info(f"💰 Cost: ${cost_usd:.4f}")
        logger.info(f"⏱️ Response time: {response_time_ms}ms")

        finish_reason = (
            result["choices"][0].get("finish_reason") if result.get("choices") else None
        )

        return self._create_response_dict(
            content=response_text,
            model=model_name,
            usage={
                "prompt_tokens": input_tokens,
                "completion_tokens": output_tokens,
                "total_tokens": total_tokens,
            },
            metadata={
                "temperature": temperature,
                "max_tokens": max_tokens,
                "response_time_ms": response_time_ms,
                "cost_usd": cost_usd,
                "provider": "DeepInfra",
                "finish_reason": finish_reason,
                "truncated": derive_truncated(finish_reason),
                # DeepInfra is OpenAI-compatible: a content-policy block surfaces
                # as the "content_filter" finish_reason (mapped by derive_refusal).
                "refusal": derive_refusal(finish_reason),
                "error_type": None,
                # Per-model gated; None when the model doesn't accept seed.
                "seed": requested_seed if supports_seed_here else None,
                # Reasoning knobs as sent, and the model id sent to and
                # reported by DeepInfra (the system key's provider side).
                **_system_key_fields(
                    reasoning_params_sent(payload), api_model_name, result.get("model")
                ),
                "created_at": end_time.isoformat(),
                **self.get_invocation_provenance(),
            },
            success=True,
            error=None,
            reasoning=reasoning,
        )


    async def _generate_structured_async(
        self,
        prompt: str,
        system_prompt: str,
        json_schema: Dict[str, Any],
        model_name: str = "meta-llama/Llama-3.3-70B-Instruct",
        max_tokens: int = 1000,
        temperature: float = 0.0,
        **kwargs
    ) -> Dict[str, Any]:
        """
        Generate a structured JSON response using prompt-based instructions.

        DeepInfra doesn't support native structured output, so we inject format
        instructions into the prompt and parse the JSON response.

        Args:
            prompt: User prompt
            system_prompt: System instructions
            json_schema: JSON Schema defining the expected response structure
            model_name: DeepInfra model to use
            max_tokens: Maximum response tokens
            temperature: Response creativity (0.0-1.0)

        Returns:
            Dict with response data. The 'content' field will be a JSON string.
        """
        import json

        # E2E Test Mode: Return mock structured response
        if os.getenv("E2E_TEST_MODE") == "true":
            logger.info(f"🧪 E2E Test Mode: Returning mock structured response for {model_name}")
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
                usage={"prompt_tokens": 105, "completion_tokens": 52, "total_tokens": 157},
                metadata={
                    "temperature": temperature,
                    "max_tokens": max_tokens,
                    "response_time_ms": 110,
                    "finish_reason": "stop",
                    "truncated": False,
                    "refusal": False,
                    "error_type": None,
                    "seed": None,
                    "structured_output": True,
                    "e2e_test_mode": True,
                    **self.get_invocation_provenance(),
                },
                success=True,
            )

        if not self.is_available():
            raise ValueError("DeepInfra service is not available - check DEEPINFRA_API_KEY configuration")

        try:
            # Add format instructions to system prompt.
            # (Was a plain string before — the schema placeholder was sent
            # literally instead of the schema itself; f-string fixes it.)
            format_instructions = f"""

## Output Format
You MUST respond with a valid JSON object matching this schema:
{json.dumps(json_schema, indent=2)}

Your response must be ONLY the JSON object, no other text before or after.
"""
            enhanced_system_prompt = system_prompt + format_instructions

            # Use the base generate method
            result = await self._generate_async(
                prompt=prompt,
                system_prompt=enhanced_system_prompt,
                model_name=model_name,
                max_tokens=max_tokens,
                temperature=temperature,
                **kwargs
            )

            if result["success"]:
                # Validate and extract JSON using ResponseValidator
                validator = ResponseValidator(strict=True)
                validation_result = validator.validate_response(
                    result["content"],
                    json_schema,
                )

                if validation_result.valid and validation_result.data != None:
                    result["content"] = json.dumps(validation_result.data, ensure_ascii=False)
                    result["metadata"]["structured_output"] = True
                    result["metadata"]["validation_status"] = "valid"
                    result["metadata"]["schema_validated"] = True
                elif validation_result.extracted_json:
                    result["content"] = validation_result.extracted_json
                    result["metadata"]["structured_output"] = True
                    result["metadata"]["validation_status"] = "extracted_only"
                    result["metadata"]["schema_validated"] = False
                    result["metadata"]["validation_errors"] = validation_result.errors
                    logger.warning(f"DeepInfra response extracted but not schema-valid: {validation_result.errors}")
                else:
                    result["metadata"]["structured_output"] = True
                    result["metadata"]["validation_status"] = "invalid"
                    result["metadata"]["schema_validated"] = False
                    result["metadata"]["validation_errors"] = validation_result.errors
                    logger.warning(f"DeepInfra response not valid JSON: {validation_result.errors}")

            return result

        except Exception as e:
            return self._create_error_response(e, model_name, "DeepInfra")

    def generate_structured(
        self,
        prompt: str,
        system_prompt: str,
        json_schema: Dict[str, Any],
        model_name: str = "meta-llama/Llama-3.3-70B-Instruct",
        max_tokens: int = 1000,
        temperature: float = 0.0,
        **kwargs
    ) -> Dict[str, Any]:
        """Sync entry point matching `BaseAIService.generate_structured`. Delegates
        to the async DeepInfra implementation via a private event loop so callers
        don't need to know this provider is async under the hood."""
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            return loop.run_until_complete(
                self._generate_structured_async(prompt, system_prompt, json_schema, model_name, max_tokens, temperature, **kwargs)
            )
        finally:
            loop.close()

    def generate(
        self,
        prompt: str,
        system_prompt: str = "",
        model_name: str = "meta-llama/Llama-3.3-70B-Instruct",
        max_tokens: int = 1000,
        temperature: float = 0.0,
        **kwargs
    ) -> Dict[str, Any]:
        """Sync entry point matching `BaseAIService.generate`. Delegates to the
        async DeepInfra implementation via a private event loop so callers don't
        need to know this provider is async under the hood."""
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            return loop.run_until_complete(
                self._generate_async(prompt, system_prompt, model_name, max_tokens, temperature, **kwargs)
            )
        finally:
            loop.close()


# Global instance for backward compatibility
deepinfra_service = DeepInfraService()
