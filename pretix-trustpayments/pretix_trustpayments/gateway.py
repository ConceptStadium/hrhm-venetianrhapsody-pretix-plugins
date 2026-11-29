"""Trust Payments wire format: Payment Pages request, hashes and notifications.

No Django or pretix imports here, so this module is tested on its own.

PROVISIONAL. Written first from what Trust Payments' own WooCommerce plugin does
(trust-payments-hosted-payment-pages-integration 3.2.0, read on 27 November
2026), then corrected against the help centre where a comment says so. Check
each point still marked UNVERIFIED before taking a real payment.
"""
from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass, field
from decimal import Decimal
from urllib.parse import urlencode

# UNVERIFIED: host and path, from the WooCommerce plugin. "choice" shows the
# payment method choice page; "details" goes straight to the card form.
DEFAULT_ENDPOINT = "https://payments.securetrading.net/process/payments/choice"

# The default fields of the request hash, in Trust Payments' documented order
# ("Generating site security hash", help centre, read 28 November 2026). The
# password follows the last value. Blank or absent fields are left out. Support
# can change the list per site reference, so it is also a setting.
# A repeated field (ruleidentifier, stextraurlnotifyfields) contributes each of
# its values in the order submitted: accepted by the test site on 29 November 2026.
DEFAULT_REQUEST_HASH_FIELDS = (
    "currencyiso3a",
    "mainamount",
    "sitereference",
    "settlestatus",
    "settleduedate",
    "authmethod",
    "paypaladdressoverride",
    "strequiredfields",
    "version",
    "stprofile",
    "ruleidentifier",
    "stdefaultprofile",
    "successfulurlredirect",
    "declinedurlredirect",
    "successfulurlnotification",
    "declinedurlnotification",
    "merchantemail",
    "allurlnotification",
    "stextraurlnotifyfields",
    "stextraurlredirectfields",
    "credentialsonfile",
    "requesttypedescriptions",
    "sitesecuritytimestamp",
)

# UNVERIFIED: rule identifiers, from the WooCommerce plugin.
RULE_SUCCESS_REDIRECT = "STR-6"
RULE_DECLINED_REDIRECT = "STR-7"
RULE_SUCCESS_NOTIFICATION = "STR-8"
RULE_DECLINED_NOTIFICATION = "STR-9"

# Fields we ask Trust Payments to send back in the notification.
NOTIFY_FIELDS = (
    "orderreference",
    "sitereference",
    "transactionreference",
    "requesttypedescription",
    "paymenttypedescription",
    "errorcode",
    "settlestatus",
    "baseamount",
    "mainamount",
    "currencyiso3a",
)

# Never part of the notification hash (WooCommerce plugin).
NOTIFICATION_HASH_IGNORED = ("notificationreference", "responsesitesecurity")

# settlestatus values (WooCommerce plugin constants).
SETTLE_PENDING = "0"
SETTLE_MANUAL = "1"
SETTLE_SUSPENDED = "2"
SETTLE_CANCELLED = "3"
SETTLE_SETTLING = "10"
SETTLE_SETTLED = "100"

# Webservices API. The request bodies for REFUND and TRANSACTIONUPDATE follow the
# help centre ("REFUND with Webservices API", "TRANSACTIONUPDATE", read 29
# November 2026). UNVERIFIED against the real service: the address and the
# envelope (alias, version, request), from the WooCommerce plugin and the vendor
# Python library (securetrading 1.0.26).
WEBSERVICES_ENDPOINT = "https://webservices.securetrading.net/json/"

PAID = "paid"
PENDING = "pending"
FAILED = "failed"
IGNORED = "ignored"


def format_amount(amount: Decimal) -> str:
    """275 -> "275.00". Main units with a dot, as `mainamount` expects."""
    return f"{Decimal(amount):.2f}"


def request_hash(fields, password: str, hash_fields=DEFAULT_REQUEST_HASH_FIELDS) -> str:
    """The `sitesecurity` value: "h" + sha256(values of hash_fields + password).

    `fields` is a dict or a list of (name, value) pairs. Fields that are
    missing or blank are left out; a repeated field gives all its values in
    the order submitted.
    """
    pairs = list(fields.items()) if isinstance(fields, dict) else list(fields)
    plain = "".join(
        str(value)
        for wanted in hash_fields
        for name, value in pairs
        if name == wanted and value not in (None, "")
    )
    return "h" + hashlib.sha256((plain + password).encode("utf-8")).hexdigest()


