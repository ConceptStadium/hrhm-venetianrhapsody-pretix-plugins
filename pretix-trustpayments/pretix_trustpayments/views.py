import logging
import urllib.parse

import requests

from django.contrib import messages
from django.core import signing
from django.db import transaction
from django.http import Http404, HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.decorators import method_decorator
from django.utils.functional import cached_property
from django.utils.translation import gettext_lazy as _
from django.views import View
from django.views.decorators.clickjacking import xframe_options_exempt
from django.views.decorators.csrf import csrf_exempt
from pretix.base.models import Order, OrderPayment, Quota
from pretix.base.payment import PaymentException
from pretix.base.services.locking import LockTimeoutException
from pretix.multidomain.urlreverse import eventreverse, eventreverse_absolute

from . import gateway
from .payment import REDIRECT_SALT, SESSION_KEY

logger = logging.getLogger(__name__)

FINAL_STATES = (
    OrderPayment.PAYMENT_STATE_CONFIRMED,
    OrderPayment.PAYMENT_STATE_REFUNDED,
)


# How long the two waiting pages keep checking. They use a meta refresh, no script.
OVERLAY_POLL_SECONDS = 5
OVERLAY_POLL_LIMIT = 240  # 20 minutes: the guest is typing card details in another window
RETURN_POLL_SECONDS = 3
RETURN_POLL_LIMIT = 20  # 1 minute: the notification normally arrives within seconds


def order_url(event, order, paid=False):
    url = eventreverse(event, "presale:event.order", kwargs={"order": order.code, "secret": order.secret})
    return url + ("?paid=yes" if paid else "")


def poll_count(request):
    try:
        return max(0, int(request.GET.get("w", "0")))
    except ValueError:
        return 0


@xframe_options_exempt
def redirect_view(request, *args, **kwargs):
    """The page left inside the widget overlay while the guest pays in a new window.

    A frame cannot be sent to the card page, so the card page opens in a new
    window. This page stays in the overlay and checks the payment every few
    seconds. Once the notification has arrived it moves the overlay on to the
    order, so the guest never has to reload anything.
    """
    try:
        data = signing.loads(request.GET.get("data", ""), salt=REDIRECT_SALT)
    except signing.BadSignature:
        return HttpResponseBadRequest("Invalid parameter")

    if "go" in request.GET:
        # Runs in the new window: give it the guest's session, then go to the card page.
        for key, value in data.get("session", {}).items():
            if key == SESSION_KEY:
                request.session[key] = value
        return redirect(data["url"])

    payment = None
    if data.get("payment"):
        payment = (
            OrderPayment.objects.filter(
                order__event=request.event,
                order__code=data.get("order"),
                pk=data["payment"],
                provider="trustpayments",
            )
            .select_related("order")
            .first()
        )
    if payment and payment.state == OrderPayment.PAYMENT_STATE_CONFIRMED:
        return redirect(order_url(request.event, payment.order, paid=payment.order.status == Order.STATUS_PAID))
    if payment and payment.state == OrderPayment.PAYMENT_STATE_FAILED:
        messages.error(request, _("Your payment did not go through. You can try again below."))
        return redirect(order_url(request.event, payment.order))

    tries = poll_count(request)
    base = eventreverse_absolute(request.event, "plugins:pretix_trustpayments:redirect")
    signed = {"data": request.GET.get("data", "")}
    refresh_url = ""
    if tries < OVERLAY_POLL_LIMIT:
        refresh_url = base + "?" + urllib.parse.urlencode({**signed, "w": tries + 1})
    response = render(
        request,
        "pretix_trustpayments/redirect.html",
        {
            "url": base + "?" + urllib.parse.urlencode({**signed, "go": "1"}),
            "first": tries == 0,
            "refresh_seconds": OVERLAY_POLL_SECONDS,
            "refresh_url": refresh_url,
        },
    )
    response._csp_ignore = True
    return response


class OrderViewMixin:
    def dispatch(self, request, *args, **kwargs):
        match = request.resolver_match
        try:
            self.order = request.event.orders.get_with_secret_check(
                code=kwargs["order"],
                received_secret=kwargs["hash"],
                tag=f"{match.namespace}:{match.url_name}:{kwargs['payment']}",
            )
        except Order.DoesNotExist:
            raise Http404("")
        return super().dispatch(request, *args, **kwargs)

    @cached_property
    def payment(self):
        return get_object_or_404(self.order.payments, pk=self.kwargs["payment"], provider="trustpayments")


