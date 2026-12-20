"""Unified LLM provider abstraction supporting Amazon Bedrock (default) and Gemini."""

from __future__ import annotations

import os
import random
import re
import time
from typing import Any, Callable

import boto3
from botocore.exceptions import ClientError

from config import (
    SUPPORTED_LLM_PROVIDERS,
    get_bedrock_model_id,
    get_categorizer_model_id,
    get_chat_model_id,
    get_gemini_api_key_param,
    get_gemini_model_id,
    get_llm_provider,
    get_monthly_summary_model_id,
    get_price_model_id,
    get_voice_edit_model_id,
    get_warranty_model_id,
)
from utils import redact_sensitive_text

_API_KEY_CACHE: dict[str, str] = {}

_BEDROCK_RETRYABLE_CODES = frozenset(
    {
        "ThrottlingException",
        "ServiceUnavailableException",
        "InternalServerException",
        "ModelTimeoutException",
        "TooManyRequestsException",
    }
)
_GEMINI_RETRYABLE_STATUSES = frozenset({"RESOURCE_EXHAUSTED", "UNAVAILABLE"})
_GEMINI_REFUSAL_FINISH_REASONS = frozenset(
    {"SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII"}
)
_HEADER_KEY_RE = re.compile(r"(x-goog-api-key['\"]?\s*[:=]\s*['\"]?)[^'\",\s}]+", re.IGNORECASE)


def clear_api_key_cache() -> None:
    """Clear in-memory cached SSM secrets (primarily for unit tests)."""
    _API_KEY_CACHE.clear()


def redact_error_message(raw: Any, extra_secrets: list[str] | None = None) -> str:
    """Remove any cached/supplied API keys or query params from exception text."""
    text = redact_sensitive_text(raw)
    text = _HEADER_KEY_RE.sub(r"\1[REDACTED]", text)
    for secret in list((_API_KEY_CACHE or {}).values()) + list(extra_secrets or []):
        if secret and len(secret) >= 6:
            text = text.replace(secret, "[REDACTED]")
    return text


def _get_ssm_client() -> Any:
    return boto3.client("ssm")


def _get_bedrock_client() -> Any:
    return boto3.client("bedrock-runtime")


def get_gemini_api_key(
    *,
    param_name: str | None = None,
    ssm_client_factory: Callable[[], Any] | None = None,
) -> str:
    """
    Fetch the Gemini API key from SSM Parameter Store SecureString and cache it
    in memory for the lifetime of the Lambda execution environment.
    """
    resolved_param = (param_name if param_name is not None else get_gemini_api_key_param()).strip()
    if not resolved_param:
        raise ValueError("GEMINI_API_KEY_PARAM environment variable is not configured.")

    cached = (_API_KEY_CACHE or {}).get(resolved_param)
    if cached:
        return cached

    client = (ssm_client_factory or _get_ssm_client)()
    try:
        resp = client.get_parameter(Name=resolved_param, WithDecryption=True)
    except Exception as exc:
        raise RuntimeError(
            f"Unable to read Gemini API key parameter from SSM ({safe_llm_error_code(exc)})."
        ) from exc

    value = str((resp.get("Parameter") or {}).get("Value") or "").strip()
    if not value or value.startswith("PLACEHOLDER"):
        raise ValueError("Gemini API key parameter in SSM is empty or still set to a placeholder.")

    _API_KEY_CACHE[resolved_param] = value
    return value


def resolve_provider_and_model(
    role: str,
    *,
    provider_override: str | None = None,
    model_id_override: str | None = None,
) -> tuple[str, str]:
    """
    Resolve active provider ('bedrock' default or 'gemini') and model ID for a role
    ('vision', 'categorizer', 'chat', or 'voice_edit').
    """
    provider = (provider_override or get_llm_provider()).strip().lower()
    if provider not in SUPPORTED_LLM_PROVIDERS:
        raise ValueError(
            f"Unsupported LLM_PROVIDER '{provider}'. Expected one of {SUPPORTED_LLM_PROVIDERS}."
        )

    if model_id_override:
        return provider, model_id_override.strip()

    if provider == "gemini":
        return provider, get_gemini_model_id()

    if role == "vision":
        return provider, get_bedrock_model_id()
    if role == "categorizer":
        return provider, get_categorizer_model_id()
    if role == "chat":
        return provider, get_chat_model_id()
    if role == "voice_edit":
        return provider, get_voice_edit_model_id()
    if role == "warranty":
        return provider, get_warranty_model_id()
    if role == "price":
        return provider, get_price_model_id()
    if role == "monthly_summary":
        return provider, get_monthly_summary_model_id()
    raise ValueError(f"Unknown LLM role '{role}'.")


