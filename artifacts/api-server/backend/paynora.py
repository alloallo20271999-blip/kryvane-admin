"""Paynora REST equivalent of its server SDK. Never called from a browser."""
import os
import re
from decimal import Decimal, InvalidOperation

import requests

from .accounting import approve_deposit
from .config import MANUAL_DEPOSITS_ONLY
from .db import transaction, row, lock
from .errors import require
from .security import digest

API_BASE = "https://paynora.online/api/public/v1"
PROVIDER_ID = re.compile(r"api-[a-f0-9]{40}")
MAX_AMOUNT = 10_000_000
# Paynora's published country/network identifiers. Merchant KYC, negotiated
# tariffs and actual network availability are still enforced by Paynora.
NETWORKS = {"mtn_momo": "MTN Mobile Money", "moov_money": "Moov Money",
            "celtiis_cash": "Celtiis Cash", "orange_money": "Orange Money",
            "togocel": "Togocel Money"}
COUNTRIES = {
    "+229": ("BJ", "XOF", ("mtn_momo", "moov_money", "celtiis_cash")),
    "+228": ("TG", "XOF", ("moov_money", "togocel")),
    "+226": ("BF", "XOF", ("moov_money", "orange_money")),
    "+237": ("CM", "XAF", ("mtn_momo", "orange_money")),
    # Available only when the administrator explicitly selects Paynora.
    # Wave Côte d'Ivoire and Wave Sénégal remain manual, regardless of the chosen aggregator.
    "+225": ("CI", "XOF", ("mtn_momo", "moov_money", "orange_money")),
    "+221": ("SN", "XOF", ("orange_money",)),
}
CURRENCIES = {iso: currency for iso, currency, _ in COUNTRIES.values()}


class PaynoraError(Exception):
    def __init__(self, code):
        self.code = code


def configured():
    return bool(os.getenv("PAYNORA_SECRET_KEY"))


def fingerprint():
    return digest(os.getenv("PAYNORA_SECRET_KEY", ""))


def test_mode():
    return os.getenv("PAYNORA_SECRET_KEY", "").startswith("sk_test_")


def provider_request(method, path, body=None, idempotency_key=None):
    key = os.getenv("PAYNORA_SECRET_KEY", "")
    if not key:
        raise PaynoraError("paynora_not_configured")
    headers = {"Authorization": f"Bearer {key}", "Accept": "application/json"}
    if idempotency_key:
        headers["Idempotency-Key"] = str(idempotency_key)
    try:
        response = requests.request(method, API_BASE + path, json=body,
                                    headers=headers, timeout=(5, 20), allow_redirects=False)
        payload = response.json()
    except requests.RequestException:
        raise PaynoraError("network_uncertain") from None
    except ValueError:
        raise PaynoraError("provider_schema") from None
    if not response.ok:
        code = {400: "provider_validation", 401: "provider_authentication",
                403: "paynora_merchant_not_ready", 404: "paynora_payment_not_found",
                409: "paynora_order_or_tariff_conflict", 429: "provider_rate_limited"}.get(
                    response.status_code, "provider_unavailable")
        # Provider messages may contain customer information: never return or log them.
        raise PaynoraError(code)
    if not isinstance(payload, dict):
        raise PaynoraError("provider_schema")
    return payload


def catalog():
    if not configured() or MANUAL_DEPOSITS_ONLY:
        return []
    return [{"id": code, "name": NETWORKS[code], "country_code": iso, "currency": currency,
             "otp_required": False, "otp_instructions": ""}
            for iso, currency, networks in COUNTRIES.values() for code in networks]


def snapshot(user, payment_id, phone, amount, operator):
    country = COUNTRIES.get(user["country"])
    require(country and operator["id"] in country[2]
            and operator["country_code"] == country[0] and operator["currency"] == country[1],
            "Ce réseau Paynora n’est pas disponible pour votre pays.", 400, "invalid_operator")
    iso, currency, _ = country
    require(amount <= MAX_AMOUNT, "Paynora accepte au maximum 10 000 000 FCFA par paiement.",
            422, "provider_amount_limit")
    alias = str(user["id"]).replace("-", "")
    # Explicit technical aliases; do not reuse former branded customer profiles.
    return {
        "create": {"title": "Dépôt", "amount": amount, "currency": currency,
                   "eligible_countries": [iso], "customer_pays_fees": False},
        "payer": {"country": iso, "operator": operator["id"], "phone": phone.removeprefix(user["country"]),
                  "name": f"Client {alias[:12]}", "email": f"depot-{alias}@customer.invalid"},
        "confirmation_attempted": False, "prepayment_otp_required": False,
    }


