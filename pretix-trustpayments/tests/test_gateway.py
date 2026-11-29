import hashlib
from decimal import Decimal
from urllib.parse import parse_qsl, urlsplit

from pretix_trustpayments import gateway as g

PASSWORD = "s3cret-Å"


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def make_request(**overrides):
    args = dict(
        sitereference="test_site12345",
        amount=Decimal("275"),
        currency="EUR",
        orderreference="NYE2026-ABCDE-P-1",
        timestamp="2026-11-27 12:00:00",
        return_url="https://shop.example/return/",
        notify_url="https://shop.example/notify/",
        password=PASSWORD,
        email="guest@example.org",
    )
    args.update(overrides)
    return g.build_request(**args)


def notification(password=PASSWORD, order="received", **overrides):
    fields = {
        "orderreference": "NYE2026-ABCDE-P-1",
        "sitereference": "test_site12345",
        "transactionreference": "1-2-345",
        "requesttypedescription": "AUTH",
        "errorcode": "0",
        "settlestatus": "0",
        "mainamount": "275.00",
        "currencyiso3a": "EUR",
    }
    fields.update(overrides)
    pairs = list(fields.items())
    hashed = sorted(pairs) if order == "sorted" else pairs
    digest = sha("".join(v for _, v in hashed) + password)
    return pairs + [("notificationreference", "9-9-9"), ("responsesitesecurity", digest)]


def read(pairs, amount="275.00"):
    return g.read_notification(pairs, sitereference="test_site12345", amount=Decimal(amount), currency="EUR")


def test_amount_is_main_units_with_two_decimals():
    assert g.format_amount(Decimal("275")) == "275.00"
    assert g.format_amount(Decimal("1350.5")) == "1350.50"


def test_request_hash_is_h_plus_sha256_of_fields_in_order_then_password():
    fields = {"sitereference": "site1", "currencyiso3a": "EUR", "mainamount": "275.00", "orderreference": "A1"}
    assert g.request_hash(fields, "pw") == "h" + sha("EUR275.00site1pw")


def test_request_hash_skips_blank_fields_and_honours_a_custom_field_list():
    fields = {"sitereference": "site1", "billingemail": "", "mainamount": "275.00"}
    assert g.request_hash(fields, "pw", ("mainamount", "billingemail", "sitereference")) == "h" + sha("275.00site1pw")


def test_request_carries_amount_rules_urls_and_a_valid_hash():
    pairs = make_request()
    fields = dict(pairs)
    assert fields["mainamount"] == "275.00"
    assert fields["currencyiso3a"] == "EUR"
    assert fields["successfulurlnotification"] == "https://shop.example/notify/"
    assert fields["declinedurlredirect"] == "https://shop.example/return/"
    assert [v for k, v in pairs if k == "ruleidentifier"] == ["STR-6", "STR-7", "STR-8", "STR-9"]
    assert "errorcode" in [v for k, v in pairs if k == "stextraurlnotifyfields"]
    expected = "h" + sha(
        "EUR" + "275.00" + "test_site12345" + "2" + "default" + "STR-6STR-7STR-8STR-9"
        + "https://shop.example/return/" * 2 + "https://shop.example/notify/" * 2
        + "".join(g.NOTIFY_FIELDS) + "2026-11-27 12:00:00" + PASSWORD
    )
    assert fields["sitesecurity"] == expected


def test_payment_url_round_trips_non_ascii_values():
    url = g.payment_url(make_request(email="åsa@example.org"))
    assert url.startswith(g.DEFAULT_ENDPOINT + "?")
    assert dict(parse_qsl(urlsplit(url).query))["billingemail"] == "åsa@example.org"


def test_notification_hash_accepts_received_order_and_sorted_order():
    assert g.notification_hash_matches(notification(order="received"), PASSWORD)
    assert g.notification_hash_matches(notification(order="sorted"), PASSWORD)


def test_notification_hash_rejects_wrong_password_tampering_and_missing_hash():
    assert not g.notification_hash_matches(notification(password="other"), PASSWORD)
    tampered = [(k, "1.00" if k == "mainamount" else v) for k, v in notification()]
    assert not g.notification_hash_matches(tampered, PASSWORD)
    unsigned = [(k, v) for k, v in notification() if k != "responsesitesecurity"]
    assert not g.notification_hash_matches(unsigned, PASSWORD)
    assert not g.notification_hash_matches(notification(password=""), "")


def test_successful_auth_is_paid_for_every_non_cancelled_settle_status():
    for status in ("0", "1", "10", "100"):
        result = read(notification(settlestatus=status))
        assert result.outcome == g.PAID, status
        assert result.transactionreference == "1-2-345"


def test_suspended_is_pending_and_cancelled_is_failed():
    assert read(notification(settlestatus="2")).outcome == g.PENDING
    assert read(notification(settlestatus="3")).outcome == g.FAILED


def test_error_code_other_than_zero_is_failed():
    assert read(notification(errorcode="70000")).outcome == g.FAILED


def test_wrong_amount_currency_site_or_request_type_is_ignored_never_paid():
    assert read(notification(mainamount="1.00")).outcome == g.IGNORED
    assert read(notification(currencyiso3a="GBP")).outcome == g.IGNORED
    assert read(notification(sitereference="someone_else")).outcome == g.IGNORED
    assert read(notification(requesttypedescription="THREEDQUERY")).outcome == g.IGNORED
    assert read(notification(settlestatus="")).outcome == g.IGNORED


def test_base_amount_is_used_when_main_amount_is_absent():
    pairs = [(k, v) for k, v in notification(baseamount="27500") if k != "mainamount"]
    assert read(pairs).outcome == g.PAID
    no_amount = [(k, v) for k, v in notification() if k != "mainamount"]
    assert read(no_amount).outcome == g.IGNORED


def test_notification_hash_rejects_repeated_field_names_and_non_ascii_hashes():
    pairs = notification()
    assert not g.notification_hash_matches(pairs + [("errorcode", "0")], PASSWORD)
    odd = [(k, "é" * 64 if k == "responsesitesecurity" else v) for k, v in pairs]
    assert not g.notification_hash_matches(odd, PASSWORD)


def test_no_request_password_means_no_site_security_field():
    assert "sitesecurity" not in dict(make_request(password=""))


def test_base_units_have_no_separators_and_follow_the_currency_places():
    assert g.base_units(Decimal("275.00")) == "27500"
    assert g.base_units(Decimal("10.99")) == "1099"
    assert g.base_units(Decimal("246"), 0) == "246"


def test_first_response_reads_either_envelope_key_and_survives_rubbish():
    assert g.first_response({"response": [{"errorcode": "0"}]}) == {"errorcode": "0"}
    assert g.first_response({"responses": [{"errorcode": "0"}]}) == {"errorcode": "0"}
    for rubbish in (None, [], {}, {"response": []}, {"response": ["x"]}, {"response": "x"}):
        assert g.first_response(rubbish) == {}
