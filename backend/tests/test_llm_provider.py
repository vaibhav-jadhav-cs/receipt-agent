"""Tests for llm_provider abstraction: Bedrock/Gemini selection, SSM cold-start cache, dual vision stubs, and secret redaction."""

from __future__ import annotations

import importlib.util
import io
import json
import sys
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import boto3
import pytest
from botocore.stub import ANY, Stubber
from moto import mock_aws
from PIL import Image
from strands.models import BedrockModel
from strands.models.gemini import GeminiModel

ROOT_DIR = Path(__file__).resolve().parents[2]
LAYER_PYTHON_DIR = ROOT_DIR / "backend" / "layers" / "common" / "python"
VISION_PATH = ROOT_DIR / "backend" / "functions" / "extract_bedrock_vision" / "app.py"
CATEGORIZE_PATH = ROOT_DIR / "backend" / "functions" / "categorize_agent" / "app.py"
CHAT_PATH = ROOT_DIR / "backend" / "functions" / "chat_agent" / "app.py"
INJECTION_FIXTURE = Path(__file__).resolve().parent / "fixtures" / "prompt_injection_receipt.json"

if str(LAYER_PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(LAYER_PYTHON_DIR))

import llm_provider  # noqa: E402
from utils import JsonFormatter, get_logger  # noqa: E402

_v_spec = importlib.util.spec_from_file_location("extract_vision_app_dual", VISION_PATH)
assert _v_spec and _v_spec.loader
vision_app = importlib.util.module_from_spec(_v_spec)
_v_spec.loader.exec_module(vision_app)

_c_spec = importlib.util.spec_from_file_location("categorize_app_dual", CATEGORIZE_PATH)
assert _c_spec and _c_spec.loader
categorize_app = importlib.util.module_from_spec(_c_spec)
_c_spec.loader.exec_module(categorize_app)

_ch_spec = importlib.util.spec_from_file_location("chat_app_dual", CHAT_PATH)
assert _ch_spec and _ch_spec.loader
chat_app = importlib.util.module_from_spec(_ch_spec)
_ch_spec.loader.exec_module(chat_app)


@pytest.fixture(autouse=True)
def clean_env_and_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    llm_provider.clear_api_key_cache()
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.delenv("GEMINI_MODEL_ID", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY_PARAM", raising=False)


def _sample_jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (24, 24), color=(230, 230, 230)).save(buf, format="JPEG")
    return buf.getvalue()


def test_provider_selection_defaults_and_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CATEGORIZER_MODEL_ID", "us.amazon.nova-micro-v1:0")
    model_default = llm_provider.create_strands_model(role="categorizer")
    assert isinstance(model_default, BedrockModel)

    monkeypatch.setenv("LLM_PROVIDER", "invalid-provider")
    with pytest.raises(ValueError, match="Unsupported LLM_PROVIDER"):
        llm_provider.resolve_provider_and_model("chat")


