"""Durable Paynora initiation and read-only reconciliation."""
import logging
import threading
import time
from datetime import datetime, timezone

from psycopg.types.json import Jsonb
from . import paynora
from .db import transaction, row, rows
from .errors import ApiError, require
from .saspay import safe_checkout_url, SaspayError


def process_payment(payment_id, retry=False, otp=None):
    require(otp is None, "Paynora ne prend pas en charge les parcours OTP.", 400, "otp_not_applicable")
    with transaction() as conn:
        p = row(conn, "SELECT * FROM op_payment_requests WHERE id=%s FOR UPDATE", (payment_id,))
        require(p and p["provider"] == "paynora", "Demande introuvable.", 404)
        if p["credited_at"] or p["status"] in ("failed", "review"):
            return paynora.public_payment(p)
        now = datetime.now(timezone.utc)
        if p["locked_until"] and p["locked_until"] > now:
            return paynora.public_payment(p)
        if p["checked_at"] and (now - p["checked_at"]).total_seconds() < 10:
            return paynora.public_payment(p)
        if not paynora.configured():
            return paynora.public_payment(p)
        if p["key_fingerprint"] != paynora.fingerprint() and not p["provider_payment_id"]:
            p = row(conn, """UPDATE op_payment_requests SET status='review',
                error_code='paynora_key_changed' WHERE id=%s RETURNING *""", (payment_id,))
            return paynora.public_payment(p)
        if not p["provider_payment_id"] and not retry:
            return paynora.public_payment(p)  # GET must never create a checkout.
        require(p["currency"] == paynora.CURRENCIES.get(p["country_code"]),
                "Pays ou devise Paynora non pris en charge.", 409)
        conn.execute("""UPDATE op_payment_requests SET locked_until=now()+interval '90 seconds',
            checked_at=now(),attempts=attempts+%s WHERE id=%s""",
            (0 if p["provider_payment_id"] else 1, payment_id))
    try:
        if not p["provider_payment_id"]:
            # Immutable body and key survive a lost creation response.
            created = paynora.provider_request("POST", "/payments/create",
                                              p["request_snapshot"]["create"], str(p["id"]))
            if created.get("mode") == "test" or created.get("status") == "validated" or paynora.test_mode():
                with transaction() as conn:
                    updated = row(conn, """UPDATE op_payment_requests SET status='failed',
                        error_code='paynora_test_mode',locked_until=NULL WHERE id=%s RETURNING *""", (payment_id,))
                return paynora.public_payment(updated)
            if created.get("mode") != "live":
                raise paynora.PaynoraError("provider_schema")
            provider_id = paynora.valid_id(created.get("id"))
            # Creation isn't payment. Do not navigate to its checkout_url when
            # the direct confirmation flow can keep the user on our site.
            with transaction() as conn:
                p = row(conn, """UPDATE op_payment_requests SET provider_payment_id=%s,reference=%s,
                    status='pending',initiated_at=now(),
                    request_snapshot=request_snapshot || '{"live":true}'::jsonb,
                    locked_until=now()+interval '90 seconds'
                    WHERE id=%s RETURNING *""", (provider_id, provider_id, payment_id))
        provider_id = paynora.valid_id(p["provider_payment_id"])
        # Set a durable "may have been sent" marker BEFORE the outgoing debit
        # confirmation. A timeout or worker crash can only cause future GETs,
        # never a second confirm call or a second debit.
        send = False
        if retry:
            with transaction() as conn:
                p = row(conn, "SELECT * FROM op_payment_requests WHERE id=%s FOR UPDATE", (payment_id,))
                snap = p["request_snapshot"]
                if (not snap.get("confirmation_attempted") and snap.get("live")
                        and p["key_fingerprint"] == paynora.fingerprint()):
                    snap = {**snap, "confirmation_attempted": True}
                    conn.execute("UPDATE op_payment_requests SET request_snapshot=%s WHERE id=%s",
                                 (Jsonb(snap), payment_id))
                    p["request_snapshot"] = snap
                    send = True
        if send:
            confirmed = paynora.provider_request("POST", f"/payments/confirm/{provider_id}",
                                                p["request_snapshot"]["payer"])
            if confirmed.get("id", provider_id) != provider_id:
                raise paynora.PaynoraError("provider_schema")
            action = confirmed.get("next_action")
            checkout = None
            if action == "redirect":
                checkout = safe_checkout_url(confirmed.get("redirect_url"))
                if not checkout:
                    raise paynora.PaynoraError("provider_schema")
            instruction = (
                "Validez la demande sur votre téléphone. Le paiement reste à vérifier."
                if action == "confirm_on_phone" else
                "Continuez sur la page sécurisée demandée par l’opérateur, puis revenez vérifier le paiement."
                if action == "redirect" else
                "La demande est en cours de vérification. Ne lancez pas un second paiement."
            )
            with transaction() as conn:
                conn.execute("""UPDATE op_payment_requests SET checkout_url=%s,instructions=%s
                    WHERE id=%s""", (checkout, instruction, payment_id))
        verified = paynora.provider_request("GET", f"/payments/verify/{provider_id}")
        return paynora.settle(payment_id, verified)
    except (paynora.PaynoraError, SaspayError, ApiError) as error:
        code = error.code
        with transaction() as conn:
            # Once confirmation may have reached the provider, even a 4xx
            # response doesn't authorize replaying the debit.
            updated = row(conn, """UPDATE op_payment_requests SET error_code=%s,
                status=CASE WHEN credited_at IS NOT NULL THEN status ELSE 'unknown' END,
                locked_until=CASE WHEN %s='provider_rate_limited'
                    THEN now()+interval '30 seconds' ELSE NULL END
                WHERE id=%s RETURNING *""", (code, code, payment_id))
        return paynora.public_payment(updated)


def reconcile_once():
    if not paynora.configured():
        return
    with transaction() as conn:
        pending = rows(conn, """SELECT id FROM op_payment_requests WHERE provider='paynora'
            AND provider_payment_id IS NOT NULL AND credited_at IS NULL
            AND status NOT IN ('failed','review')
            AND (checked_at IS NULL OR checked_at<now()-interval '10 seconds')
            ORDER BY checked_at NULLS FIRST LIMIT 20""")
    for payment in pending:
        try:
            process_payment(payment["id"])  # No POST, even after a lost confirm response.
        except Exception:
            logging.getLogger(__name__).warning("paynora_reconciliation_failed")


def reconcile():
    while True:
        time.sleep(10)
        try:
            reconcile_once()
        except Exception:
            logging.getLogger(__name__).warning("paynora_reconciliation_unavailable")


def start_reconciler():
    threading.Thread(target=reconcile, daemon=True, name="paynora-reconciler").start()
