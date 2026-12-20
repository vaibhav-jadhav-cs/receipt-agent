"""Unit tests for the Cognito PostConfirmation welcome email Lambda."""

from __future__ import annotations

import importlib.util
import io
import logging
import sys
from pathlib import Path
from typing import Any

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

ROOT_DIR = Path(__file__).resolve().parents[2]
BACKEND_DIR = ROOT_DIR / "backend"
LAYER_PYTHON_DIR = BACKEND_DIR / "layers" / "common" / "python"
HANDLER_PATH = BACKEND_DIR / "functions" / "welcome_email" / "app.py"

if str(LAYER_PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(LAYER_PYTHON_DIR))

from utils import JsonFormatter  # noqa: E402


def _load_handler():
    spec = importlib.util.spec_from_file_location("welcome_email_app", str(HANDLER_PATH))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["welcome_email_app"] = mod
    spec.loader.exec_module(mod)
    return mod


welcome_app = _load_handler()


def _cognito_event(trigger_source: str = "PostConfirmation_ConfirmSignUp", email: str = "newuser@example.com") -> dict[str, Any]:
    return {
        "version": "1",
        "triggerSource": trigger_source,
        "userPoolId": "us-east-1_abc123",
        "userName": "user-sub-1",
        "request": {
            "userAttributes": {
                "sub": "user-sub-1",
                "email": email,
                "email_verified": "true",
            }
        },
        "response": {},
    }


@mock_aws
def test_welcome_email_sent_on_confirm_signup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("WELCOME_EMAIL_FROM_ADDRESS", "noreply@receiptagent.example")
    monkeypatch.setenv("SES_REGION", "us-east-1")
    monkeypatch.setenv("TELEGRAM_BOT_USERNAME", "ReceiptAgentBot")
    monkeypatch.setenv("FRONTEND_BASE_URL", "http://localhost:5173")

    ses = boto3.client("ses", region_name="us-east-1")
    ses.verify_email_identity(EmailAddress="noreply@receiptagent.example")

    captured: list[dict[str, Any]] = []
    orig_send = ses.send_email

    def spy_send_email(**kwargs):
        captured.append(kwargs)
        return orig_send(**kwargs)

    ses.send_email = spy_send_email  # type: ignore[method-assign]

    evt = _cognito_event()
    result = welcome_app.lambda_handler(evt, None, ses_client=ses)
    assert result is evt
    assert len(captured) == 1

    msg = captured[0]["Message"]
    text_body = msg["Body"]["Text"]["Data"]
    html_body = msg["Body"]["Html"]["Data"]
    assert captured[0]["Source"] == "noreply@receiptagent.example"
    assert captured[0]["Destination"]["ToAddresses"] == ["newuser@example.com"]
    assert "@ReceiptAgentBot" in text_body
    assert "https://t.me/ReceiptAgentBot" in text_body
    assert "https://t.me/ReceiptAgentBot" in html_body
    for cmd in ("/summary", "/subscriptions", "/warranties", "/help"):
        assert cmd in text_body
        assert cmd in html_body


def test_welcome_email_skips_non_signup_and_empty_sender(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WELCOME_EMAIL_FROM_ADDRESS", "noreply@receiptagent.example")

    class _NoCallSes:
        def send_email(self, **kwargs):
            raise AssertionError("SES should not be called")

    evt_forgot = _cognito_event(trigger_source="PostConfirmation_ConfirmForgotPassword")
    assert welcome_app.lambda_handler(evt_forgot, None, ses_client=_NoCallSes()) is evt_forgot

    monkeypatch.setenv("WELCOME_EMAIL_FROM_ADDRESS", "")
    evt_signup = _cognito_event()
    assert welcome_app.lambda_handler(evt_signup, None, ses_client=_NoCallSes()) is evt_signup


def test_welcome_email_swallows_ses_error_and_never_logs_email(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WELCOME_EMAIL_FROM_ADDRESS", "noreply@receiptagent.example")
    monkeypatch.setenv("TELEGRAM_BOT_USERNAME", "ReceiptAgentBot")

    class _FailingSes:
        def send_email(self, **kwargs):
            raise ClientError(
                {"Error": {"Code": "MessageRejected", "Message": "Email address is not verified."}},
                "SendEmail",
            )

    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    old_handlers = list(welcome_app.logger.handlers)
    welcome_app.logger.handlers = [handler]
    try:
        evt = _cognito_event(email="private.person@example.com")
        result = welcome_app.lambda_handler(evt, None, ses_client=_FailingSes())
        assert result is evt
        logs = stream.getvalue()
        assert "MessageRejected" in logs
        assert "private.person@example.com" not in logs
    finally:
        welcome_app.logger.handlers = old_handlers
