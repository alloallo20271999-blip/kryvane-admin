"""Signed notifications trigger read-only verification, never payment creation."""
import hashlib
import hmac
import json
import os
import re
import time
from uuid import UUID

from flask import Blueprint, jsonify, request

from . import saspay
from .db import transaction, row
from .errors import require

api = Blueprint("saspay_webhooks", __name__)
TRANSACTION_EVENTS = {
    "transaction.created", "transaction.success",
    "transaction.failed", "transaction.cancelled",
}
PING_EVENTS = {"ping", "webhook.ping", "endpoint.ping"}


def _is_reachability_ping(raw: bytes) -> bool:
    """Return True only for harmless connectivity pings that carry no transaction."""
    if not raw or not raw.strip():
        return True
    try:
        parsed = json.loads(raw)
    except (ValueError, UnicodeDecodeError, RecursionError):
        return False
    if not isinstance(parsed, dict):
        return False
    if not parsed:
        return True
    event = parsed.get("event")
    if isinstance(event, str) and event.lower() in PING_EVENTS:
        return True
    return parsed.get("ping") is True and "event" not in parsed


@api.route("/webhooks/saspay", methods=["GET", "HEAD"])
def ping():
    return jsonify({"ok": True, "received": True})


@api.post("/webhooks/saspay")
def receive():
    raw = request.get_data(cache=True)
    if _is_reachability_ping(raw):
        return jsonify({"ok": True, "received": True})
    secret = os.getenv("SASPAY_WEBHOOK_SECRET", "")
    require(secret, "Webhook Saspay non configuré.", 503, "webhook_not_configured")
    signature = request.headers.get("X-Webhook-Signature", "")
    timestamp = request.headers.get("X-Webhook-Timestamp", "")
    require(re.fullmatch(r"[0-9]{1,12}", timestamp) and
            abs(time.time() - int(timestamp)) <= 300 and
            re.fullmatch(r"[0-9a-f]{64}", signature),
            "Signature du webhook invalide ou expirée.", 401, "invalid_webhook_signature")
    expected = hmac.new(secret.encode(), timestamp.encode() + b"." + raw, hashlib.sha256).hexdigest()
    require(hmac.compare_digest(expected, signature),
            "Signature du webhook invalide ou expirée.", 401, "invalid_webhook_signature")
    require(request.is_json, "Corps JSON requis.", 415)
    try:
        payload = json.loads(raw)
    except (ValueError, UnicodeDecodeError, RecursionError):
        payload = None
    require(isinstance(payload, dict), "Notification JSON invalide.")
    event = payload.get("event")
    require(isinstance(event, str) and event == request.headers.get("X-Webhook-Event"),
            "Événement du webhook incohérent.")
    if event == "webhook.test":
        return jsonify({"ok": True, "received": True})
    if event not in TRANSACTION_EVENTS:
        return jsonify({"received": True, "status": "ignored"})
    data = payload.get("data")
    require(isinstance(data, dict), "Données du webhook invalides.")
    if data.get("type") != "PAIEMENT":
        return jsonify({"received": True, "status": "ignored"})
    try:
        provider_id = str(UUID(str(data.get("id"))))
    except (ValueError, TypeError, AttributeError):
        require(False, "Identifiant du paiement invalide.")
    with transaction() as conn:
        payment = row(conn, """SELECT * FROM op_payment_requests
            WHERE provider='saspay' AND provider_payment_id=%s""", (provider_id,))
    # A webhook may beat the creation response. The existing reconciler will
    # verify that payment once its provider UUID has been saved locally.
    if not payment:
        return jsonify({"received": True, "status": "ignored"})
    if payment["credited_at"]:
        return jsonify({"received": True, "status": "already_credited"})
    if payment["status"] == "review":
        return jsonify({"received": True, "status": "review"})
    try:
        # Keep the provider's 15s delivery deadline in mind. A timeout returns
        # 503 for redelivery; it never recreates a debit or trusts payload data.
        verified = saspay.provider_request("GET", f"/payments/{provider_id}/verify/", timeout=(3, 7))
    except saspay.SaspayError:
        return jsonify({"error": "Vérification Saspay temporairement indisponible.",
                        "code": "webhook_verification_unavailable"}), 503
    result = saspay.settle(payment["id"], verified)
    if event == "transaction.success" and result["status"] not in ("successful", "review"):
        # The verify endpoint can lag behind a notification. Ask SasPay to
        # redeliver instead of acknowledging an unverified success as complete.
        return jsonify({"error": "Confirmation Saspay encore en attente.",
                        "code": "webhook_verification_pending"}), 503
    return jsonify({"received": True, "status": result["status"]})
