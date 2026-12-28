"""Country-scoped checkout. Stored provider identity always survives a rollout."""
import re
from decimal import Decimal
from flask import Blueprint, jsonify, request
from psycopg.types.json import Jsonb
from . import saspay, sonarapay, paynora
from .config import MIN_DEPOSIT, MANUAL_DEPOSITS_ONLY
from .db import transaction, row, rows, lock, uid
from .errors import require, identifier, money
from .security import require_user, normalize, throttle, digest

api = Blueprint("automatic_payments", __name__)


def provider_for_country(country, conn=None):
    from .payment_routing import provider_for_country as selected
    return selected(country, conn)


def dispatch(p, retry=False, otp=None, confirm_key_rotation=False):
    if not retry and not p["reference"] and not p["attempts"]:
        return sonarapay.public_payment(p)  # A read can never initiate an unsent intent.
    handlers = {"saspay": saspay.process_payment, "sonarapay": sonarapay.process_payment,
                "paynora": paynora.process_payment}
    require(p["provider"] in handlers, "Prestataire de paiement inconnu.", 409)
    handler = handlers[p["provider"]]
    return handler(p["id"], retry=retry, otp=otp, confirm_key_rotation=confirm_key_rotation)


def otp_value(data):
    otp = data.get("otp")
    require(otp is None or isinstance(otp, str) and bool(re.fullmatch(r"[0-9A-Za-z-]{3,16}", otp)),
            "Code à usage unique invalide.")
    return otp


@api.get("/payments/operators")
def operators():
    user = require_user()
    iso = saspay.COUNTRIES[user["country"]][0]
    if iso not in saspay.AUTOMATIC_COUNTRIES:
        return jsonify([])
    try:
        choices = provider_for_country(user["country"]).catalog()
    except (saspay.SaspayError, paynora.PaynoraError):
        require(False, "Les moyens de paiement sont momentanément indisponibles.", 503, "payment_catalog_unavailable")
    return jsonify([{k: v for k, v in op.items() if not k.startswith("_")}
                    for op in choices if op["country_code"] == iso])


@api.get("/payments")
def list_payments():
    user = require_user()
    with transaction() as conn:
        return jsonify([sonarapay.public_payment(p) for p in rows(conn,
            "SELECT * FROM op_payment_requests WHERE user_id=%s ORDER BY created_at DESC LIMIT 100", (user["id"],))])


@api.post("/payments")
def create_payment():
    user, data = require_user(), request.get_json()
    amount, client_id = money(data.get("amount")), identifier(data.get("client_request_id"))
    operator, phone = data.get("operator"), normalize(user["country"], data.get("payer_phone"))
    require(user["country"] != "+229" or phone.startswith("+22901"), "Le numéro payeur doit commencer par +22901.")
    otp = otp_value(data)
    with transaction() as conn:
        existing = row(conn, "SELECT * FROM op_payment_requests WHERE user_id=%s AND client_request_id=%s",
                       (user["id"], client_id))
    if existing:
        require((existing["amount"], existing["operator"], existing["payer_phone"]) == (amount, operator, phone),
                "Identifiant de demande déjà utilisé avec d’autres données.", 409)
        return jsonify(dispatch(existing, retry=True, otp=otp)), 201
    require(saspay.COUNTRIES[user["country"]][0] in saspay.AUTOMATIC_COUNTRIES,
            "Les recharges au Niger sont uniquement manuelles.", 403, "manual_only")
    require(not MANUAL_DEPOSITS_ONLY, "Paiement automatique désactivé.", 403, "manual_only")
    provider = provider_for_country(user["country"])
    require(provider.configured(), "Paiement automatique indisponible.", 503,
            "paynora_not_configured" if provider is paynora else "saspay_not_configured")
    require(amount >= MIN_DEPOSIT, f"Le dépôt minimum est de {MIN_DEPOSIT} FCFA.")
    try:
        choices = provider.catalog()
    except (saspay.SaspayError, paynora.PaynoraError):
        require(False, "Les moyens de paiement sont momentanément indisponibles.", 503, "payment_catalog_unavailable")
    iso, currency = saspay.COUNTRIES[user["country"]]
    choice = next((op for op in choices if op["id"] == operator and op["country_code"] == iso), None)
    require(choice, "Ce réseau n’est pas disponible en paiement automatique pour votre pays.", 400, "invalid_operator")
    if choice["otp_required"]:
        require(otp, "Le code de paiement à usage unique est requis.", 422, "prepayment_otp_missing")
    else:
        require(otp is None, "Aucun code pré-paiement n’est demandé pour ce réseau.")
    tiers = choice.get("_tiers", [])
    if tiers:
        require(any(Decimal(str(tier.get("min_amount") or "0")) <= amount and
                    (tier.get("max_amount") is None or Decimal(str(tier["max_amount"])) >= amount)
                    for tier in tiers), "Ce montant est hors des limites de ce réseau.", 422, "provider_amount_limit")
    payment_id = uid()
    snap = provider.snapshot(user, payment_id, phone, amount, choice)
    if otp:
        snap["otp_digest"] = digest(otp)
    with transaction() as conn:
        lock(conn, "payment-routing")
        require(provider_for_country(user["country"], conn) is provider,
                "Le prestataire a changé. Rechargez les réseaux avant de continuer.",
                409, "payment_routing_changed")
        lock(conn, f"payment-user:{user['id']}")
        existing = row(conn, "SELECT * FROM op_payment_requests WHERE user_id=%s AND client_request_id=%s",
                       (user["id"], client_id))
        if existing:
            require((existing["amount"], existing["operator"], existing["payer_phone"]) == (amount, operator, phone),
                    "Identifiant de demande déjà utilisé avec d’autres données.", 409)
            p = existing
        else:
            n = row(conn, "SELECT count(*) AS n FROM op_payment_requests WHERE user_id=%s AND created_at>now()-interval '1 hour'",
                    (user["id"],))["n"]
            require(n < 10, "Maximum dix nouvelles demandes par heure.", 429)
            p = row(conn, """INSERT INTO op_payment_requests(id,user_id,client_request_id,amount,operator,
                payer_phone,key_fingerprint,country_code,currency,provider,request_snapshot,instructions)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
                (payment_id, user["id"], client_id, amount, operator, phone, provider.fingerprint(), iso, currency,
                 "paynora" if provider is paynora else "saspay", Jsonb(snap), choice["otp_instructions"] or None))
    return jsonify(dispatch(p, retry=True, otp=otp)), 201


@api.route("/payments/<payment_id>", methods=["GET"])
@api.route("/payments/<payment_id>/retry", methods=["POST"])
def payment_detail(payment_id):
    user, payment_id = require_user(), identifier(payment_id)
    with transaction() as conn:
        p = row(conn, "SELECT * FROM op_payment_requests WHERE id=%s AND user_id=%s", (payment_id, user["id"]))
    require(p, "Demande introuvable.", 404)
    data = request.get_json() if request.method == "POST" else {}
    otp = otp_value(data)
    confirm = data.get("confirm_key_rotation", False)
    require(isinstance(confirm, bool), "Confirmation invalide.")
    if otp:
        throttle("payment-otp-user", digest(str(user["id"])), 5)
        throttle("payment-otp-phone", digest(p["payer_phone"]), 5)
    return jsonify(dispatch(p, retry=request.method == "POST", otp=otp, confirm_key_rotation=confirm))
