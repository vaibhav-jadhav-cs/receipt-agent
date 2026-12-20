"""JWT-authenticated API for linking and unlinking a user's Telegram chat."""

from __future__ import annotations

import os
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

import boto3
from boto3.dynamodb.conditions import Key

from utils import (
    error_response,
    extract_request_id,
    extract_user_id,
    get_logger,
    json_response,
    safe_log,
    utc_now_iso,
)

logger = get_logger(__name__)

_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_CODE_LENGTH = 8
_CODE_TTL_SECONDS = 600


def _bot_username() -> str:
    return os.environ.get("TELEGRAM_BOT_USERNAME", "ReceiptAgentBot").strip().lstrip("@") or "ReceiptAgentBot"


def _query_user_links(
    links_table_name: str,
    user_id: str,
    *,
    ddb_resource: Any | None = None,
) -> list[dict[str, Any]]:
    ddb = ddb_resource or boto3.resource("dynamodb")
    resp = ddb.Table(links_table_name).query(
        IndexName="ByUserId",
        KeyConditionExpression=Key("userId").eq(user_id),
    )
    return list(resp.get("Items") or [])


def lambda_handler(
    event: dict[str, Any],
    context: Any,
    *,
    ddb_resource: Any | None = None,
) -> dict[str, Any]:
    """Handle GET /me/telegram, POST /me/telegram/link-code, DELETE /me/telegram."""
    del context

    user_id = extract_user_id(event)
    if not user_id:
        return error_response(401, "UNAUTHORIZED", "Missing authenticated user.")

    http_method = str(
        (event.get("requestContext") or {}).get("http", {}).get("method")
        or event.get("httpMethod")
        or "GET"
    ).upper()
    path = str(event.get("rawPath") or event.get("path") or "")
    request_id = extract_request_id(event)
    bot_username = _bot_username()

    links_table = os.environ.get("TELEGRAM_LINKS_TABLE", "").strip()
    codes_table = os.environ.get("TELEGRAM_LINK_CODES_TABLE", "").strip()
    if not links_table or not codes_table:
        return error_response(500, "CONFIG_ERROR", "Telegram linking tables are not configured.")

    ddb = ddb_resource or boto3.resource("dynamodb")

    if http_method == "GET" and path.endswith("/me/telegram"):
        items = _query_user_links(links_table, user_id, ddb_resource=ddb)
        if not items:
            return json_response(200, {"connected": False, "botUsername": bot_username})
        first = items[0]
        payload: dict[str, Any] = {
            "connected": True,
            "botUsername": bot_username,
        }
        if first.get("linkedAt"):
            payload["linkedAt"] = str(first["linkedAt"])
        return json_response(200, payload)

    if http_method == "POST" and path.endswith("/me/telegram/link-code"):
        code = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(_CODE_LENGTH))
        now = datetime.now(timezone.utc)
        expires = now + timedelta(seconds=_CODE_TTL_SECONDS)
        expires_iso = expires.isoformat().replace("+00:00", "Z")
        ttl_epoch = int(expires.timestamp())

        ddb.Table(codes_table).put_item(
            Item={
                "code": code,
                "userId": user_id,
                "used": False,
                "createdAt": utc_now_iso(),
                "expiresAt": expires_iso,
                "ttl": ttl_epoch,
            }
        )
        safe_log(logger, "INFO", "telegram_link_code_created", extra={"requestId": request_id, "userId": user_id})
        return json_response(
            200,
            {
                "code": code,
                "botUsername": bot_username,
                "deepLink": f"https://t.me/{bot_username}?start={code}",
                "expiresAt": expires_iso,
            },
        )

    if http_method == "DELETE" and path.endswith("/me/telegram"):
        items = _query_user_links(links_table, user_id, ddb_resource=ddb)
        table = ddb.Table(links_table)
        for item in items:
            chat_id = item.get("chatId")
            if chat_id:
                table.delete_item(Key={"chatId": str(chat_id)})
        safe_log(
            logger,
            "INFO",
            "telegram_unlinked",
            extra={"requestId": request_id, "userId": user_id, "removedCount": len(items)},
        )
        return json_response(200, {"connected": False, "botUsername": bot_username})

    return error_response(405, "METHOD_NOT_ALLOWED", "Unsupported route or HTTP method.")