@method_decorator(xframe_options_exempt, "dispatch")
class ReturnView(OrderViewMixin, View):
    """Where the guest lands after the card page. It decides nothing.

    Only the signed notification marks an order paid, so a guest who arrives
    before it is told the payment is being confirmed.
    """

    def get(self, request, *args, **kwargs):
        if request.session.get(SESSION_KEY) != self.order.secret:
            messages.error(
                request,
                _("Sorry, there was an error in the payment process. Please use the link in your email to continue."),
            )
            return redirect(eventreverse(request.event, "presale:event.index"))

        self.order.refresh_from_db()
        paid = self.order.status == Order.STATUS_PAID
        if self.payment.state == OrderPayment.PAYMENT_STATE_FAILED:
            messages.error(request, _("Your payment did not go through. You can try again below."))
        elif not paid and self.payment.state == OrderPayment.PAYMENT_STATE_CREATED:
            # The notification has not arrived yet: wait on a page that checks again by itself.
            tries = poll_count(request)
            if tries < RETURN_POLL_LIMIT:
                return render(
                    request,
                    "pretix_trustpayments/waiting.html",
                    {"refresh_seconds": RETURN_POLL_SECONDS, "refresh_url": f"{request.path}?w={tries + 1}"},
                )
            messages.info(
                request,
                _(
                    "We have not had confirmation of your payment yet. You do not need to pay again: "
                    "we will email you as soon as it is confirmed."
                ),
            )
        return redirect(order_url(request.event, self.order, paid=paid))


@method_decorator(csrf_exempt, "dispatch")
class NotifyView(OrderViewMixin, View):
    """Trust Payments' server-to-server result. The only thing that confirms a payment."""

    def post(self, request, *args, **kwargs):
        provider = self.payment.payment_provider
        pairs = urllib.parse.parse_qsl(request.body.decode("utf-8", "replace"), keep_blank_values=True)

        # Trust Payments signs notifications with the site security password.
        password = provider.settings.get("notification_password") or provider.settings.get("request_password") or ""
        if provider.can_query:
            # Do not trust what was posted: ask Trust Payments about the transaction it names.
            reference = dict(pairs).get("transactionreference", "")
            try:
                queried = provider.query_transaction(reference) if reference else None
            except (requests.RequestException, ValueError) as exc:
                logger.warning("Trust Payments query failed for %s: %s", self.payment.full_id, exc)
                return HttpResponse("query failed", status=503)
            if queried is None:
                self.log("rejected", "Trust Payments does not report this transaction")
                return HttpResponse("unknown transaction", status=403)
            pairs = queried
        elif not gateway.notification_hash_matches(pairs, password):
            # Field names only, never values: enough to see what Trust Payments sent.
            names = sorted({name for name, _ in pairs})
            self.log("rejected", "the signature is missing or wrong", {"fields_received": names})
            return HttpResponse("invalid signature", status=403)

        result = gateway.read_notification(
            pairs,
            sitereference=provider.settings.get("sitereference"),
            amount=self.payment.amount,
            currency=request.event.currency,
        )
        expected_reference = self.payment.info_data.get("orderreference")
        if result.data.get("orderreference") != expected_reference:
            self.log("ignored", "the order reference does not match this payment", result.data)
            return HttpResponse("ok")

        try:
            with transaction.atomic():
                payment = OrderPayment.objects.select_for_update().get(pk=self.payment.pk)
                self.apply(payment, result)
        except LockTimeoutException:
            return HttpResponse("busy", status=503)
        return HttpResponse("ok")

    def apply(self, payment, result):
        # A repeat, or anything arriving after the payment is settled: change nothing.
        if payment.state in FINAL_STATES:
            return
        info = {**payment.info_data, **result.data}

        if result.outcome == gateway.PAID:
            payment.info_data = info
            payment.save(update_fields=["info"])
            try:
                payment.confirm()
            except Quota.QuotaExceededException:
                # Paid but sold out meanwhile: pretix keeps the payment and flags the order for staff.
                pass
            except PaymentException as exc:
                self.log("ignored", str(exc), result.data)
        elif result.outcome == gateway.FAILED:
            payment.fail(info=info)
        elif result.outcome == gateway.PENDING:
            payment.info_data = info
            payment.state = OrderPayment.PAYMENT_STATE_PENDING
            payment.save(update_fields=["info", "state"])
            self.log("pending", result.reason, result.data)
        else:
            self.log("ignored", result.reason, result.data)

    def log(self, kind, reason, data=None):
        logger.warning("Trust Payments notification %s for %s: %s", kind, self.payment.full_id, reason)
        self.order.log_action(
            f"pretix_trustpayments.notification.{kind}",
            data={"reason": str(reason), "local_id": self.payment.local_id, "data": data or {}},
        )
