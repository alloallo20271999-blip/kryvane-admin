"""SasPay payin only. Credentials, customer aliases and transport stay server-side."""
import os
import re
import threading
import time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit
from uuid import UUID

import requests
from psycopg.types.json import Jsonb
from .config import MANUAL_DEPOSITS_ONLY, MIN_DEPOSIT
from .db import transaction, row, rows
from .errors import ApiError, require
from .security import digest
from .accounting import approve_deposit

COUNTRIES = {"+228": ("TG", "XOF"), "+225": ("CI", "XOF"), "+229": ("BJ", "XOF"),
             "+226": ("BF", "XOF"), "+227": ("NE", "XOF"), "+237": ("CM", "XAF"),
             "+221": ("SN", "XOF")}
AUTOMATIC_COUNTRIES = {"TG", "CI", "BJ", "BF", "CM", "SN"}
_cache = {}
_catalog_lock = threading.Lock()


class SaspayError(Exception):
    def __init__(self, code):
        self.code = code


def configured():
    return bool(os.getenv("SASPAY_API_KEY"))


def fingerprint():
    return digest(os.getenv("SASPAY_API_KEY", ""))


def provider_request(method, path, body=None, idempotency_key=None, *, timeout=(5, 20)):
    key = os.getenv("SASPAY_API_KEY", "")
    if not key:
        raise SaspayError("saspay_not_configured")
    # A test credential can never reach production (and vice versa).
    host = "sandbox-api.saspay.me" if key.startswith("sk_test_") else "api.saspay.me"
    headers = {"Authorization": f"Bearer {key}", "Accept": "application/json"}
    if idempotency_key:
        headers["Idempotency-Key"] = str(idempotency_key)
    try:
        response = requests.request(method, f"https://{host}/api/v1{path}",
                                    json=body, headers=headers, timeout=timeout, allow_redirects=False)
        payload = response.json()
    except requests.RequestException:
        raise SaspayError("network_uncertain") from None
    except ValueError:
        raise SaspayError("provider_schema") from None
    if not response.ok or isinstance(payload, dict) and payload.get("success") is False:
        code = {401: "provider_authentication", 403: "provider_authentication",
                409: "provider_conflict", 429: "provider_rate_limited"}.get(response.status_code)
        error = payload.get("error", payload) if isinstance(payload, dict) else {}
        business = error.get("code") if isinstance(error, dict) else None
        if business in ("prepayment_otp_missing", "otp_confirmation_failed", "otp_not_applicable",
                        "no_route_available", "invalid_customer", "invalid_method"):
            code = business
        raise SaspayError(code or ("provider_unavailable" if response.status_code >= 500 else "provider_validation"))
    if isinstance(payload, dict) and "success" in payload:
        if payload.get("success") is not True or "data" not in payload:
            raise SaspayError("provider_schema")
        return payload["data"]
    return payload


def catalog():
    """Use merchant payin availability, not the public country list alone."""
    if not configured() or MANUAL_DEPOSITS_ONLY:
        return []
    key = fingerprint()
    with _catalog_lock:
        if _cache.get("key") == key and _cache.get("until", 0) > time.monotonic():
            if _cache.get("error"):
                raise SaspayError(_cache["error"])
            return _cache["items"]
        try:
            countries = provider_request("GET", "/countries/")
            rates = provider_request("GET", "/pricing/my-rates/")
            if not isinstance(countries, list) or not isinstance(rates, list):
                raise SaspayError("provider_schema")
            networks = []
            for page in range(1, 21):
                batch = provider_request("GET", f"/networks/?page_size=100&page={page}")
                if not isinstance(batch, dict) or not isinstance(batch.get("results"), list):
                    raise SaspayError("provider_schema")
                networks.extend(batch["results"])
                if not batch.get("next"):
                    break
            else:
                raise SaspayError("provider_schema")
            country_map = {str(c["id"]): c for c in countries if isinstance(c, dict) and "id" in c}
            rate_map = {(r.get("country_code"), r.get("network_code")): r
                        for r in rates if isinstance(r, dict)}
            eligible = {iso: currency for iso, currency in COUNTRIES.values() if iso in AUTOMATIC_COUNTRIES}
            items = []
            for network in networks:
                country = country_map.get(str(network.get("country")), {})
                iso, code = country.get("iso_code"), network.get("code")
                rate = rate_map.get((iso, code), {})
                payin = rate.get("payin") or {}
                name = network.get("name", "")
                if (iso not in eligible or country.get("is_active") is False or
                    network.get("is_active") is not True or payin.get("available") is not True or
                    not isinstance(code, str) or not isinstance(name, str) or
                    iso == "TG" and ("mixx" in code.lower() or "mixx" in name.lower()) or
                    iso in ("CI", "SN") and ("wave" in code.lower() or "wave" in name.lower())):
                    continue
                if rate.get("currency") != eligible[iso]:
                    continue
                items.append({"id": code, "name": name, "country_code": iso, "currency": eligible[iso],
                              "otp_required": payin.get("otp_required") is True,
                              "otp_instructions": str(payin.get("otp_instructions") or "")[:2000],
                              "_country_id": str(network["country"]), "_network_id": str(network["id"]),
                              "_tiers": payin.get("tiers") or []})
            _cache.update(key=key, until=time.monotonic()+60, items=items, error=None)
            return items
        except SaspayError as error:
            # Brief negative caching prevents a merchant outage causing a request flood.
            _cache.update(key=key, until=time.monotonic()+15, error=error.code)
            raise


