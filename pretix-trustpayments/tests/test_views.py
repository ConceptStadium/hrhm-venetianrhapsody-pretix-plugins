import hashlib
from datetime import timedelta
from decimal import Decimal
from urllib.parse import parse_qsl, urlencode, urlsplit

import pytest
import requests
from django.utils.timezone import now
from django_scopes import scopes_disabled
from pretix.base.models import Event, Order, OrderPayment, OrderRefund, Organizer
from pretix.base.payment import PaymentException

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


# --- Refunds through the Webservices API ---


class FakeResponse:
    def __init__(self, body):
        self.body = body

    def raise_for_status(self):
        pass

    def json(self):
        return self.body


def ws_record(**overrides):
    record = {
        "transactionreference": "1-2-345",
        "sitereference": SITE,
        "requesttypedescription": "AUTH",
        "errorcode": "0",
        "settlestatus": "100",
        "baseamount": "27500",
        "currencyiso3a": "EUR",
    }
    record.update(overrides)
    return {"response": [{"errorcode": "0", "errormessage": "Ok", "records": [record]}]}


@pytest.fixture
def ws_event(event):
    event.settings.set("payment_trustpayments_ws_username", "ws@example.org")
    event.settings.set("payment_trustpayments_ws_password", "ws-pw")
    return event


@pytest.fixture
def paid(client, payment):
    fields, _ = start(payment)
    assert post_notification(client, fields).status_code == 200
    return reload(payment)


def make_refund(payment, amount="275.00"):
    with scopes_disabled():
        return payment.order.refunds.create(
            payment=payment,
            source=OrderRefund.REFUND_SOURCE_ADMIN,
            state=OrderRefund.REFUND_STATE_CREATED,
            amount=Decimal(amount),
            provider="trustpayments",
        )


def gateway_answers(monkeypatch, *answers):
    """Trust Payments answers in turn; an exception instance is raised instead."""
    calls = []
    queue = list(answers)

    def fake_post(url, json, auth, timeout):
        calls.append((url, json, auth))
        answer = queue.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return FakeResponse(answer)

    monkeypatch.setattr("pretix_trustpayments.payment.requests.post", fake_post)
    return calls


def run_refund(refund):
    with scopes_disabled():
        refund.payment.payment_provider.execute_refund(refund)
        refund.refresh_from_db()
    return refund


REFUND_OK = {"response": [{"errorcode": "0", "errormessage": "Ok", "requesttypedescription": "REFUND",
                           "transactionreference": "1-2-346", "settlestatus": "100", "baseamount": "10000"}]}
UPDATE_OK = {"response": [{"errorcode": "0", "errormessage": "Ok", "requesttypedescription": "TRANSACTIONUPDATE"}]}


@pytest.mark.django_db
def test_refunds_need_a_webservices_user_and_a_transaction_reference(paid, payment, event):
    with scopes_disabled():
        provider = paid.payment_provider
        assert provider.payment_refund_supported(paid) is False
        event.settings.set("payment_trustpayments_ws_username", "ws@example.org")
        event.settings.set("payment_trustpayments_ws_password", "ws-pw")
        provider = paid.payment_provider
        assert provider.payment_refund_supported(paid) is True
        assert provider.payment_partial_refund_supported(paid) is True
        paid.info_data = {}
        assert provider.payment_refund_supported(paid) is False


@pytest.mark.django_db
def test_a_settled_payment_is_refunded_in_part_with_a_refund_request(paid, ws_event, monkeypatch):
    calls = gateway_answers(monkeypatch, ws_record(), REFUND_OK)
    refund = run_refund(make_refund(paid, "100.00"))
    assert refund.state == OrderRefund.REFUND_STATE_DONE
    assert refund.info_data["transactionreference"] == "1-2-346"
    url, body, auth = calls[1]
    assert url == "https://webservices.securetrading.net/json/"
    assert auth == ("ws@example.org", "ws-pw")
    assert body["alias"] == "ws@example.org"
    assert body["request"] == [{
        "requesttypedescriptions": ["REFUND"],
        "sitereference": SITE,
        "parenttransactionreference": "1-2-345",
        "baseamount": "10000",
    }]


