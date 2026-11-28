from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _

from . import __version__


class PluginApp(AppConfig):
    name = "pretix_trustpayments"
    verbose_name = "Trust Payments"

    class PretixPluginMeta:
        name = _("Trust Payments")
        author = "Concept Stadium"
        description = _("Card payments through Trust Payments' hosted Payment Pages.")
        category = "PAYMENT"
        visible = True
        version = __version__
        compatibility = "pretix>=2026.9.0"
        settings_links = [
            (
                (_("Payment"), _("Trust Payments")),
                "control:event.settings.payment.provider",
                {"provider": "trustpayments"},
            ),
        ]

    def ready(self):
        from . import signals  # NOQA
