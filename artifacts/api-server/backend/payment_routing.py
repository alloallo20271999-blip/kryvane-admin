"""Administrator-controlled routing for NEW requests, never payment failover."""
from . import paynora, saspay
from .accounting import audit
from .db import transaction, row, lock
from .errors import require
from psycopg.types.json import Jsonb

COUNTRY_NAMES = {"+229": "Bénin", "+228": "Togo", "+226": "Burkina Faso",
                 "+237": "Cameroun", "+225": "Côte d’Ivoire", "+221": "Sénégal"}


def state(conn):
    return row(conn, "SELECT provider,revision,country_overrides FROM op_payment_provider_config WHERE id=1") or {
        "provider": "default", "revision": 0, "country_overrides": {}}


def selected(country, setting):
    override = setting.get("country_overrides", {}).get(country)
    if override:
        return override
    if setting["provider"] != "default":
        return setting["provider"]
    return "saspay" if country in ("+225", "+221") else "paynora"


def provider_for_country(country, conn=None):
    if conn is None:
        with transaction() as connection:
            return provider_for_country(country, connection)
    require(country in COUNTRY_NAMES, "Ce pays est réservé au paiement manuel.", 403, "manual_only")
    return {"paynora": paynora, "saspay": saspay}[selected(country, state(conn))]


def public_state(conn):
    current = state(conn)
    return {"provider": current["provider"], "revision": current["revision"],
            "paynoraConfigured": paynora.configured(), "saspayConfigured": saspay.configured(),
            "countries": [{"country": country, "name": name,
                           "provider": selected(country, current), "currency": saspay.COUNTRIES[country][1]}
                          for country, name in COUNTRY_NAMES.items()]}


def update(conn, actor, data):
    provider, revision = data.get("provider"), data.get("revision")
    country = data.get("country")
    require("country" not in data or isinstance(country, str) and country in COUNTRY_NAMES,
            "Pays non éligible au paiement automatique.")
    require(provider in ("default", "paynora", "saspay"), "Prestataire invalide.")
    require(type(revision) is int and revision >= 0, "Version du réglage invalide.")
    lock(conn, "payment-routing")
    current = state(conn)
    require(revision == current["revision"], "Ce réglage a changé. Rechargez avant de réessayer.",
            409, "routing_revision_conflict")
    if provider != "default":
        module = {"paynora": paynora, "saspay": saspay}[provider]
        require(module.configured(), "La clé du prestataire choisi n’est pas configurée sur le serveur.",
                503, "provider_not_configured")
    overrides = dict(current["country_overrides"])
    baseline = current["provider"]
    previous = selected(country, current) if country else current["provider"]
    if country:
        if provider == "default":
            overrides.pop(country, None)
        else:
            overrides[country] = provider
    else:
        # Backward compatibility for older administration clients.
        baseline, overrides = provider, {}
    if baseline != current["provider"] or overrides != current["country_overrides"]:
        conn.execute("""INSERT INTO op_payment_provider_config(id,provider,revision,country_overrides)
            VALUES(1,%s,%s,%s) ON CONFLICT(id) DO UPDATE SET provider=excluded.provider,
            revision=excluded.revision,country_overrides=excluded.country_overrides,updated_at=now()""",
            (baseline, current["revision"] + 1, Jsonb(overrides)))
        audit(conn, actor, "payment_provider_change", country or "automatic_deposits",
              {"from": previous, "to": provider, "country": country})
    return public_state(conn)
