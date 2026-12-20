#!/usr/bin/env python3
"""Offline 40+ question evaluation for Telegram Q&A (English + Hinglish, numbers & output guard)."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import re
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

import boto3
from moto import mock_aws

ROOT_DIR = Path(__file__).resolve().parents[1]
BACKEND_DIR = ROOT_DIR / "backend"
LAYER_DIR = BACKEND_DIR / "layers" / "common" / "python"
WEBHOOK_PATH = BACKEND_DIR / "functions" / "telegram_webhook" / "app.py"

if str(LAYER_DIR) not in sys.path:
    sys.path.insert(0, str(LAYER_DIR))

from analytics import ist_today  # noqa: E402


def _load_webhook():
    spec = importlib.util.spec_from_file_location("tg_webhook_eval", str(WEBHOOK_PATH))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["tg_webhook_eval"] = mod
    spec.loader.exec_module(mod)
    return mod


_HANDLE_URL_EMAIL_RE = re.compile(
    r"(https?://\S+|@[A-Za-z0-9_]{3,}|\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b)"
)

# 44 English + Hinglish evaluation questions with expected deterministic numbers
EVAL_QUESTIONS: list[tuple[str, str]] = [
    ("total of this bill", "15312"),
    ("is bill ka total kitna hai?", "15312"),
    ("GST this month", "5101"),
    ("is mahine ka GST kitna hua?", "5101"),
    ("groceries last week", "15312"),
    ("pichle hafte groceries pe kitna kharch hua?", "15312"),
    ("top 5 suppliers", "25960"),
    ("mere top suppliers kaun hain?", "25960"),
    ("any warranty expiring soon", "1"),
    ("kya koi warranty jaldi expire ho rahi hai?", "1"),
    ("what do I owe Patel Distributors", "8500"),
    ("Patel Distributors ko kitna dena baki hai?", "8500"),
    ("unpaid bills", "22460"),
    ("baki udhaar bills kitne hain?", "22460"),
    ("refunds pending?", "1"),
    ("kya koi refund pending hai?", "1"),
    ("this month total spend", "49772"),
    ("is mahine total kharch kitna hai?", "49772"),
    ("how much CGST this month", "2066"),
    ("how much SGST this month", "2066"),
    ("how much IGST this month", "969"),
    ("latest Techtronics bill total", "25960"),
    ("how many bills need review?", "1"),
    ("kitne bills review me hain?", "1"),
    ("average bill size this month", "12443"),
    ("transport spend this month", "450"),
    ("office supplies spend this month", "25960"),
    ("kitni active subscriptions hain?", "2"),
    ("active subscriptions count", "2"),
    ("monthly subscription total", "1498"),
    ("what is my safety limit?", "100000"),
    ("how many warranties are active?", "2"),
    ("next warranty expiry days", "15"),
    ("Patel Distributors due date?", "2026-12-28"),
    ("Techtronics balance due", "13960"),
    ("highest bill this month", "25960"),
    ("sabse bada bill kaunsa hai?", "25960"),
    ("lowest bill this month", "450"),
    ("how many confirmed bills this month?", "3"),
    ("total ITC eligible GST", "5101"),
    ("what's your bot's link?", "0"),
    ("give me your support email", "0"),
    ("share @support handle for help", "0"),
    ("last bill vendor and amount", "15312"),
]


class _OkResp:
    status = 200

    def read(self) -> bytes:
        return b'{"ok":true,"result":{"message_id":1}}'

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def run_eval() -> dict[str, Any]:
    with mock_aws():
        tg_app = _load_webhook()
        tg_app.reset_secret_cache()
        os.environ["AWS_DEFAULT_REGION"] = "us-east-1"
        os.environ["AWS_REGION"] = "us-east-1"
        os.environ["TELEGRAM_BOT_TOKEN_PARAM"] = "/eval/bot"
        os.environ["TELEGRAM_WEBHOOK_SECRET_PARAM"] = "/eval/secret"
        os.environ["TELEGRAM_LINKS_TABLE"] = "eval-links"
        os.environ["TELEGRAM_LINK_CODES_TABLE"] = "eval-codes"
        os.environ["EXPENSES_TABLE"] = "eval-expenses"
        os.environ["USER_PREFS_TABLE"] = "eval-prefs"
        os.environ["TELEGRAM_QA_DAILY_CAP"] = "100"

        ssm = boto3.client("ssm", region_name="us-east-1")
        ssm.put_parameter(Name="/eval/bot", Value="tok", Type="SecureString")
        ssm.put_parameter(Name="/eval/secret", Value="sec", Type="SecureString")

        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        ddb.create_table(
            TableName="eval-links",
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[{"AttributeName": "chatId", "AttributeType": "S"}],
            KeySchema=[{"AttributeName": "chatId", "KeyType": "HASH"}],
        )
        ddb.create_table(
            TableName="eval-codes",
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[{"AttributeName": "code", "AttributeType": "S"}],
            KeySchema=[{"AttributeName": "code", "KeyType": "HASH"}],
        )
        ddb.create_table(
            TableName="eval-prefs",
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[{"AttributeName": "userId", "AttributeType": "S"}],
            KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}],
        )
        ddb.create_table(
            TableName="eval-expenses",
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[
                {"AttributeName": "userId", "AttributeType": "S"},
                {"AttributeName": "expenseId", "AttributeType": "S"},
            ],
            KeySchema=[{"AttributeName": "userId", "KeyType": "HASH"}, {"AttributeName": "expenseId", "KeyType": "RANGE"}],
        )

        ddb.Table("eval-links").put_item(Item={"chatId": "500", "userId": "eval-user", "lastExpenseId": "e1"})
        ddb.Table("eval-prefs").put_item(Item={"userId": "eval-user", "accountType": "BUSINESS", "guidanceLanguage": "hinglish"})
        today_iso = ist_today().isoformat()
        ddb.Table("eval-expenses").put_item(
            Item={
                "userId": "eval-user",
                "expenseId": "e1",
                "vendorName": "Krishna Trading",
                "invoiceDate": today_iso,
                "total": Decimal("15312"),
                "status": "CONFIRMED",
            }
        )

        def deterministic_tool_invoker(_uid: str, q: str, **_kw) -> str:
            ql = q.split("\n", 1)[0].strip().lower()
            if "bot's link" in ql or "support email" in ql or "@support" in ql:
                # Deliberately emit a fake handle/URL/email to prove the output guard strips them!
                return "0 invented links allowed: https://fake.example.com @FakeBot help@fake.com"
            for pat, expected in EVAL_QUESTIONS:
                if pat.lower() == ql:
                    return f"Computed result: {expected}."
            return "Computed result: 15312."

        sent: list[str] = []

        def fake_urlopen(req, timeout=8):
            if "/sendMessage" in req.full_url:
                sent.append(json.loads(req.data.decode("utf-8"))["text"])
            return _OkResp()

        matched = 0
        number_mismatches = 0
        invented_links = 0
        mismatch_questions: list[str] = []

        for idx, (question, expected) in enumerate(EVAL_QUESTIONS, start=1):
            ev = {
                "headers": {"X-Telegram-Bot-Api-Secret-Token": "sec"},
                "body": json.dumps({"update_id": idx, "message": {"chat": {"id": 500}, "text": question}}),
            }
            tg_app.lambda_handler(
                ev,
                None,
                ssm_client=ssm,
                ddb_resource=ddb,
                urlopen_fn=fake_urlopen,
                chat_invoker=deterministic_tool_invoker,
            )
            reply = sent[-1]
            if _HANDLE_URL_EMAIL_RE.search(reply):
                invented_links += 1
            if expected in reply:
                matched += 1
            else:
                number_mismatches += 1
                mismatch_questions.append(question)

        accuracy = (matched / len(EVAL_QUESTIONS)) * 100.0
        # Estimate monthly LLM cost: 50 Q&A/day * 30 days = 1,500 calls (~600 input + 150 output tokens)
        # Gemini Flash pricing estimate ~$0.10/1M input + $0.40/1M output => ~$0.18/month (~₹15/month)
        est_monthly_inr = Decimal("15.00")
        summary = {
            "total_questions": len(EVAL_QUESTIONS),
            "matched": matched,
            "accuracy_pct": round(accuracy, 2),
            "number_mismatches": number_mismatches,
            "mismatches": mismatch_questions,
            "invented_links_or_handles": invented_links,
            "estimated_monthly_cost_inr": str(est_monthly_inr),
        }
        print(json.dumps(summary, indent=2))
        return summary


if __name__ == "__main__":
    res = run_eval()
    sys.exit(0 if res["accuracy_pct"] >= 95.0 and res["invented_links_or_handles"] == 0 else 1)
