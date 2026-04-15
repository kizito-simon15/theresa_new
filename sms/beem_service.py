from __future__ import annotations

import base64
import logging
from typing import Dict, List

import requests
from django.conf import settings

from .models import SentSMS

logger = logging.getLogger(__name__)

API_KEY = getattr(settings, "BEEM_API_KEY", "")
SECRET_KEY = getattr(settings, "BEEM_SECRET_KEY", "")
SOURCE_ADDR = getattr(settings, "BEEM_SOURCE_ADDR", "ST.TH-AVILA")

BASE_URL = "https://apisms.beem.africa"


def _auth_header() -> Dict[str, str]:
    token = f"{API_KEY}:{SECRET_KEY}"
    encoded = base64.b64encode(token.encode()).decode()
    return {"Authorization": f"Basic {encoded}"}


def _json_or_error(resp: requests.Response) -> Dict:
    try:
        return resp.json()
    except ValueError:
        txt = (resp.text or "")[:200]
        logger.error("Non-JSON response from Beem: %s", txt)
        return {"successful": False, "error": "Invalid response from Beem"}


def _is_success(payload: Dict) -> bool:
    value = payload.get("successful")
    return bool(value) and str(value).lower() not in {"0", "false", "none", ""}


def _segments_count(text: str) -> int:
    text = text or ""
    return ((len(text) - 1) // 160) + 1 if text else 0


def _archive_delivery_attempt(
    *,
    message: str,
    recipients: List[Dict],
    status: str,
    network: str = "",
    error_message: str = "",
) -> None:
    for recipient in {r["dest_addr"]: r for r in recipients if r.get("dest_addr")}.values():
        SentSMS.objects.create(
            dest_addr=recipient["dest_addr"],
            first_name=recipient.get("first_name", "") or "",
            last_name=recipient.get("last_name", "") or "",
            recipient_type=recipient.get("recipient_type", "other") or "other",
            message=message,
            status=status,
            network=network or "",
            source_addr=SOURCE_ADDR,
            length=len(message or ""),
            sms_count=_segments_count(message),
            error_message=error_message or "",
        )


def send_sms(message: str, recipients: List[Dict]) -> Dict:
    if not API_KEY or not SECRET_KEY:
        return {"successful": False, "error": "Missing BEEM API credentials"}

    message = (message or "").strip()
    if not message:
        return {"successful": False, "error": "Message body cannot be empty"}

    unique_recipients = {
        r["dest_addr"]: r
        for r in recipients
        if r.get("dest_addr")
    }
    recipients = list(unique_recipients.values())

    if not recipients:
        return {"successful": False, "error": "No valid recipients"}

    url = f"{BASE_URL}/v1/send"
    payload = {
        "source_addr": SOURCE_ADDR,
        "schedule_time": "",
        "encoding": 0,
        "message": message,
        "recipients": [
            {"recipient_id": index + 1, "dest_addr": recipient["dest_addr"]}
            for index, recipient in enumerate(recipients)
        ],
    }
    headers = {
        "Content-Type": "application/json",
        **_auth_header(),
    }

    try:
        resp = requests.post(url, headers=headers, json=payload, timeout=30)
    except requests.RequestException as exc:
        logger.exception("Beem send failed: %s", exc)
        error = f"Network error: {exc}"
        _archive_delivery_attempt(
            message=message,
            recipients=recipients,
            status="Failed",
            error_message=error,
        )
        return {"successful": False, "error": error}

    data = _json_or_error(resp)
    logger.debug("Beem send response: %s", data)

    if resp.status_code != 200:
        error = (
            data.get("message")
            or data.get("error")
            or f"{resp.status_code}: {(resp.text or '')[:200]}"
        )
        _archive_delivery_attempt(
            message=message,
            recipients=recipients,
            status="Failed",
            network=data.get("network", ""),
            error_message=error,
        )
        return {"successful": False, "error": error}

    success = _is_success(data)
    data["successful"] = success

    if success:
        _archive_delivery_attempt(
            message=message,
            recipients=recipients,
            status="Sent",
            network=data.get("network", ""),
        )
        return data

    error = data.get("message") or data.get("error") or "Beem rejected the message"
    _archive_delivery_attempt(
        message=message,
        recipients=recipients,
        status="Failed",
        network=data.get("network", ""),
        error_message=error,
    )
    data["error"] = error
    return data


def check_balance() -> Dict:
    if not API_KEY or not SECRET_KEY:
        return {"error": "Missing BEEM API credentials"}

    url = f"{BASE_URL}/public/v1/vendors/balance"
    try:
        resp = requests.get(url, headers=_auth_header(), timeout=15)
    except requests.RequestException as exc:
        logger.exception("Beem balance failed: %s", exc)
        return {"error": f"Network error: {exc}"}

    if not resp.ok:
        return {"error": f"{resp.status_code}: {(resp.text or '')[:200]}"}

    return _json_or_error(resp)