@mock_aws
def test_ssm_api_key_fetch_caches_in_memory_and_redacts_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    ssm = boto3.client("ssm", region_name="us-east-1")
    ssm.put_parameter(
        Name="/receipt-agent/dev/gemini-api-key",
        Value="AIzaSyFakeSecretKey1234567890ABCDEF",
        Type="SecureString",
    )
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_MODEL_ID", "gemini-3.8-flash")
    monkeypatch.setenv("GEMINI_API_KEY_PARAM", "/receipt-agent/dev/gemini-api-key")

    call_count = 0

    def _ssm_factory() -> Any:
        nonlocal call_count
        call_count += 1
        return boto3.client("ssm", region_name="us-east-1")

    key1 = llm_provider.get_gemini_api_key(ssm_client_factory=_ssm_factory)
    key2 = llm_provider.get_gemini_api_key(ssm_client_factory=_ssm_factory)
    assert key1 == "AIzaSyFakeSecretKey1234567890ABCDEF"
    assert key2 == key1
    assert call_count == 1  # Cached in memory after first SSM read!

    # Strands agent model provider resolves to GeminiModel for both categorizer and chat roles
    cat_model = llm_provider.create_strands_model(role="categorizer")
    chat_model = llm_provider.create_strands_model(role="chat")
    assert isinstance(cat_model, GeminiModel)
    assert isinstance(chat_model, GeminiModel)

    # Error messages and structured logs must never expose the key
    leaky_msg = "HTTP 403 https://generativelanguage.googleapis.com/v1?key=AIzaSyFakeSecretKey1234567890ABCDEF"
    redacted = llm_provider.redact_error_message(leaky_msg)
    assert "AIzaSyFakeSecretKey1234567890ABCDEF" not in redacted
    assert "[REDACTED]" in redacted

    import logging

    record = logging.LogRecord(
        name="test", level=logging.ERROR, pathname="", lineno=1, msg=leaky_msg, args=(), exc_info=None
    )
    formatted = JsonFormatter().format(record)
    assert "AIzaSyFakeSecretKey1234567890ABCDEF" not in formatted


def _make_fake_gemini_vision_client(
    tool_input: dict[str, Any] | None = None,
    *,
    finish_reason: str = "STOP",
    raise_errors: list[Exception] | None = None,
) -> Any:
    attempts = {"count": 0}
    errors_queue = list(raise_errors or [])

    class _Models:
        def generate_content(self, **kwargs: Any) -> Any:
            attempts["count"] += 1
            if errors_queue:
                raise errors_queue.pop(0)
            parts = []
            if tool_input is not None:
                parts.append(
                    SimpleNamespace(
                        function_call=SimpleNamespace(name="record_extracted_receipt", args=tool_input)
                    )
                )
            return SimpleNamespace(
                candidates=[
                    SimpleNamespace(
                        finish_reason=finish_reason,
                        content=SimpleNamespace(parts=parts),
                    )
                ],
                usage_metadata=SimpleNamespace(
                    prompt_token_count=210,
                    candidates_token_count=85,
                    total_token_count=295,
                ),
            )

    return SimpleNamespace(models=_Models(), attempts=attempts)


