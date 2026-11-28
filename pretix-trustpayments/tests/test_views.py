import hashlib
from datetime import timedelta
from decimal import Decimal
from urllib.parse import parse_qsl, urlencode, urlsplit

import pytest
from django.utils.timezone import now
from django_scopes import scopes_disabled
from pretix.base.models import Event, Order, OrderPayment, Organizer

NOTIFY_PASSWORD = "notify-pw"
REQUEST_PASSWORD = "request-pw"
SITE = "test_site12345"


@pytest.fixture
def event(db):
    organizer = Organizer.objects.create(name="Hotel", slug="hrhm")
    event = Event.objects.create(
        organizer=organizer,
        name="NYE",
        slug="nye2026",
        date_from=now() + timedelta(days=30),
        plugins="pretix_trustpayments",
        live=True,
        currency="EUR",
    )
    event.settings.set("payment_trustpayments__enabled", True)
    event.settings.set("payment_trustpayments_sitereference", SITE)
    event.settings.set("payment_trustpayments_request_password", REQUEST_PASSWORD)
    event.settings.set("payment_trustpayments_notification_password", NOTIFY_PASSWORD)
    return event


@pytest.fixture
def payment(event):
    with scopes_disabled():
        order = Order.objects.create(
            code="ABCDE",
            event=event,
            email="guest@example.org",
            status=Order.STATUS_PENDING,
            datetime=now(),
            expires=now() + timedelta(days=10),
            total=Decimal("275.00"),
            sales_channel=event.organizer.sales_channels.get(identifier="web"),
        )
        return order.payments.create(
            provider="trustpayments",
            amount=Decimal("275.00"),
            state=OrderPayment.PAYMENT_STATE_CREATED,
        )


def start(payment):
    """Run execute_payment without a browser; returns the fields sent to Trust Payments."""
    with scopes_disabled():
        provider = payment.payment_provider

        class Request:
            session = {}

        url = provider.execute_payment(Request(), payment)
        payment.refresh_from_db()
    return dict(parse_qsl(urlsplit(url).query)), url


def post_notification(client, fields, password=NOTIFY_PASSWORD, **overrides):
    data = {
        "orderreference": fields["orderreference"],
        "sitereference": SITE,
        "transactionreference": "1-2-345",
        "requesttypedescription": "AUTH",
        "errorcode": "0",
        "settlestatus": "0",
        "mainamount": "275.00",
        "currencyiso3a": "EUR",
    }
    data.update(overrides)
    digest = hashlib.sha256(("".join(data.values()) + password).encode()).hexdigest()
    data["responsesitesecurity"] = digest
    path = urlsplit(fields["successfulurlnotification"]).path
    return client.post(path, urlencode(data), content_type="application/x-www-form-urlencoded")


def reload(payment):
    with scopes_disabled():
        payment.refresh_from_db()
        payment.order.refresh_from_db()
    return payment


@pytest.mark.django_db
def test_execute_payment_builds_a_signed_payment_pages_url(payment):
    fields, url = start(payment)
    assert url.startswith("https://payments.securetrading.net/process/payments/choice?")
    assert fields["sitereference"] == SITE
    assert fields["mainamount"] == "275.00"
    assert fields["currencyiso3a"] == "EUR"
    assert fields["orderreference"] == "NYE2026-ABCDE-P-1"
    assert fields["sitesecurity"].startswith("h")
    assert "/trustpayments/notify/ABCDE/" in fields["successfulurlnotification"]
    assert "/trustpayments/return/ABCDE/" in fields["successfulurlredirect"]
    assert payment.info_data["orderreference"] == "NYE2026-ABCDE-P-1"


@pytest.mark.django_db
def test_signed_success_notification_marks_the_order_paid(client, payment):
    fields, _ = start(payment)
    assert post_notification(client, fields).status_code == 200
    reload(payment)
    assert payment.state == OrderPayment.PAYMENT_STATE_CONFIRMED
    assert payment.order.status == Order.STATUS_PAID
    assert payment.info_data["transactionreference"] == "1-2-345"