@pytest.mark.django_db
def test_an_unsettled_payment_is_cancelled_when_refunded_in_full(paid, ws_event, monkeypatch):
    calls = gateway_answers(monkeypatch, ws_record(settlestatus="0"), UPDATE_OK)
    refund = run_refund(make_refund(paid))
    assert refund.state == OrderRefund.REFUND_STATE_DONE
    request = calls[1][1]["request"][0]
    assert request["requesttypedescriptions"] == ["TRANSACTIONUPDATE"]
    assert request["filter"]["transactionreference"] == [{"value": "1-2-345"}]
    assert request["updates"] == {"settlestatus": "3"}


@pytest.mark.django_db
def test_an_unsettled_payment_cannot_be_refunded_in_part(paid, ws_event, monkeypatch):
    calls = gateway_answers(monkeypatch, ws_record(settlestatus="0"))
    with pytest.raises(PaymentException, match="not been settled"):
        run_refund(make_refund(paid, "100.00"))
    assert len(calls) == 1  # only the question, nothing was changed


@pytest.mark.django_db
def test_settling_cancelled_or_unknown_payments_are_left_alone(paid, ws_event, monkeypatch):
    for status in ("10", "3"):
        calls = gateway_answers(monkeypatch, ws_record(settlestatus=status))
        with pytest.raises(PaymentException):
            run_refund(make_refund(paid))
        assert len(calls) == 1
    empty = {"response": [{"errorcode": "0", "records": []}]}
    gateway_answers(monkeypatch, empty)
    with pytest.raises(PaymentException, match="does not report"):
        run_refund(make_refund(paid))


@pytest.mark.django_db
def test_a_refused_or_declined_refund_fails_with_the_reason(paid, ws_event, monkeypatch):
    refused = {"response": [{"errorcode": "20004", "errormessage": "Missing parent", "requesttypedescription": "ERROR"}]}
    gateway_answers(monkeypatch, ws_record(), refused)
    with pytest.raises(PaymentException, match="20004: Missing parent"):
        run_refund(make_refund(paid))
    declined = {"response": [{"errorcode": "70000", "errormessage": "Decline", "requesttypedescription": "REFUND"}]}
    gateway_answers(monkeypatch, ws_record(), declined)
    with pytest.raises(PaymentException, match="card issuer declined"):
        run_refund(make_refund(paid))


@pytest.mark.django_db
def test_when_trust_payments_cannot_be_asked_nothing_is_sent(paid, ws_event, monkeypatch):
    calls = gateway_answers(monkeypatch, requests.ConnectionError("down"))
    with pytest.raises(PaymentException, match="Nothing was refunded"):
        run_refund(make_refund(paid))
    assert len(calls) == 1


@pytest.mark.django_db
def test_no_answer_to_the_refund_itself_leaves_it_open_for_checking(paid, ws_event, monkeypatch):
    gateway_answers(monkeypatch, ws_record(), requests.Timeout("slow"))
    refund = run_refund(make_refund(paid))
    assert refund.state == OrderRefund.REFUND_STATE_TRANSIT
    assert refund.info_data["outcome"] == "unknown"
    with scopes_disabled():
        assert refund.order.all_logentries().filter(action_type="pretix_trustpayments.refund.unknown").exists()


@pytest.mark.django_db
def test_a_webservices_user_does_not_replace_the_signature_on_notifications(client, payment, ws_event, monkeypatch):
    fields, _ = start(payment)
    calls = gateway_answers(monkeypatch, ws_record(settlestatus="0"))
    data = {"orderreference": fields["orderreference"], "transactionreference": "1-2-345", "errorcode": "0",
            "settlestatus": "0", "mainamount": "275.00", "currencyiso3a": "EUR", "sitereference": SITE}
    path = urlsplit(fields["successfulurlnotification"]).path
    assert client.post(path, urlencode(data), content_type="application/x-www-form-urlencoded").status_code == 403
    assert reload(payment).state == OrderPayment.PAYMENT_STATE_CREATED
    assert calls == []