def build_request(
    *,
    sitereference: str,
    amount: Decimal,
    currency: str,
    orderreference: str,
    timestamp: str,
    return_url: str,
    notify_url: str,
    password: str,
    email: str = "",
    locale: str = "en_GB",
    profile: str = "default",
    hash_fields=DEFAULT_REQUEST_HASH_FIELDS,
) -> list[tuple[str, str]]:
    """The query parameters for the Payment Pages URL, as ordered pairs.

    `timestamp` is UTC, "YYYY-MM-DD HH:MM:SS". Pairs, not a dict, because
    `ruleidentifier` and `stextraurlnotifyfields` repeat.
    """
    fields = {
        "sitereference": sitereference,
        "stprofile": profile,
        "currencyiso3a": currency,
        "mainamount": format_amount(amount),
        "version": "2",
        "orderreference": orderreference,
        "billingemail": email,
        "accounttypedescription": "ECOM",
        "locale": locale,
        "_charset_": "UTF-8",
        "sitesecuritytimestamp": timestamp,
        "successfulurlredirect": return_url,
        "declinedurlredirect": return_url,
        "successfulurlnotification": notify_url,
        "declinedurlnotification": notify_url,
    }
    fields = {k: v for k, v in fields.items() if v not in (None, "")}
    pairs = list(fields.items())
    for rule in (
        RULE_SUCCESS_REDIRECT,
        RULE_DECLINED_REDIRECT,
        RULE_SUCCESS_NOTIFICATION,
        RULE_DECLINED_NOTIFICATION,
    ):
        pairs.append(("ruleidentifier", rule))
    for name in NOTIFY_FIELDS:
        pairs.append(("stextraurlnotifyfields", name))
    if password:
        # Site security is switched on per site by Trust Payments; without a password no hash is sent.
        pairs.append(("sitesecurity", request_hash(pairs, password, hash_fields)))
    return pairs


def payment_url(pairs, endpoint: str = DEFAULT_ENDPOINT) -> str:
    return endpoint + "?" + urlencode(pairs)


def notification_hash_matches(pairs, password: str) -> bool:
    """Check `responsesitesecurity` on a notification.

    `pairs` are the POSTed fields in the order received. The hash is
    sha256(values + password).

    The values are joined with no separators, so the hash alone does not tie a
    value to its field name. UNVERIFIED: whether the browser redirect carries a
    hash under the same password. If it does, verify over a fixed field list
    and refuse unknown fields before going live.

    The documentation ("Response site security", read 28 November 2026) says:
    values in ASCII order of the field names, notificationreference and
    responsesitesecurity left out, blank fields left out, then the password,
    which is the site security password. The WooCommerce plugin uses the order
    received instead. Both need the password, so accepting either is no weaker
    than accepting one.
    """
    if not password:
        return False
    names = [name for name, _ in pairs]
    if len(names) != len(set(names)):
        # A repeated field name has no honest reason and would make dict(pairs) ambiguous.
        return False
    received = ""
    hashed = []
    for name, value in pairs:
        if name == "responsesitesecurity":
            received = value
        elif name not in NOTIFICATION_HASH_IGNORED:
            hashed.append((name, value))
    if not received:
        return False

    def digest(items):
        plain = "".join(value for _, value in items) + password
        return hashlib.sha256(plain.encode("utf-8")).hexdigest()

    # Compared as bytes: compare_digest raises on a non-ASCII str.
    given = received.lower().encode("utf-8")
    candidates = (digest(hashed), digest(sorted(hashed, key=lambda item: item[0])))
    return any(hmac.compare_digest(candidate.encode("ascii"), given) for candidate in candidates)


@dataclass
class Notification:
    outcome: str
    reason: str = ""
    transactionreference: str = ""
    data: dict = field(default_factory=dict)