@pytest.mark.django_db
def test_repeated_notification_changes_nothing(client, payment):
    fields, _ = start(payment)
    post_notification(client, fields)
    assert post_notification(client, fields).status_code == 200
    with scopes_disabled():
        assert payment.order.payments.count() == 1
    assert reload(payment).state == OrderPayment.PAYMENT_STATE_CONFIRMED


@pytest.mark.django_db
def test_a_paid_order_is_never_moved_back_by_a_later_decline(client, payment):
    fields, _ = start(payment)
    post_notification(client, fields)
    post_notification(client, fields, errorcode="70000")
    post_notification(client, fields, settlestatus="2")
    reload(payment)
    assert payment.state == OrderPayment.PAYMENT_STATE_CONFIRMED
    assert payment.order.status == Order.STATUS_PAID


@pytest.mark.django_db
def test_wrong_signature_is_refused_and_logged(client, payment):
    fields, _ = start(payment)
    assert post_notification(client, fields, password="guess").status_code == 403
    reload(payment)
    assert payment.state == OrderPayment.PAYMENT_STATE_CREATED
    with scopes_disabled():
        assert payment.order.all_logentries().filter(
            action_type="pretix_trustpayments.notification.rejected"
        ).exists()


@pytest.mark.django_db
def test_no_notification_password_means_nothing_is_ever_confirmed(client, payment, event):
    event.settings.set("payment_trustpayments_notification_password", "")
    fields, _ = start(payment)
    assert post_notification(client, fields, password="").status_code == 403
    assert reload(payment).state == OrderPayment.PAYMENT_STATE_CREATED


@pytest.mark.django_db
def test_declined_notification_fails_the_payment_and_leaves_the_order_payable(client, payment):
    fields, _ = start(payment)
    assert post_notification(client, fields, errorcode="70000").status_code == 200
    reload(payment)
    assert payment.state == OrderPayment.PAYMENT_STATE_FAILED
    assert payment.order.status == Order.STATUS_PENDING


@pytest.mark.django_db
def test_wrong_amount_or_order_reference_is_ignored_and_logged(client, payment):
    fields, _ = start(payment)
    assert post_notification(client, fields, mainamount="1.00").status_code == 200
    assert post_notification(client, fields, orderreference="NYE2026-ZZZZZ-P-1").status_code == 200
    reload(payment)
    assert payment.state == OrderPayment.PAYMENT_STATE_CREATED
    with scopes_disabled():
        assert payment.order.all_logentries().filter(
            action_type="pretix_trustpayments.notification.ignored"
        ).count() == 2


@pytest.mark.django_db
def test_suspended_payment_is_pending_then_confirmed_later(client, payment):
    fields, _ = start(payment)
    post_notification(client, fields, settlestatus="2")
    assert reload(payment).state == OrderPayment.PAYMENT_STATE_PENDING
    post_notification(client, fields, settlestatus="100")
    assert reload(payment).state == OrderPayment.PAYMENT_STATE_CONFIRMED


@pytest.mark.django_db
def test_declined_then_successful_on_the_same_payment_is_paid(client, payment):
    fields, _ = start(payment)
    post_notification(client, fields, errorcode="70000")
    assert reload(payment).state == OrderPayment.PAYMENT_STATE_FAILED
    post_notification(client, fields, transactionreference="1-2-346")
    reload(payment)
    assert payment.state == OrderPayment.PAYMENT_STATE_CONFIRMED
    assert payment.order.status == Order.STATUS_PAID


@pytest.mark.django_db
def test_notify_url_with_a_wrong_secret_is_not_found(client, payment):
    fields, _ = start(payment)
    path = urlsplit(fields["successfulurlnotification"]).path.replace("/ABCDE/", "/ABCDE/x")
    assert client.post(path, "errorcode=0", content_type="application/x-www-form-urlencoded").status_code == 404


def return_path(client, payment, fields):
    session = client.session
    session["payment_trustpayments_order_secret"] = payment.order.secret
    session.save()
    return urlsplit(fields["successfulurlredirect"]).path


@pytest.mark.django_db
def test_return_page_never_confirms_a_payment_and_waits_without_a_reload(client, payment):
    fields, _ = start(payment)
    response = client.get(return_path(client, payment, fields) + "?errorcode=0&settlestatus=100")
    body = response.content.decode()
    assert response.status_code == 200
    assert 'http-equiv="refresh"' in body and "?w=1" in body
    reload(payment)
    assert payment.state == OrderPayment.PAYMENT_STATE_CREATED
    assert payment.order.status == Order.STATUS_PENDING


