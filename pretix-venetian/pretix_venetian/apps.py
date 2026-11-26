from django.utils.translation import gettext_lazy as _
from pretix.base.plugins import PluginConfig

from . import __version__


class PluginApp(PluginConfig):
    name = "pretix_venetian"
    verbose_name = "Venetian Rhapsody theme"

    class PretixPluginMeta:
        name = _("Venetian Rhapsody theme")
        author = "Concept Stadium"
        version = __version__
        category = "CUSTOMIZATION"
        description = _("Brand fonts, colours and logo matching venetianrhapsody.com.")
        visible = True

    def ready(self):
        from . import signals  # noqa: F401