def read_notification(pairs, *, sitereference: str, amount: Decimal, currency: str) -> Notification:
    """Decide what a notification means for a payment of `amount` `currency`.

    Call only after notification_hash_matches(). A mismatch in site, currency
    or amount is IGNORED (and should be logged), never a reason to mark an
    order paid or failed.
    """
    data = dict(pairs)
    data.pop("responsesitesecurity", None)
    ref = data.get("transactionreference", "")

    def result(outcome, reason=""):
        return Notification(outcome, reason, ref, data)

    if data.get("sitereference", sitereference) != sitereference:
        return result(IGNORED, "site reference does not match")

    request_type = data.get("requesttypedescription", "AUTH")
    if request_type != "AUTH":
        return result(IGNORED, f"request type {request_type} is not a payment")

    errorcode = data.get("errorcode", "")
    if errorcode != "0":
        return result(FAILED, f"error code {errorcode or 'missing'}")

    if data.get("currencyiso3a", currency) != currency:
        return result(IGNORED, "currency does not match")

    expected = Decimal(format_amount(amount))
    try:
        if data.get("mainamount"):
            received = Decimal(data["mainamount"])
        elif data.get("baseamount"):
            # Base units. Two decimal places is right for EUR; other currencies
            # differ, which is why mainamount is preferred when it is present.
            received = Decimal(data["baseamount"]) / 100
        else:
            return result(IGNORED, "no amount in the notification")
    except ArithmeticError:
        return result(IGNORED, "amount is not a number")
    if received != expected:
        return result(IGNORED, f"amount {received} does not match {expected}")

    settlestatus = data.get("settlestatus", "")
    if settlestatus in (SETTLE_PENDING, SETTLE_MANUAL, SETTLE_SETTLING, SETTLE_SETTLED):
        return result(PAID)
    if settlestatus == SETTLE_SUSPENDED:
        return result(PENDING, "payment is suspended at Trust Payments")
    if settlestatus == SETTLE_CANCELLED:
        return result(FAILED, "payment was cancelled")
    return result(IGNORED, f"unknown settle status {settlestatus or 'missing'}")


def build_transaction_query(alias: str, sitereference: str, transactionreference: str) -> dict:
    """The JSON body of a TRANSACTIONQUERY for one transaction. Sent with HTTP Basic auth."""
    return {
        "alias": alias,
        "version": "1.00",
        "request": [
            {
                "requesttypedescriptions": ["TRANSACTIONQUERY"],
                "filter": {
                    "sitereference": [{"value": sitereference}],
                    "transactionreference": [{"value": transactionreference}],
                },
            }
        ],
    }


def read_transaction_query(body, transactionreference: str):
    """The record for `transactionreference` from a TRANSACTIONQUERY response, as
    (name, value) pairs ready for read_notification(), or None if Trust Payments
    does not report exactly that transaction.
    """
    response = first_response(body)
    records = response.get("records") or []
    if str(response.get("errorcode", "")) != "0":
        return None
    for record in records:
        if isinstance(record, dict) and record.get("transactionreference") == transactionreference:
            return [(str(k), str(v)) for k, v in record.items() if isinstance(v, (str, int, float))]
    return None


def base_units(amount: Decimal, places: int = 2) -> str:
    """275.00 EUR -> "27500". Base units with no separators, as `baseamount` expects."""
    return str(int((Decimal(amount) * (10 ** places)).to_integral_value()))


def _envelope(alias: str, request: dict) -> dict:
    return {"alias": alias, "version": "1.00", "request": [request]}


def build_refund(alias: str, sitereference: str, parenttransactionreference: str, baseamount: str) -> dict:
    """The JSON body of a REFUND of `baseamount` (base units) against a settled AUTH."""
    return _envelope(
        alias,
        {
            "requesttypedescriptions": ["REFUND"],
            "sitereference": sitereference,
            "parenttransactionreference": parenttransactionreference,
            "baseamount": baseamount,
        },
    )


def build_cancel(alias: str, sitereference: str, transactionreference: str) -> dict:
    """The JSON body that cancels an AUTH before settlement, so the card is never charged."""
    return _envelope(
        alias,
        {
            "requesttypedescriptions": ["TRANSACTIONUPDATE"],
            "filter": {
                "sitereference": [{"value": sitereference}],
                "transactionreference": [{"value": transactionreference}],
            },
            "updates": {"settlestatus": SETTLE_CANCELLED},
        },
    )


def first_response(body) -> dict:
    """The first response record of a Webservices answer, or {} if there is none.

    Raw JSON answers use "response"; the vendor libraries show "responses".
    """
    if not isinstance(body, dict):
        return {}
    for key in ("response", "responses"):
        records = body.get(key)
        if isinstance(records, list) and records and isinstance(records[0], dict):
            return records[0]
    return {}