@pytest.mark.django_db
def test_return_page_moves_on_to_the_order_once_the_notification_arrives(client, payment):
    fields, _ = start(payment)
    path = return_path(client, payment, fields)
    assert client.get(path).status_code == 200
    post_notification(client, fields)
    response = client.get(path + "?w=1")
    assert response.status_code == 302
    assert "/order/ABCDE/" in response["Location"]
    assert response["Location"].endswith("?paid=yes")


@pytest.mark.django_db
def test_return_page_stops_waiting_after_the_limit(client, payment):
    fields, _ = start(payment)
    response = client.get(return_path(client, payment, fields) + "?w=20")
    assert response.status_code == 302
    assert "/order/ABCDE/" in response["Location"]


@pytest.mark.django_db
def test_return_page_after_a_decline_goes_straight_to_the_order(client, payment):
    fields, _ = start(payment)
    post_notification(client, fields, errorcode="70000")
    response = client.get(return_path(client, payment, fields))
    assert response.status_code == 302
    assert "/order/ABCDE/" in response["Location"]


@pytest.mark.django_db
def test_return_page_without_the_guests_session_goes_to_the_shop_front(client, payment):
    fields, _ = start(payment)
    response = client.get(urlsplit(fields["successfulurlredirect"]).path)
    assert response.status_code == 302
    assert "/order/" not in response["Location"]


def overlay_start(payment):
    with scopes_disabled():
        provider = payment.payment_provider

        class Request:
            session = {"iframe_session": True}

        url = provider.execute_payment(Request(), payment)
        payment.refresh_from_db()
    parts = urlsplit(url)
    return parts.path + "?" + parts.query


@pytest.mark.django_db
def test_overlay_page_opens_the_card_page_in_a_new_window_and_keeps_checking(client, payment):
    path = overlay_start(payment)
    assert "/trustpayments/redirect/?data=" in path
    response = client.get(path)
    body = response.content.decode()
    assert response.status_code == 200
    assert "X-Frame-Options" not in response
    assert 'target="_blank"' in body and "go=1" in body
    assert 'http-equiv="refresh"' in body and "w=1" in body
    assert "redirect.js" in body
    again = client.get(path + "&w=1").content.decode()
    assert "redirect.js" not in again and "w=2" in again


@pytest.mark.django_db
def test_overlay_new_window_gets_the_session_and_goes_to_trust_payments(client, payment):
    path = overlay_start(payment)
    response = client.get(path + "&go=1")
    assert response.status_code == 302
    assert response["Location"].startswith("https://payments.securetrading.net/")
    assert client.session["payment_trustpayments_order_secret"] == payment.order.secret


@pytest.mark.django_db
def test_overlay_page_moves_on_to_the_order_once_paid_with_no_reload(client, payment):
    path = overlay_start(payment)
    fields = dict(parse_qsl(urlsplit(client.get(path + "&go=1")["Location"]).query))
    assert client.get(path + "&w=1").status_code == 200
    post_notification(client, fields)
    response = client.get(path + "&w=2")
    assert response.status_code == 302
    assert "/order/ABCDE/" in response["Location"] and response["Location"].endswith("?paid=yes")


@pytest.mark.django_db
def test_overlay_page_goes_to_the_order_after_a_decline(client, payment):
    path = overlay_start(payment)
    fields = dict(parse_qsl(urlsplit(client.get(path + "&go=1")["Location"]).query))
    post_notification(client, fields, errorcode="70000")
    response = client.get(path + "&w=1")
    assert response.status_code == 302 and "/order/ABCDE/" in response["Location"]


@pytest.mark.django_db
def test_overlay_page_stops_checking_after_the_limit_and_rejects_tampered_data(client, payment):
    path = overlay_start(payment)
    assert 'http-equiv="refresh"' not in client.get(path + "&w=240").content.decode()
    assert client.get(path + "x").status_code == 400


@pytest.mark.django_db
def test_refunds_are_manual(payment):
    with scopes_disabled():
        provider = payment.payment_provider
        assert provider.payment_refund_supported(payment) is False
        assert provider.payment_partial_refund_supported(payment) is False