def safe_checkout_url(value):
    if not value:
        return None
    if not isinstance(value, str) or len(value) > 4000:
        raise SaspayError("provider_schema")
    try:
        parsed = urlsplit(value)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or
            parsed.port not in (None, 443) or parsed.hostname in ("localhost",) or
            not re.fullmatch(r"[A-Za-z0-9.-]+", parsed.hostname) or
            re.fullmatch(r"[0-9.]+", parsed.hostname) or
            parsed.hostname.endswith((".local", ".internal", ".invalid"))):
            raise ValueError
    except ValueError:
        raise SaspayError("provider_schema") from None
    return value


def snapshot(user, payment_id, phone, amount, operator):
    # Clearly technical aliases, not fabricated real identities. The reserved
    # domain cannot deliver receipts to an unrelated person's mailbox. A new
    # namespace avoids reusing provider customer records with former branded names.
    alias = str(user["id"]).replace("-", "")
    body = {"amount": f"{amount}.00", "currency": operator["currency"], "country": operator["country_code"],
            "network": operator["id"], "description": f"Dépôt:{payment_id}",
            "customer": {"first_name": "Client", "last_name": alias[:12],
                         "email": f"depot-{alias}@customer.invalid", "phone": phone},
            "metadata": {"payment_id": str(payment_id)}}
    return {"body": body, "country_id": operator["_country_id"], "network_id": operator["_network_id"],
            "prepayment_otp_required": operator["otp_required"],
            "otp_instructions": operator["otp_instructions"]}


def public_payment(p):
    from .sonarapay import public_payment as legacy_public
    return legacy_public(p)


def settle(payment_id, tx):
    """Only the authenticated verify endpoint may authorize one ledger credit."""
    require(isinstance(tx, dict), "Vérification Saspay non conforme.", 502, "provider_schema")
    with transaction() as conn:
        p = row(conn, "SELECT * FROM op_payment_requests WHERE id=%s FOR UPDATE", (payment_id,))
        if p["credited_at"] or p["status"] == "review":
            return public_payment(p)
        snap = p["request_snapshot"]
        expected = {"id": p["provider_payment_id"], "country": snap["country_id"],
                    "network": snap["network_id"], "currency": p["currency"],
                    "description": snap["body"]["description"],
                    "transaction_type": "PAIEMENT", "flow_direction": "INBOUND"}
        mismatch = any(str(tx.get(k, "")) != str(v) for k, v in expected.items())
        try:
            amount = Decimal(str(tx.get("requested_amount")))
            mismatch |= not amount.is_finite() or amount != p["amount"]
        except (InvalidOperation, ValueError):
            mismatch = True
        reference = tx.get("reference")
        mismatch |= not isinstance(reference, str) or not 1 <= len(reference) <= 150
        provider_status = tx.get("status")
        status = {"PENDING": "pending", "SUCCESS": "successful", "FAILED": "failed",
                  "CANCELLED": "failed"}.get(provider_status, "unknown")
        if mismatch:
            status = "review"
        # Keep the real reference once known; never credit a substituted reference.
        if reference and p["reference"] != p["provider_payment_id"] and p["reference"] != reference:
            status, mismatch = "review", True
        if not mismatch:
            conn.execute("UPDATE op_payment_requests SET reference=%s WHERE id=%s", (reference, payment_id))
            if status == "successful":
                approve_deposit(conn, p["user_id"], p["amount"], reference, "automatic", verified=True)
        updated = row(conn, """UPDATE op_payment_requests SET status=%s,error_code=%s,checked_at=now(),locked_until=NULL,
            credited_at=CASE WHEN %s='successful' THEN now() ELSE credited_at END
            WHERE id=%s RETURNING *""", (status, "verification_mismatch" if mismatch else None, status, payment_id))
        return public_payment(updated)


