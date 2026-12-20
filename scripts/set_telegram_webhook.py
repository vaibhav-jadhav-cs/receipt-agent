#!/usr/bin/env python3
"""Register the deployed Receipt Agent Telegram webhook with Telegram Bot API."""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request

import boto3


def get_stack_api_url(cfn_client, stack_name: str) -> str:
    resp = cfn_client.describe_stacks(StackName=stack_name)
    stacks = resp.get("Stacks") or []
    if not stacks:
        raise RuntimeError(f"Stack not found: {stack_name}")
    for out in stacks[0].get("Outputs") or []:
        if out.get("OutputKey") == "ApiUrl":
            return str(out.get("OutputValue") or "").strip().rstrip("/")
    raise RuntimeError(f"ApiUrl output not found in stack: {stack_name}")


def get_ssm_secret(ssm_client, param_name: str) -> str:
    resp = ssm_client.get_parameter(Name=param_name, WithDecryption=True)
    value = str((resp.get("Parameter") or {}).get("Value") or "").strip()
    if not value:
        raise RuntimeError(f"SSM parameter is empty: {param_name}")
    return value


TELEGRAM_BOT_COMMANDS: list[dict[str, str]] = [
    {"command": "start", "description": "Link account & quick tour"},
    {"command": "menu", "description": "Show quick action menu"},
    {"command": "help", "description": "List available commands"},
    {"command": "summary", "description": "This month spend summary"},
    {"command": "gst", "description": "This month GST breakup"},
    {"command": "recent", "description": "Last 5 bills with actions"},
    {"command": "due", "description": "Due & overdue supplier bills"},
    {"command": "warranty", "description": "Active & expiring warranties"},
    {"command": "budget", "description": "Category budget status"},
    {"command": "insight", "description": "Weekly spending guidance"},
    {"command": "subscriptions", "description": "Active subscriptions"},
    {"command": "pack", "description": "CA GST pack for this month"},
    {"command": "batch", "description": "Start a multi-bill batch"},
    {"command": "done", "description": "Finish current batch"},
    {"command": "undo", "description": "Undo last Autopilot action"},
    {"command": "settings", "description": "View My Setup summary"},
    {"command": "unlink", "description": "Unlink this Telegram chat"},
]


def register_commands(*, bot_token: str) -> dict:
    payload = {"commands": TELEGRAM_BOT_COMMANDS}
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{bot_token}/setMyCommands",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Telegram setMyCommands HTTP {exc.code}: {body}") from exc


def register_webhook(
    *,
    api_url: str,
    bot_token: str,
    webhook_secret: str,
    drop_pending_updates: bool = False,
) -> dict:
    webhook_url = f"{api_url.rstrip('/')}/telegram/webhook"
    payload = {
        "url": webhook_url,
        "secret_token": webhook_secret,
        "allowed_updates": ["message", "callback_query"],
        "drop_pending_updates": bool(drop_pending_updates),
    }
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{bot_token}/setWebhook",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Telegram setWebhook HTTP {exc.code}: {body}") from exc


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Register Receipt Agent Telegram webhook using AWS stack outputs and SSM secrets."
    )
    parser.add_argument("--stack-name", default="receipt-agent-dev", help="CloudFormation stack name")
    parser.add_argument("--region", default="us-east-1", help="AWS region")
    parser.add_argument("--profile", default="receipt-dev", help="AWS CLI profile name")
    parser.add_argument(
        "--bot-token-param",
        default="/receipt-agent/dev/telegram-bot-token",
        help="SSM parameter name for the Telegram bot token",
    )
    parser.add_argument(
        "--webhook-secret-param",
        default="/receipt-agent/dev/telegram-webhook-secret",
        help="SSM parameter name for the Telegram webhook secret",
    )
    parser.add_argument(
        "--drop-pending-updates",
        action="store_true",
        help="Flush pending Telegram updates when registering the webhook",
    )
    args = parser.parse_args()

    session = boto3.Session(profile_name=args.profile, region_name=args.region)
    cfn = session.client("cloudformation")
    ssm = session.client("ssm")

    api_url = get_stack_api_url(cfn, args.stack_name)
    bot_token = get_ssm_secret(ssm, args.bot_token_param)
    webhook_secret = get_ssm_secret(ssm, args.webhook_secret_param)

    result = register_webhook(
        api_url=api_url,
        bot_token=bot_token,
        webhook_secret=webhook_secret,
        drop_pending_updates=args.drop_pending_updates,
    )
    cmd_result = register_commands(bot_token=bot_token)
    print(f"Webhook target: {api_url}/telegram/webhook")
    print(
        f"Telegram response: ok={result.get('ok')} commandsOk={cmd_result.get('ok')} "
        f"description={result.get('description')}"
    )
    return 0 if (result.get("ok") and cmd_result.get("ok")) else 1


if __name__ == "__main__":
    sys.exit(main())