# --- Checking results directly with Trust Payments (Webservices user set) ---


def ws_record(fields, **overrides):
    record = {
        "transactionreference": "1-2-345",
        "orderreference": fields["orderreference"],
        "sitereference": SITE,
        "requesttypedescription": "AUTH",
        "errorcode": "0",
        "settlestatus": "0",
        "baseamount": "27500",
        "currencyiso3a": "EUR",
    }
    record.update(overrides)
    return {"response": [{"errorcode": "0", "errormessage": "Ok", "records": [record]}]}


class FakeResponse:
    def __init__(self, body):
        self.body = body

    def raise_for_status(self):
        pass

    def json(self):
        return self.body


@pytest.fixture
def ws_event(event):
    event.settings.set("payment_trustpayments_notification_password", "")
    event.settings.set("payment_trustpayments_ws_username", "ws@example.org")
    event.settings.set("payment_trustpayments_ws_password", "ws-pw")
    return event


def post_unsigned(client, fields, **overrides):
    data = {"orderreference": fields["orderreference"], "transactionreference": "1-2-345", "errorcode": "0",
            "settlestatus": "0", "mainamount": "275.00", "currencyiso3a": "EUR", "sitereference": SITE}
    data.update(overrides)
    path = urlsplit(fields["successfulurlnotification"]).path
    return client.post(path, urlencode(data), content_type="application/x-www-form-urlencoded")


@pytest.mark.django_db
def test_unsigned_notification_is_confirmed_when_trust_payments_reports_the_transaction(client, payment, ws_event, monkeypatch):
    fields, _ = start(payment)
    calls = []

    def fake_post(url, json, auth, timeout):
        calls.append((url, json, auth))
        return FakeResponse(ws_record(fields))

    monkeypatch.setattr("pretix_trustpayments.payment.requests.post", fake_post)
    assert post_unsigned(client, fields).status_code == 200
    reload(payment)
    assert payment.state == OrderPayment.PAYMENT_STATE_CONFIRMED
    url, body, auth = calls[0]
    assert url == "https://webservices.securetrading.net/json/"
    assert auth == ("ws@example.org", "ws-pw")
    assert body["request"][0]["requesttypedescriptions"] == ["TRANSACTIONQUERY"]
    assert body["request"][0]["filter"]["transactionreference"] == [{"value": "1-2-345"}]


@pytest.mark.django_db
def test_forged_notification_is_refused_when_trust_payments_does_not_know_the_transaction(client, payment, ws_event, monkeypatch):
    fields, _ = start(payment)
    empty = {"response": [{"errorcode": "0", "errormessage": "Ok", "records": []}]}
    monkeypatch.setattr("pretix_trustpayments.payment.requests.post", lambda *a, **k: FakeResponse(empty))
    assert post_unsigned(client, fields).status_code == 403
    assert reload(payment).state == OrderPayment.PAYMENT_STATE_CREATED


@pytest.mark.django_db
def test_the_posted_fields_are_ignored_in_favour_of_what_trust_payments_reports(client, payment, ws_event, monkeypatch):
    fields, _ = start(payment)
    # Posted: success for 275.00. Trust Payments says: a 1.00 payment for another order.
    for record in (ws_record(fields, baseamount="100"), ws_record(fields, orderreference="NYE2026-ZZZZZ-P-1"),
                   ws_record(fields, errorcode="70000")):
        monkeypatch.setattr("pretix_trustpayments.payment.requests.post", lambda *a, record=record, **k: FakeResponse(record))
        assert post_unsigned(client, fields).status_code == 200
        assert reload(payment).state != OrderPayment.PAYMENT_STATE_CONFIRMED


@pytest.mark.django_db
def test_when_trust_payments_cannot_be_reached_the_notification_is_asked_for_again(client, payment, ws_event, monkeypatch):
    import requests

    fields, _ = start(payment)

    def boom(*args, **kwargs):
        raise requests.ConnectionError("down")

    monkeypatch.setattr("pretix_trustpayments.payment.requests.post", boom)
    assert post_unsigned(client, fields).status_code == 503
    assert reload(payment).state == OrderPayment.PAYMENT_STATE_CREATED
