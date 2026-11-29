import logging
from collections import OrderedDict
from datetime import datetime, timezone

import requests
from django import forms
from django.conf import settings as django_settings
from django.core import signing
from django.http import HttpRequest
from django.template.loader import get_template
from django.utils.translation import gettext_lazy as _
from pretix.base.forms import SecretKeySettingsField
from pretix.base.models import OrderPayment, OrderRefund
from pretix.base.payment import BasePaymentProvider, PaymentException
from pretix.base.settings import SettingsSandbox
from pretix.multidomain.urlreverse import eventreverse_absolute

from . import gateway

logger = logging.getLogger(__name__)

REDIRECT_SALT = "plugins:trustpayments:redirect:safe-redirect-data"
SESSION_KEY = "payment_trustpayments_order_secret"


class TrustPayments(BasePaymentProvider):
    identifier = "trustpayments"
    verbose_name = _("Trust Payments")
    public_name = _("Credit or debit card")
    abort_pending_allowed = True

    def __init__(self, event):
        super().__init__(event)
        self.settings = SettingsSandbox("payment", "trustpayments", event)

    @property
    def test_mode_message(self):
        return _(
            "Whether a payment is real depends on the site reference: use the test site "
            "reference Trust Payments gave you, and their test card numbers."
        )

    @property
    def settings_form_fields(self):
        fields = [
            (
                "sitereference",
                forms.CharField(
                    label=_("Site reference"),
                    help_text=_("From Trust Payments. Test and live sites have different references."),
                ),
            ),
            (
                "request_password",
                SecretKeySettingsField(
                    label=_("Site security password"),
                    help_text=_("The password agreed with Trust Payments for the request hash."),
                ),
            ),
            (
                "notification_password",
                SecretKeySettingsField(
                    label=_("Notification password"),
                    help_text=_(
                        "Only if Trust Payments gave you a separate password for URL notifications. "
                        "Leave empty to use the site security password."
                    ),
                    required=False,
                ),
            ),
            (
                "ws_username",
                forms.CharField(
                    label=_("Webservices username"),
                    help_text=_(
                        "Needed for refunds. With a Webservices user from Trust Payments, a payment "
                        "can be refunded from the order page here."
                    ),
                    required=False,
                ),
            ),
            (
                "ws_password",
                SecretKeySettingsField(label=_("Webservices password"), required=False),
            ),
            (
                "hash_fields",
                forms.CharField(
                    label=_("Request hash fields"),
                    help_text=_(
                        "Field names, comma separated, in the order set up for your site "
                        "by Trust Payments. The password is added at the end."
                    ),
                    initial=",".join(gateway.DEFAULT_REQUEST_HASH_FIELDS),
                ),
            ),
            (
                "profile",
                forms.CharField(
                    label=_("Payment Pages profile"),
                    help_text=_("The stprofile value. Leave as default unless you have a custom layout."),
                    initial="default",
                ),
            ),
            (
                "endpoint",
                forms.URLField(
                    label=_("Payment Pages address"),
                    initial=gateway.DEFAULT_ENDPOINT,
                ),
            ),
        ]
        return OrderedDict(fields + list(super().settings_form_fields.items()))

    def settings_content_render(self, request):
        if self.can_query:
            text = _(
                "Refunds are sent to Trust Payments from the order page. A payment that has not "
                "been settled yet can only be returned in full, which cancels it before the card is charged."
            )
        else:
            text = _(
                "Refunds need a Webservices user from Trust Payments. Until one is entered below, "
                "refund in the Trust Payments portal, then record the refund on the order."
            )
        return "<div class='alert alert-info'>%s</div>" % text

    # Asking Trust Payments directly

    @property
    def can_query(self) -> bool:
        return bool(self.settings.get("ws_username") and self.settings.get("ws_password"))

    def query_transaction(self, transactionreference: str):
        """Ask Trust Payments for a transaction. Returns pairs, or None if they do not know it.

        Raises requests.RequestException when Trust Payments cannot be reached, so the
        caller can ask for the notification to be sent again.
        """
        username = self.settings.get("ws_username")
        response = requests.post(
            self.settings.get("ws_endpoint") or gateway.WEBSERVICES_ENDPOINT,
            json=gateway.build_transaction_query(username, self.settings.get("sitereference"), transactionreference),
            auth=(username, self.settings.get("ws_password")),
            timeout=20,
        )
        response.raise_for_status()
        return gateway.read_transaction_query(response.json(), transactionreference)

    # Checkout

    def payment_is_valid_session(self, request: HttpRequest):
        return True

    def checkout_prepare(self, request, cart):
        return True

    def payment_prepare(self, request, payment):
        return True

    def payment_form_render(self, request, total=None, order=None) -> str:
        return get_template("pretix_trustpayments/checkout_payment_form.html").render({"request": request})

    def checkout_confirm_render(self, request, order=None, info_data=None) -> str:
        return get_template("pretix_trustpayments/checkout_payment_form.html").render({"request": request})

    def hash_fields(self):
        names = [name.strip() for name in (self.settings.get("hash_fields") or "").split(",")]
        return tuple(name for name in names if name) or gateway.DEFAULT_REQUEST_HASH_FIELDS

    def order_reference(self, payment: OrderPayment) -> str:
        return f"{self.event.slug.upper()}-{payment.full_id}"

    def execute_payment(self, request: HttpRequest, payment: OrderPayment):
        order = payment.order

        def url(name):
            return eventreverse_absolute(
                self.event,
                f"plugins:pretix_trustpayments:{name}",
                kwargs={
                    "order": order.code,
                    "payment": payment.pk,
                    "hash": order.tagged_secret(f"plugins:pretix_trustpayments:{name}:{payment.pk}"),
                },
            )

        reference = self.order_reference(payment)
        pairs = gateway.build_request(
            sitereference=self.settings.get("sitereference"),
            amount=payment.amount,
            currency=self.event.currency,
            orderreference=reference,
            timestamp=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
            return_url=url("return"),
            notify_url=url("notify"),
            password=self.settings.get("request_password") or "",
            email=order.email or "",
            profile=self.settings.get("profile") or "default",
            hash_fields=self.hash_fields(),
        )
        payment.info_data = {"orderreference": reference}
        payment.save(update_fields=["info"])

        target = gateway.payment_url(pairs, self.settings.get("endpoint") or gateway.DEFAULT_ENDPOINT)
        if request is None:
            return None
        request.session[SESSION_KEY] = order.secret
        if request.session.get("iframe_session", False):
            # Inside the widget overlay: leave the frame before going to the card page.
            data = signing.dumps(
                {"url": target, "order": order.code, "payment": payment.pk, "session": {SESSION_KEY: order.secret}},
                salt=REDIRECT_SALT,
            )
            return eventreverse_absolute(self.event, "plugins:pretix_trustpayments:redirect") + "?data=" + data
        return target

    # After checkout

    def payment_pending_render(self, request, payment) -> str:
        return get_template("pretix_trustpayments/pending.html").render({"payment": payment})

    def payment_control_render(self, request, payment) -> str:
        return get_template("pretix_trustpayments/control.html").render({"info": payment.info_data})

    def api_payment_details(self, payment: OrderPayment):
        info = payment.info_data
        return {
            "orderreference": info.get("orderreference"),
            "transactionreference": info.get("transactionreference"),
        }

    def matching_id(self, payment: OrderPayment):
        return payment.info_data.get("transactionreference")

    # Refunds, through the Webservices API. They need a Webservices user.

    def webservices_post(self, body: dict) -> dict:
        """Send one Webservices request; returns its first response record."""
        response = requests.post(
            self.settings.get("ws_endpoint") or gateway.WEBSERVICES_ENDPOINT,
            json=body,
            auth=(self.settings.get("ws_username"), self.settings.get("ws_password")),
            timeout=30,
        )
        response.raise_for_status()
        return gateway.first_response(response.json())

    def payment_refund_supported(self, payment: OrderPayment) -> bool:
        return self.can_query and bool(payment.info_data.get("transactionreference"))

    def payment_partial_refund_supported(self, payment: OrderPayment) -> bool:
        return self.payment_refund_supported(payment)

    def execute_refund(self, refund: OrderRefund):
        payment = refund.payment
        reference = (payment.info_data or {}).get("transactionreference") if payment else None
        if not (self.can_query and reference):
            raise PaymentException(_("This payment cannot be refunded from here. Refund it at Trust Payments."))
        alias = self.settings.get("ws_username")
        site = self.settings.get("sitereference")

        # Nothing has been changed yet if either of these fails.
        try:
            record = self.query_transaction(reference)
        except (requests.RequestException, ValueError) as exc:
            logger.warning("Trust Payments query before refund %s failed: %s", refund.full_id, exc)
            raise PaymentException(_("Trust Payments could not be reached. Nothing was refunded. Please try again."))
        if record is None:
            raise PaymentException(_("Trust Payments does not report this payment. Nothing was refunded."))
        status = dict(record).get("settlestatus", "")

        if status == gateway.SETTLE_SETTLED:
            places = django_settings.CURRENCY_PLACES.get(self.event.currency, 2)
            body = gateway.build_refund(alias, site, reference, gateway.base_units(refund.amount, places))
            sent = "REFUND"
        elif status in (gateway.SETTLE_PENDING, gateway.SETTLE_MANUAL, gateway.SETTLE_SUSPENDED):
            if refund.amount != payment.amount:
                raise PaymentException(
                    _(
                        "This payment has not been settled yet, so only the full amount can be returned "
                        "today. Part of it can be refunded once it is settled, usually the next day."
                    )
                )
            body = gateway.build_cancel(alias, site, reference)
            sent = "TRANSACTIONUPDATE"
        elif status == gateway.SETTLE_CANCELLED:
            raise PaymentException(
                _("Trust Payments has already cancelled this payment, so the card was not charged. Record the refund by hand.")
            )
        else:
            raise PaymentException(_("Trust Payments is settling this payment now. Please try the refund again tomorrow."))

        try:
            answer = self.webservices_post(body)
        except (requests.RequestException, ValueError) as exc:
            # Sent, but no answer: the refund may or may not have gone through. Do not invite a second one.
            logger.error("Trust Payments gave no answer to %s for refund %s: %s", sent, refund.full_id, exc)
            refund.info_data = {"sent": sent, "parenttransactionreference": reference, "outcome": "unknown"}
            refund.state = OrderRefund.REFUND_STATE_TRANSIT
            refund.save(update_fields=["info", "state"])
            refund.order.log_action(
                "pretix_trustpayments.refund.unknown",
                data={"local_id": refund.local_id, "sent": sent, "transactionreference": reference},
            )
            return

        errorcode = str(answer.get("errorcode", ""))
        expected_type = "REFUND" if sent == "REFUND" else "TRANSACTIONUPDATE"
        if errorcode != "0" or answer.get("requesttypedescription", expected_type) != expected_type:
            message = str(answer.get("errormessage", "") or "no reason given")
            refund.order.log_action(
                "pretix_trustpayments.refund.refused",
                data={"local_id": refund.local_id, "sent": sent, "errorcode": errorcode, "errormessage": message},
            )
            if errorcode == "70000":
                raise PaymentException(
                    _("The card issuer declined the refund. Please arrange it with the guest another way, such as a bank transfer.")
                )
            raise PaymentException(
                _("Trust Payments did not accept the refund ({code}: {message}).").format(code=errorcode or "?", message=message)
            )

        kept = ("transactionreference", "settlestatus", "baseamount", "currencyiso3a", "authcode", "transactionstartedtimestamp")
        refund.info_data = {
            "sent": sent,
            "parenttransactionreference": reference,
            **{name: str(answer[name]) for name in kept if name in answer},
        }
        refund.save(update_fields=["info"])
        refund.done()

    def refund_control_render(self, request, refund) -> str:
        return get_template("pretix_trustpayments/control_refund.html").render({"info": refund.info_data})

    def shred_payment_info(self, obj: OrderPayment):
        info = obj.info_data
        if not info:
            return
        kept = {k: info[k] for k in ("orderreference", "transactionreference") if k in info}
        kept["_shredded"] = True
        obj.info_data = kept
        obj.save(update_fields=["info"])
