import logging
from collections import OrderedDict
from datetime import datetime, timezone

import requests
from django import forms
from django.core import signing
from django.http import HttpRequest
from django.template.loader import get_template
from django.utils.translation import gettext_lazy as _
from pretix.base.forms import SecretKeySettingsField
from pretix.base.models import OrderPayment
from pretix.base.payment import BasePaymentProvider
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
                        "Optional but recommended. With a Webservices user, every result is checked "
                        "directly with Trust Payments before an order is marked as paid."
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
        return "<div class='alert alert-info'>%s</div>" % _(
            "Refunds are not sent to Trust Payments from here. Refund in the Trust Payments "
            "portal, then record the refund on the order."
        )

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

    # Refunds are made in the Trust Payments portal and recorded by hand (v1).

    def payment_refund_supported(self, payment: OrderPayment) -> bool:
        return False

    def payment_partial_refund_supported(self, payment: OrderPayment) -> bool:
        return False

    def shred_payment_info(self, obj: OrderPayment):
        info = obj.info_data
        if not info:
            return
        kept = {k: info[k] for k in ("orderreference", "transactionreference") if k in info}
        kept["_shredded"] = True
        obj.info_data = kept
        obj.save(update_fields=["info"])