def is_role_configured(
    role: str,
    *,
    provider_override: str | None = None,
    model_id_override: str | None = None,
) -> tuple[bool, str, str]:
    """Return `(is_configured, provider, model_id)` without making network calls."""
    provider, model_id = resolve_provider_and_model(
        role,
        provider_override=provider_override,
        model_id_override=model_id_override,
    )
    if not model_id or model_id.startswith("PLACEHOLDER"):
        return False, provider, model_id
    if provider == "gemini" and not get_gemini_api_key_param() and not _API_KEY_CACHE:
        return False, provider, model_id
    return True, provider, model_id


def is_retryable_llm_error(exc: Exception) -> bool:
    """Return True if an exception from Bedrock, Gemini, or Strands is transient/retryable."""
    if isinstance(exc, ClientError):
        code = exc.response.get("Error", {}).get("Code", "")
        return code in _BEDROCK_RETRYABLE_CODES

    cls_name = type(exc).__name__
    if cls_name in ("ModelThrottledException", "ModelNetworkException"):
        return True

    code_attr = getattr(exc, "code", None)
    status_attr = getattr(exc, "status", None)
    if code_attr in (429, 500, 502, 503, 504):
        return True
    if isinstance(status_attr, str) and status_attr.upper() in _GEMINI_RETRYABLE_STATUSES:
        return True
    if cls_name == "ServerError":
        return True
    return False


def safe_llm_error_code(exc: Exception) -> str:
    """Extract a short, redacted, machine-readable error code for logs/UI."""
    if isinstance(exc, ClientError):
        return str(exc.response.get("Error", {}).get("Code") or "AWS_CLIENT_ERROR")
    code_attr = getattr(exc, "code", None)
    status_attr = getattr(exc, "status", None)
    if code_attr is not None or status_attr is not None:
        return f"GEMINI_{status_attr or code_attr}"
    return type(exc).__name__


def create_strands_model(
    *,
    role: str,
    temperature: float = 0.0,
    max_tokens: int = 512,
    provider_override: str | None = None,
    model_id_override: str | None = None,
    boto_session: Any = None,
    ssm_client_factory: Callable[[], Any] | None = None,
    request_timeout_seconds: float | None = None,
) -> Any:
    """Instantiate the configured Strands Model provider (`BedrockModel` or `GeminiModel`)."""
    provider, model_id = resolve_provider_and_model(
        role,
        provider_override=provider_override,
        model_id_override=model_id_override,
    )
    if not model_id or model_id.startswith("PLACEHOLDER"):
        raise ValueError(f"Model ID is not configured for provider '{provider}' role '{role}'.")

    if provider == "bedrock":
        from strands.models import BedrockModel

        kwargs: dict[str, Any] = {
            "model_id": model_id,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "streaming": False,
        }
        if boto_session is not None:
            kwargs["boto_session"] = boto_session
        return BedrockModel(**kwargs)

    from strands.models.gemini import GeminiModel

    api_key = get_gemini_api_key(ssm_client_factory=ssm_client_factory)
    # Gemini requires deadline >= 10s (10000 ms); cap below Lambda timeout so retries/errors return cleanly.
    default_timeout_s = 15.0 if role == "chat" else 25.0
    timeout_ms = max(10_000, int((request_timeout_seconds or default_timeout_s) * 1000))
    return GeminiModel(
        client_args={
            "api_key": api_key,
            "http_options": {
                "timeout": timeout_ms,
                "retry_options": {"attempts": 1},
            },
        },
        model_id=model_id,
        params={
            "temperature": temperature,
            # Thinking/flash models may allocate reasoning tokens inside max_output_tokens.
            "max_output_tokens": max(max_tokens, 2048),
        },
    )


