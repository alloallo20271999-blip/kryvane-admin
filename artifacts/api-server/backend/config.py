import os

COUNTRIES = [
    {"code": "+228", "name": "Togo", "length": 8},
    {"code": "+225", "name": "Côte d’Ivoire", "length": 10},
    {"code": "+229", "name": "Bénin", "length": 10},
    {"code": "+226", "name": "Burkina Faso", "length": 8},
    {"code": "+227", "name": "Niger", "length": 8},
    {"code": "+237", "name": "Cameroun", "length": 9},
    {"code": "+221", "name": "Sénégal", "length": 9},
]
AUTH_DISABLED_COUNTRIES = frozenset({"+229", "+227"})
AUTH_COUNTRIES = [c for c in COUNTRIES if c["code"] not in AUTH_DISABLED_COUNTRIES]
RATES = [36, 3, 1]
BONUS = 1500
ATTENDANCE_BONUS = 200
MIN_DEPOSIT = 3000
MAX_DEPOSIT = 500_000_000
SITE_CONTACTS = {
    "telegram_group_url": "https://t.me/+r9TCBZVCunkyNzNk",
    "support_url": "https://t.me/Kryvanser",
}
HONOR_SITE_CONTACTS = {
    "telegram_group_url": "https://t.me/+FsYsdq-82CQ0ZWE0",
    "telegram_channel_url": "https://t.me/honoroffice",
    "support_url": "https://t.me/honorservi",
}
LEGACY_SITE_CONTACTS = {
    "telegram_group_url": "https://t.me/+XOacpQ_6H0c1OGQ0",
    "support_url": "https://t.me/Oepniworld",
}
PREVIOUS_SITE_CONTACTS = {
    "telegram_group_url": "https://t.me/+7UaoPOhEzNRhYTVk",
    "support_url": "https://t.me/Atlhonworld",
}
OPERATORS = ["mtn_bj", "moov_bj", "celtiis_bj"]
SONARAPAY_ENABLED = True  # Owner selected SDK Payin; a server-side key is still required.
MANUAL_DEPOSITS_ONLY = False  # Use automatic collection wherever the provider supports it.
DISABLED = [
    "blog", "support_requests", "individual_notifications", "password_recovery",
]


def admin_path():
    value = os.getenv("admin", os.getenv("ADMIN_PATH", "/console")).strip()
    if value and not value.startswith("/"):
        value = "/" + value
    # A configurable UI address, never an authentication factor.
    import re
    return value if re.fullmatch(r"/[a-zA-Z0-9_-]{3,80}", value) and value not in ("/login", "/register", "/home", "/api") else "/console"


def admin_secret():
    value = os.getenv("ADMIN_ACCESS_PASSWORD", "")
    return value if 16 <= len(value) <= 256 else None