@pytest.mark.parametrize("provider", ["bedrock", "gemini"])
def test_structured_vision_output_and_prompt_injection_both_providers(
    provider: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Identical tool schema validation and prompt-injection fixture work across Bedrock and Gemini."""
    fixture = json.loads(INJECTION_FIXTURE.read_text(encoding="utf-8"))
    expected_input = fixture["stubbedBedrockConverseResponse"]["output"]["message"]["content"][0]["toolUse"]["input"]
    json_schema = vision_app._TOOL_CONFIG["tools"][0]["toolSpec"]["inputSchema"]["json"]

    monkeypatch.setenv("LLM_PROVIDER", provider)
    if provider == "bedrock":
        monkeypatch.setenv("BEDROCK_MODEL_ID", "us.amazon.nova-lite-v1:0")
        bedrock_client = boto3.client("bedrock-runtime", region_name="us-east-1")
        with Stubber(bedrock_client) as stubber:
            stubber.add_response("converse", fixture["stubbedBedrockConverseResponse"])
            used_provider, _, raw = llm_provider.invoke_vision_extraction(
                system_prompt=vision_app._SYSTEM_PROMPT,
                user_prompt=vision_app._USER_PROMPT,
                content_type="image/jpeg",
                file_bytes=_sample_jpeg(),
                tool_name=vision_app._TOOL_NAME,
                tool_description="desc",
                json_schema=json_schema,
                tool_config=vision_app._TOOL_CONFIG,
                media_block=vision_app._build_media_block("image/jpeg", _sample_jpeg()),
                bedrock_client=bedrock_client,
            )
    else:
        monkeypatch.setenv("GEMINI_MODEL_ID", "gemini-3.8-flash")
        fake_gemini = _make_fake_gemini_vision_client(expected_input)
        used_provider, _, raw = llm_provider.invoke_vision_extraction(
            system_prompt=vision_app._SYSTEM_PROMPT,
            user_prompt=vision_app._USER_PROMPT,
            content_type="image/jpeg",
            file_bytes=_sample_jpeg(),
            tool_name=vision_app._TOOL_NAME,
            tool_description="desc",
            json_schema=json_schema,
            tool_config=vision_app._TOOL_CONFIG,
            gemini_client=fake_gemini,
        )

    assert used_provider == provider
    source_name = "gemini_vision" if provider == "gemini" else "bedrock_vision"
    parsed = vision_app.validate_and_normalize_bedrock_output(raw, source_name=source_name)
    assert parsed["vendorName"] == "Sharma General Store"
    assert parsed["invoiceDate"] == "2026-12-15"
    assert parsed["total"] == Decimal("450.00")
    assert parsed["source"] == source_name


def test_gemini_vision_retries_and_schema_or_safety_refusal_rejected() -> None:
    class _RateLimitErr(Exception):
        code = 429
        status = "RESOURCE_EXHAUSTED"

    valid_payload = {
        "vendorName": "Kirana Mart",
        "invoiceDate": "18/12/2026",
        "total": "150.00",
        "lineItems": [],
        "fieldConfidence": {"vendorName": 90, "invoiceDate": 88, "total": 92},
    }
    sleeps: list[float] = []
    fake_retry = _make_fake_gemini_vision_client(
        valid_payload, raise_errors=[_RateLimitErr("rate limit"), _RateLimitErr("rate limit")]
    )
    _, _, raw_retry = llm_provider.invoke_vision_extraction(
        system_prompt=vision_app._SYSTEM_PROMPT,
        user_prompt=vision_app._USER_PROMPT,
        content_type="image/jpeg",
        file_bytes=_sample_jpeg(),
        tool_name=vision_app._TOOL_NAME,
        tool_description="desc",
        json_schema=vision_app._TOOL_CONFIG["tools"][0]["toolSpec"]["inputSchema"]["json"],
        tool_config=vision_app._TOOL_CONFIG,
        provider_override="gemini",
        model_id_override="gemini-3.8-flash",
        gemini_client=fake_retry,
        sleep_fn=sleeps.append,
    )
    assert len(sleeps) == 2
    assert fake_retry.attempts["count"] == 3
    parsed = vision_app.validate_and_normalize_bedrock_output(raw_retry, source_name="gemini_vision")
    assert parsed["total"] == Decimal("150.00")

    # Safety refusal must be rejected identically to Bedrock refusal
    refusal_client = _make_fake_gemini_vision_client(None, finish_reason="SAFETY")
    _, _, raw_refusal = llm_provider.invoke_vision_extraction(
        system_prompt=vision_app._SYSTEM_PROMPT,
        user_prompt=vision_app._USER_PROMPT,
        content_type="image/jpeg",
        file_bytes=_sample_jpeg(),
        tool_name=vision_app._TOOL_NAME,
        tool_description="desc",
        json_schema=vision_app._TOOL_CONFIG["tools"][0]["toolSpec"]["inputSchema"]["json"],
        tool_config=vision_app._TOOL_CONFIG,
        provider_override="gemini",
        model_id_override="gemini-3.8-flash",
        gemini_client=refusal_client,
    )
    with pytest.raises(vision_app.BedrockSchemaError):
        vision_app.validate_and_normalize_bedrock_output(raw_refusal)


@mock_aws
def test_graceful_failure_paths_with_gemini_unconfigured_or_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """Missing Gemini key / SSM error degrades gracefully in vision, categorize, and chat."""
    s3 = boto3.client("s3", region_name="us-east-1")
    s3.create_bucket(Bucket="test-dual-bucket")
    s3.put_object(Bucket="test-dual-bucket", Key="uploads/u1/r1/original.jpg", Body=_sample_jpeg(), ContentType="image/jpeg")

    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    for tbl, pk, sk in [
        ("cnt", "userId", "counterKey"),
        ("cats", "userId", "categoryName"),
        ("corr", "userId", "vendorKey"),
    ]:
        t = ddb.create_table(
            TableName=tbl,
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[
                {"AttributeName": pk, "AttributeType": "S"},
                {"AttributeName": sk, "AttributeType": "S"},
            ],
            KeySchema=[
                {"AttributeName": pk, "KeyType": "HASH"},
                {"AttributeName": sk, "KeyType": "RANGE"},
            ],
        )
        t.wait_until_exists()

    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_MODEL_ID", "gemini-3.5-flash-lite")
    monkeypatch.setenv("GEMINI_API_KEY_PARAM", "/receipt-agent/dev/missing-key")
    monkeypatch.setenv("USAGE_COUNTERS_TABLE", "cnt")
    monkeypatch.setenv("CATEGORIES_TABLE", "cats")
    monkeypatch.setenv("CORRECTIONS_TABLE", "corr")
    monkeypatch.setenv("EXPENSES_TABLE", "exp-unused")

    v_res = vision_app.lambda_handler(
        {"userId": "u1", "receiptId": "r1", "bucket": "test-dual-bucket", "key": "uploads/u1/r1/original.jpg"},
        None,
    )
    assert v_res["skipped"] is True
    assert v_res["issues"][0]["code"] == "LLM_FALLBACK_FAILED"

    cat_res = categorize_app.categorize_expense(
        user_id="u1",
        receipt_id="r1",
        extraction={"vendorName": "Unknown Mart", "total": "100.00"},
        existing_issues=[],
        existing_needs_review=False,
    )
    assert cat_res["category"] is None
    assert any(i["code"] == "CATEGORISATION_FAILED" for i in cat_res["issues"])

    chat_res = chat_app.run_chat_turn(
        user_id="u1",
        session_id="s1",
        message="How much did I spend?",
        prior_messages=[],
    )
    assert chat_res["ok"] is False
    assert chat_res["statusCode"] == 503
    assert chat_res["code"] in ("PROVIDER_UNAVAILABLE", "CONFIG_ERROR")


@mock_aws
def test_chat_agent_uses_llm_provider_gemini_ssm_without_bedrock(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    Regression test: when LLM_PROVIDER=gemini, chat_agent reads the API key from SSM
    Parameter Store, configures GeminiModel with bounded HTTP timeout, and makes ZERO
    Bedrock calls even when CHAT_MODEL_ID is still PLACEHOLDER.
    """
    ssm = boto3.client("ssm", region_name="us-east-1")
    ssm.put_parameter(
        Name="/receipt-agent/dev/gemini-api-key",
        Value="AIzaSyDummyGeminiTestKey1234567890",
        Type="SecureString",
    )

    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    for tbl, pk, sk in [
        ("chat-exp", "userId", "expenseId"),
        ("chat-sess", "userId", "sessionId"),
        ("chat-cnt", "userId", "counterKey"),
    ]:
        t = ddb.create_table(
            TableName=tbl,
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[
                {"AttributeName": pk, "AttributeType": "S"},
                {"AttributeName": sk, "AttributeType": "S"},
            ],
            KeySchema=[
                {"AttributeName": pk, "KeyType": "HASH"},
                {"AttributeName": sk, "KeyType": "RANGE"},
            ],
        )
        t.wait_until_exists()

    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_MODEL_ID", "gemini-3.5-flash-lite")
    monkeypatch.setenv("GEMINI_API_KEY_PARAM", "/receipt-agent/dev/gemini-api-key")
    monkeypatch.setenv("CHAT_MODEL_ID", "PLACEHOLDER_SET_CHAT_MODEL_ID")
    monkeypatch.setenv("EXPENSES_TABLE", "chat-exp")
    monkeypatch.setenv("CHAT_SESSIONS_TABLE", "chat-sess")
    monkeypatch.setenv("USAGE_COUNTERS_TABLE", "chat-cnt")

    # Fail loudly if BedrockModel or bedrock-runtime is ever touched.
    import strands.models.bedrock as strands_bedrock

    monkeypatch.setattr(
        strands_bedrock,
        "BedrockModel",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("BedrockModel must not be called when LLM_PROVIDER=gemini")),
    )

    built_model = chat_app._create_chat_model("gemini-3.5-flash-lite")
    assert isinstance(built_model, GeminiModel)
    assert built_model.get_config()["model_id"] == "gemini-3.5-flash-lite"
    assert built_model.client_args["api_key"] == "AIzaSyDummyGeminiTestKey1234567890"
    http_opts = built_model.client_args.get("http_options") or {}
    assert http_opts.get("timeout", 0) >= 10_000
    assert (http_opts.get("retry_options") or {}).get("attempts") == 1

    # Also prove _handle_post_chat resolves cleanly via GeminiModel without touching Bedrock
    async def _fake_stream(*args: Any, **kwargs: Any) -> Any:
        yield {"messageStart": {"role": "assistant"}}
        yield {"contentBlockStart": {"start": {}}}
        yield {"contentBlockDelta": {"delta": {"text": "No expenses matched."}}}
        yield {"contentBlockStop": {}}
        yield {"messageStop": {"stopReason": "end_turn"}}
        yield {"metadata": {"usage": {"inputTokens": 25, "outputTokens": 6, "totalTokens": 31}}}

    monkeypatch.setattr(GeminiModel, "stream", _fake_stream)

    resp = chat_app.lambda_handler(
        {
            "requestContext": {
                "http": {"method": "POST"},
                "authorizer": {"jwt": {"claims": {"sub": "user-gemini-1"}}},
            },
            "rawPath": "/chat",
            "body": json.dumps({"message": "How much did I spend this month?"}),
        },
        None,
    )
    assert resp["statusCode"] == 200
    body = json.loads(resp["body"])
    assert body["answer"] == "No expenses matched."