def _create_gemini_client(api_key: str, *, timeout_ms: int = 25_000) -> Any:
    from google import genai
    from google.genai import types

    return genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(
            timeout=max(10_000, timeout_ms),
            retry_options=types.HttpRetryOptions(attempts=1),
        ),
    )


def _call_gemini_tool_with_retry(
    *,
    model_id: str,
    system_prompt: str,
    contents: Any,
    tool_name: str,
    tool_description: str,
    json_schema: dict[str, Any],
    temperature: float = 0.0,
    max_output_tokens: int = 2048,
    timeout_ms: int = 25_000,
    error_context: str = "Gemini",
    gemini_client: Any = None,
    ssm_client_factory: Callable[[], Any] | None = None,
    max_attempts: int = 3,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    from google.genai import types

    api_key = "" if gemini_client is not None else get_gemini_api_key(ssm_client_factory=ssm_client_factory)
    client = gemini_client or _create_gemini_client(api_key, timeout_ms=timeout_ms)

    func_decl = types.FunctionDeclaration(
        name=tool_name,
        description=tool_description,
        parameters_json_schema=json_schema,
    )
    config = types.GenerateContentConfig(
        system_instruction=system_prompt,
        temperature=temperature,
        # Respect thinking/flash model minimum output budget so tool calls aren't truncated.
        max_output_tokens=max(max_output_tokens, 2048),
        tools=[types.Tool(function_declarations=[func_decl])],
        tool_config=types.ToolConfig(
            function_calling_config=types.FunctionCallingConfig(
                mode="ANY",
                allowed_function_names=[tool_name],
            )
        ),
    )

    response: Any = None
    for attempt in range(max_attempts):
        try:
            response = client.models.generate_content(
                model=model_id,
                contents=contents,
                config=config,
            )
            break
        except Exception as exc:
            if is_retryable_llm_error(exc) and attempt < max_attempts - 1:
                sleep_fn(random.uniform(0.2, 0.8 * (2**attempt)))
                continue
            raise RuntimeError(
                f"{error_context} call failed ({safe_llm_error_code(exc)}): "
                f"{redact_error_message(exc, [api_key])}"
            ) from exc

    candidates = getattr(response, "candidates", None) or []
    candidate = candidates[0] if candidates else None
    finish_reason_raw = getattr(candidate, "finish_reason", None)
    finish_reason = str(getattr(finish_reason_raw, "name", finish_reason_raw) or "").upper()
    if finish_reason in _GEMINI_REFUSAL_FINISH_REASONS:
        stop_reason = "content_filtered"
    else:
        stop_reason = "tool_use"

    content_blocks: list[dict[str, Any]] = []
    cand_content = getattr(candidate, "content", None)
    for part in getattr(cand_content, "parts", None) or []:
        fc = getattr(part, "function_call", None)
        if fc is not None:
            args = getattr(fc, "args", None)
            if isinstance(args, dict):
                tool_input = args
            elif hasattr(args, "to_dict"):
                tool_input = args.to_dict()
            else:
                tool_input = dict(args) if args is not None else {}
            content_blocks.append(
                {
                    "toolUse": {
                        "name": getattr(fc, "name", tool_name),
                        "input": tool_input,
                    }
                }
            )

    usage_meta = getattr(response, "usage_metadata", None)
    in_tok = int(getattr(usage_meta, "prompt_token_count", 0) or 0)
    out_tok = int(getattr(usage_meta, "candidates_token_count", 0) or 0)
    tot_tok = int(getattr(usage_meta, "total_token_count", 0) or (in_tok + out_tok))

    return {
        "stopReason": stop_reason,
        "output": {"message": {"role": "assistant", "content": content_blocks}},
        "usage": {
            "inputTokens": in_tok,
            "outputTokens": out_tok,
            "totalTokens": tot_tok,
        },
    }


def _call_bedrock_converse_with_retry(
    *,
    model_id: str,
    system_prompt: str,
    content_blocks: list[dict[str, Any]],
    tool_config: dict[str, Any],
    temperature: float = 0.0,
    max_tokens: int = 1024,
    bedrock_client: Any = None,
    max_attempts: int = 3,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    client = bedrock_client or _get_bedrock_client()
    converse_kwargs = {
        "modelId": model_id,
        "system": [{"text": system_prompt}],
        "messages": [{"role": "user", "content": content_blocks}],
        "inferenceConfig": {
            "temperature": temperature,
            "maxTokens": max_tokens,
        },
        "toolConfig": tool_config,
    }
    for attempt in range(max_attempts):
        try:
            return client.converse(**converse_kwargs)
        except ClientError as exc:
            if is_retryable_llm_error(exc) and attempt < max_attempts - 1:
                sleep_fn(random.uniform(0.2, 0.8 * (2**attempt)))
                continue
            raise
    raise RuntimeError("Bedrock retries exhausted.")


def _call_gemini_vision_with_retry(
    *,
    model_id: str,
    system_prompt: str,
    user_prompt: str,
    content_type: str,
    file_bytes: bytes,
    tool_name: str,
    tool_description: str,
    json_schema: dict[str, Any],
    gemini_client: Any = None,
    ssm_client_factory: Callable[[], Any] | None = None,
    max_attempts: int = 3,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    from google.genai import types

    contents = [
        types.Part.from_bytes(data=file_bytes, mime_type=content_type),
        user_prompt,
    ]
    return _call_gemini_tool_with_retry(
        model_id=model_id,
        system_prompt=system_prompt,
        contents=contents,
        tool_name=tool_name,
        tool_description=tool_description,
        json_schema=json_schema,
        temperature=0.0,
        max_output_tokens=2048,
        timeout_ms=25_000,
        error_context="Gemini vision",
        gemini_client=gemini_client,
        ssm_client_factory=ssm_client_factory,
        max_attempts=max_attempts,
        sleep_fn=sleep_fn,
    )


def invoke_vision_extraction(
    *,
    system_prompt: str,
    user_prompt: str,
    content_type: str,
    file_bytes: bytes,
    tool_name: str,
    tool_description: str,
    json_schema: dict[str, Any],
    tool_config: dict[str, Any],
    media_block: dict[str, Any] | None = None,
    provider_override: str | None = None,
    model_id_override: str | None = None,
    bedrock_client: Any = None,
    gemini_client: Any = None,
    ssm_client_factory: Callable[[], Any] | None = None,
    max_attempts: int = 3,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> tuple[str, str, dict[str, Any]]:
    """
    Invoke the active LLM vision provider ('bedrock' default or 'gemini') using the
    same forced-tool JSON schema contract. Returns `(provider, model_id, canonical_response)`.
    """
    provider, model_id = resolve_provider_and_model(
        "vision",
        provider_override=provider_override,
        model_id_override=model_id_override,
    )
    if not model_id or model_id.startswith("PLACEHOLDER"):
        raise ValueError(f"Vision model ID is not configured for provider '{provider}'.")

    if provider == "gemini":
        resp = _call_gemini_vision_with_retry(
            model_id=model_id,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            content_type=content_type,
            file_bytes=file_bytes,
            tool_name=tool_name,
            tool_description=tool_description,
            json_schema=json_schema,
            gemini_client=gemini_client,
            ssm_client_factory=ssm_client_factory,
            max_attempts=max_attempts,
            sleep_fn=sleep_fn,
        )
        return provider, model_id, resp

    resp = _call_bedrock_converse_with_retry(
        model_id=model_id,
        system_prompt=system_prompt,
        content_blocks=[media_block, {"text": user_prompt}],
        tool_config=tool_config,
        temperature=0.0,
        max_tokens=1024,
        bedrock_client=bedrock_client,
        max_attempts=max_attempts,
        sleep_fn=sleep_fn,
    )
    return provider, model_id, resp


def invoke_structured_text_tool(
    *,
    role: str = "voice_edit",
    system_prompt: str,
    user_prompt: str,
    tool_name: str,
    tool_description: str,
    json_schema: dict[str, Any],
    tool_config: dict[str, Any] | None = None,
    max_tokens: int = 512,
    temperature: float = 0.0,
    request_timeout_seconds: float | None = None,
    provider_override: str | None = None,
    model_id_override: str | None = None,
    bedrock_client: Any = None,
    gemini_client: Any = None,
    ssm_client_factory: Callable[[], Any] | None = None,
    max_attempts: int = 3,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> tuple[str, str, dict[str, Any]]:
    """
    Invoke the active LLM provider ('bedrock' default or 'gemini') for structured
    text-to-tool JSON output with temperature 0 and backoff retries.
    """
    provider, model_id = resolve_provider_and_model(
        role,
        provider_override=provider_override,
        model_id_override=model_id_override,
    )
    if not model_id or model_id.startswith("PLACEHOLDER"):
        raise ValueError(f"Model ID is not configured for provider '{provider}' role '{role}'.")

    if provider == "gemini":
        timeout_ms = max(10_000, int((request_timeout_seconds or 18.0) * 1000))
        resp = _call_gemini_tool_with_retry(
            model_id=model_id,
            system_prompt=system_prompt,
            contents=user_prompt,
            tool_name=tool_name,
            tool_description=tool_description,
            json_schema=json_schema,
            temperature=temperature,
            max_output_tokens=max_tokens,
            timeout_ms=timeout_ms,
            error_context=f"Gemini {role}",
            gemini_client=gemini_client,
            ssm_client_factory=ssm_client_factory,
            max_attempts=max_attempts,
            sleep_fn=sleep_fn,
        )
        return provider, model_id, resp

    effective_tool_config = tool_config or {
        "tools": [
            {
                "toolSpec": {
                    "name": tool_name,
                    "description": tool_description,
                    "inputSchema": {"json": json_schema},
                }
            }
        ]
    }
    resp = _call_bedrock_converse_with_retry(
        model_id=model_id,
        system_prompt=system_prompt,
        content_blocks=[{"text": user_prompt}],
        tool_config=effective_tool_config,
        temperature=temperature,
        max_tokens=max_tokens,
        bedrock_client=bedrock_client,
        max_attempts=max_attempts,
        sleep_fn=sleep_fn,
    )
    return provider, model_id, resp


def transcribe_audio(
    audio_bytes: bytes,
    mime_type: str = "audio/ogg",
    *,
    language_hint: str = "en",
    provider_override: str | None = None,
    model_id_override: str | None = None,
    gemini_client: Any = None,
    ssm_client_factory: Callable[[], Any] | None = None,
) -> str:
    """
    Transcribe short voice note bytes using the active provider abstraction.
    Audio bytes are used in-memory only and never logged or persisted.
    """
    if not audio_bytes:
        raise ValueError("Audio payload is empty.")
    provider, model_id = resolve_provider_and_model(
        "chat",
        provider_override=provider_override,
        model_id_override=model_id_override,
    )
    if provider != "gemini":
        raise RuntimeError(f"Audio transcription is not supported on provider '{provider}'.")

    from google.genai import types  # lazy import

    api_key = get_gemini_api_key(ssm_client_factory=ssm_client_factory)
    client = gemini_client or _create_gemini_client(api_key)
    prompt = (
        f"Transcribe this short voice message verbatim (language hint: {language_hint}; "
        "may be English, Hindi, or Hinglish). Return only the transcribed text with no commentary."
    )
    contents = types.Content(
        role="user",
        parts=[
            types.Part.from_bytes(data=bytes(audio_bytes), mime_type=mime_type or "audio/ogg"),
            types.Part.from_text(text=prompt),
        ],
    )
    try:
        resp = client.models.generate_content(
            model=model_id,
            contents=contents,
            config=types.GenerateContentConfig(temperature=0.0, max_output_tokens=256),
        )
        text = str(getattr(resp, "text", "") or "").strip()
        return " ".join(text.split())
    except Exception as exc:
        raise RuntimeError(redact_error_message(exc, [api_key])) from exc


def warm_up_cold_start() -> None:
    """Eagerly fetch and cache the SSM Gemini key during Lambda cold start if Gemini is active."""
    try:
        if (
            os.environ.get("AWS_LAMBDA_FUNCTION_NAME")
            and get_llm_provider() == "gemini"
            and get_gemini_api_key_param()
        ):
            get_gemini_api_key()
    except Exception:
        # Never crash module import on cold start; handler will degrade gracefully.
        pass


warm_up_cold_start()
