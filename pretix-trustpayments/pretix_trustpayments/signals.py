from django.dispatch import receiver
from django.utils.translation import gettext_lazy as _
from pretix.base.signals import logentry_display, register_payment_providers

LOG_MESSAGES = {
    "pretix_trustpayments.notification.rejected": _("Trust Payments notification rejected: {reason}"),
    "pretix_trustpayments.notification.ignored": _("Trust Payments notification ignored: {reason}"),
    "pretix_trustpayments.notification.pending": _("Trust Payments notification: {reason}"),
}


@receiver(register_payment_providers, dispatch_uid="payment_trustpayments")
def register_payment_provider(sender, **kwargs):
    from .payment import TrustPayments

    return TrustPayments


@receiver(logentry_display, dispatch_uid="trustpayments_logentry_display")
def logentry_text(sender, logentry, **kwargs):
    message = LOG_MESSAGES.get(logentry.action_type)
    if message:
        return message.format(reason=logentry.parsed_data.get("reason", ""))