def valid_id(value):
    if not isinstance(value, str) or not PROVIDER_ID.fullmatch(value):
        raise PaynoraError("creation_reference_missing")
    return value


def settle(payment_id, verified):
    """Credit one verified transaction, never a checkout redirect or POST response."""
    if not isinstance(verified, dict) or not isinstance(verified.get("payments"), list):
        raise PaynoraError("provider_schema")
    with transaction() as conn:
        p = row(conn, "SELECT * FROM op_payment_requests WHERE id=%s FOR UPDATE", (payment_id,))
        require(p and p["provider"] == "paynora", "Demande introuvable.", 404)
        if p["credited_at"] or p["status"] in ("failed", "review"):
            return public_payment(p)
        payments = verified["payments"]
        if any(not isinstance(item, dict) for item in payments):
            raise PaynoraError("provider_schema")
        successes = [item for item in payments if item.get("status") == "success"]
        mismatch = (
            p["currency"] != CURRENCIES.get(p["country_code"])
            or not p["request_snapshot"].get("live")
            or verified.get("mode", "live") != "live"
            or verified.get("id", p["provider_payment_id"]) != p["provider_payment_id"]
        )
        status, error, reference = "pending", p["error_code"], None
        if successes:
            # A reusable checkout with multiple successes requires manual review.
            mismatch |= len(successes) != 1
            paid = successes[0]
            try:
                amount = Decimal(str(paid.get("amount")))
                mismatch |= not amount.is_finite() or amount != p["amount"]
            except (InvalidOperation, ValueError):
                mismatch = True
            reference = paid.get("reference")
            mismatch |= (paid.get("currency") != p["currency"]
                         or not isinstance(reference, str) or not 1 <= len(reference.strip()) <= 200)
            if isinstance(reference, str) and reference != reference.strip():
                mismatch = True
            if not mismatch:
                # Match the shared ledger lock before checking collisions.
                lock(conn, f"deposit:{reference.casefold()}")
                collision = row(conn, """SELECT id FROM op_payment_requests
                    WHERE reference=%s AND id<>%s""", (reference, payment_id))
                deposited = row(conn, """SELECT id FROM op_deposits
                    WHERE reference=%s OR (mode='manual' AND lower(reference)=lower(%s))""",
                    (reference, reference))
                mismatch = bool(collision or deposited)
            if not mismatch:
                approve_deposit(conn, p["user_id"], p["amount"], reference, "automatic", verified=True)
                status, error = "successful", None
        else:
            summary = verified.get("status")
            if summary in ("failed", "cancelled"):
                status = "failed"
            elif summary not in ("not_started", "pending"):
                # Even a top-level success without a verified transaction is insufficient.
                status, error = "unknown", "paynora_verification_incomplete"
        if mismatch:
            status, error = "review", "verification_mismatch"
        updated = row(conn, """UPDATE op_payment_requests SET status=%s,error_code=%s,
            reference=CASE WHEN %s='successful' THEN %s ELSE reference END,
            credited_at=CASE WHEN %s='successful' THEN now() ELSE credited_at END,
            checked_at=now(),locked_until=NULL WHERE id=%s RETURNING *""",
            (status, error, status, reference, status, payment_id))
        return public_payment(updated)


def public_payment(payment):
    from .sonarapay import public_payment as serialize
    return serialize(payment)


def process_payment(payment_id, retry=False, otp=None, confirm_key_rotation=False):
    from .paynora_processing import process_payment as process
    return process(payment_id, retry=retry, otp=otp)


def start_reconciler():
    from .paynora_processing import start_reconciler as start
    start()