def test_template_chat_agent_matches_categorize_agent_ssm_scoping() -> None:
    """Verify ChatAgentFunction has identical LLM_PROVIDER env vars and single-param SSM IAM as CategorizeAgentFunction."""
    import yaml

    class _CfnLoader(yaml.SafeLoader):
        pass

    for tag in ("!Ref", "!GetAtt", "!Sub"):
        _CfnLoader.add_constructor(tag, lambda loader, node: loader.construct_scalar(node))
    for tag in ("!If", "!Not", "!Equals"):
        _CfnLoader.add_constructor(
            tag,
            lambda loader, node: loader.construct_sequence(node)
            if isinstance(node, yaml.SequenceNode)
            else loader.construct_scalar(node),
        )

    template = yaml.load((ROOT_DIR / "template.yaml").read_text(encoding="utf-8"), Loader=_CfnLoader)
    assert template["Parameters"]["GeminiModelId"]["Default"] == "gemini-3.5-flash-lite"

    for fn_name in ("ChatAgentFunction", "CategorizeAgentFunction", "ExtractBedrockVisionFunction"):
        props = template["Resources"][fn_name]["Properties"]
        env_vars = props["Environment"]["Variables"]
        assert "LLM_PROVIDER" in env_vars
        assert "GEMINI_MODEL_ID" in env_vars
        assert "GEMINI_API_KEY_PARAM" in env_vars

        stmts = props["Policies"][0]["Statement"]
        ssm_stmt = next(s for s in stmts if isinstance(s, dict) and s.get("Sid") == "AllowReadGeminiApiKeyFromSsm")
        assert ssm_stmt["Action"] == ["ssm:GetParameter"]
        assert ssm_stmt["Resource"] == "arn:${AWS::Partition}:ssm:${AWS::Region}:${AWS::AccountId}:parameter${GeminiApiKeyParamName}"