def process_payment(payment_id, retry=False, otp=None, confirm_key_rotation=False):
    with transaction() as conn:
        p = row(conn, "SELECT * FROM op_payment_requests WHERE id=%s FOR UPDATE", (payment_id,))
        require(p and p["provider"] == "saspay", "Demande introuvable.", 404)
        if p["credited_at"] or p["status"] in ("failed", "review"):
            return public_payment(p)
        now = datetime.now(timezone.utc)
        if p["locked_until"] and p["locked_until"] > now:
            return public_payment(p)
        if not otp and p["checked_at"] and (now-p["checked_at"]).total_seconds() < 5:
            return public_payment(p)
        if not configured():
            return public_payment(p)
        if p["key_fingerprint"] != fingerprint() and not p["provider_payment_id"]:
            # A different key may belong to another merchant: never re-create an
            # uncertain debit. A known UUID can still be safely verified by GET.
            p = row(conn, """UPDATE op_payment_requests SET status='unknown',error_code='saspay_key_changed'
                WHERE id=%s RETURNING *""", (payment_id,))
            return public_payment(p)
        snap = p["request_snapshot"]
        if p["provider_payment_id"] and snap.get("prepayment_otp_required"):
            # Replaying creation verifies the existing request, not another OTP.
            otp = None
        if not p["provider_payment_id"]:
            if (p["country_code"] not in AUTOMATIC_COUNTRIES or
                p["country_code"] in ("CI", "SN") and "wave" in p["operator"].lower()):
                p = row(conn, """UPDATE op_payment_requests SET status='review',error_code='manual_only',
                    locked_until=NULL WHERE id=%s RETURNING *""", (payment_id,))
                return public_payment(p)
            if not retry:
                return public_payment(p)
            if snap.get("prepayment_otp_required"):
                require(otp and re.fullmatch(r"[0-9A-Za-z-]{3,16}", otp),
                        "Le code de paiement à usage unique est requis.", 422, "prepayment_otp_missing")
                require(digest(otp) == snap.get("otp_digest"), "Réutilisez le code de cette même demande.", 409, "otp_changed")
        if otp and p["provider_payment_id"]:
            require(not snap.get("prepayment_otp_required") and p["status"] in ("pending", "unknown", "otp_required"),
                    "Aucun OTP après paiement n’est attendu.", 409)
            require(p["attempts"] < 10, "Trop de tentatives de confirmation.", 429)
        conn.execute("""UPDATE op_payment_requests SET locked_until=now()+interval '45 seconds',
            checked_at=now(),attempts=attempts+%s WHERE id=%s""",
            (1 if not p["provider_payment_id"] or otp else 0, payment_id))
    try:
        if not p["provider_payment_id"]:
            body = dict(snap["body"])
            if snap.get("prepayment_otp_required"):
                body["otp"] = otp
            created = provider_request("POST", "/payments/softpay/", body, str(p["id"]))
            if not isinstance(created, dict):
                raise SaspayError("provider_schema")
            try:
                provider_id = str(UUID(str(created.get("id"))))
            except (ValueError, TypeError):
                raise SaspayError("creation_reference_missing") from None
            checkout = safe_checkout_url(created.get("checkout_url"))
            instructions = created.get("instructions")
            instructions = instructions[:2000] if isinstance(instructions, str) else None
            with transaction() as conn:
                conn.execute("""UPDATE op_payment_requests SET provider_payment_id=%s,reference=%s,
                    checkout_url=%s,instructions=%s,status='pending',initiated_at=now()
                    WHERE id=%s AND provider_payment_id IS NULL""",
                    (provider_id, provider_id, checkout, instructions, payment_id))
            p["provider_payment_id"] = provider_id
        elif otp:
            # Never use /retry/ to obtain a second debit. OTP confirmation is a
            # separate documented operation and is always followed by verification.
            provider_request("POST", f"/payments/{p['provider_payment_id']}/confirm-otp/", {"otp": otp})
        verified = provider_request("GET", f"/payments/{p['provider_payment_id']}/verify/")
        return settle(payment_id, verified)
    except (SaspayError, ApiError) as error:
        with transaction() as conn:
            code = error.code
            updated = row(conn, """UPDATE op_payment_requests SET error_code=%s,
                status=CASE WHEN credited_at IS NOT NULL THEN status
                            WHEN %s='otp_confirmation_failed' THEN 'otp_required' ELSE 'unknown' END,
                locked_until=CASE WHEN %s='provider_rate_limited' THEN now()+interval '30 seconds' ELSE NULL END
                WHERE id=%s RETURNING *""", (code, code, code, payment_id))
            return public_payment(updated)
    finally:
        otp = None


def reconcile():
    while True:
        time.sleep(60)
        if not configured():
            continue
        try:
            with transaction() as conn:
                pending = rows(conn, """SELECT id FROM op_payment_requests WHERE provider='saspay'
                    AND provider_payment_id IS NOT NULL AND credited_at IS NULL
                    AND status NOT IN ('failed','review') ORDER BY checked_at NULLS FIRST LIMIT 30""")
            for p in pending:
                try:
                    process_payment(p["id"])
                except Exception:
                    # No payload, OTP, credential or customer information in logs.
                    import logging
                    logging.getLogger(__name__).warning("saspay_reconciliation_failed")
        except Exception:
            import logging
            logging.getLogger(__name__).warning("saspay_reconciliation_unavailable")


def start_reconciler():
    threading.Thread(target=reconcile, daemon=True, name="saspay-reconciler").start()
