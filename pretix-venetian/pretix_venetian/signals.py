from django.dispatch import receiver
from django.utils.safestring import mark_safe
from django.utils.translation import gettext_lazy as _
from pretix.base.email import TemplateBasedMailRenderer
from pretix.base.signals import register_html_mail_renderers
from pretix.presale.signals import footer_link, html_head
from pretix.presale.style import register_fonts

from . import __version__

SOURCE_URL = "https://github.com/ConceptStadium/hrhm-venetianrhapsody-pretix-plugins"

# Plain /static/ path (not {% static %}): nginx serves the file as is, and the
# version query string busts the browser cache (nginx sends max-age 365d).
_HEAD = (
    '<link rel="preload" href="/static/pretix_venetian/fonts/apex-sans-book.woff2" as="font" type="font/woff2" crossorigin>'
    f'<link rel="stylesheet" href="/static/pretix_venetian/theme.css?v={__version__}">'
    f'<script src="/static/pretix_venetian/defaults.js?v={__version__}" defer></script>'
)


@receiver(html_head, dispatch_uid="pretix_venetian_html_head")
def add_theme(sender, request=None, **kwargs):
    # Marked safe: the eventsignal template tag escapes plain strings.
    return mark_safe(_HEAD)


# Added alongside pretix's own "powered by pretix" notice, which stays
# (pretix licence, additional terms, item 2). The source link serves AGPL section 13.
@receiver(footer_link, dispatch_uid="pretix_venetian_footer_link")
def add_footer_links(sender, request=None, **kwargs):
    return [
        # Only the company name is a link; the slogan is added after it by theme.css.
        {"label": "Concept Stadium", "url": "https://conceptstadium.com/"},
        {"label": "Source code", "url": SOURCE_URL},
    ]


# Brand design for the HTML part of every email pretix sends for an event. It is a choice per
# event: Settings, E-mail, E-mail design. The email texts themselves stay in the event settings.
# The logo and the thumbnail are brand files and are added when the image is built (they are
# not in this repository): static/pretix_venetian/email/logo.png and thumb.png.
class VenetianMailRenderer(TemplateBasedMailRenderer):
    verbose_name = _("Venetian Rhapsody")
    identifier = "venetian"
    thumbnail_filename = "pretix_venetian/email/thumb.png"
    template_name = "pretix_venetian/email/venetian.html"


@receiver(register_html_mail_renderers, dispatch_uid="pretix_venetian_mail_renderers")
def register_mail_renderers(sender, **kwargs):
    return [VenetianMailRenderer]


# Apex Sans for PDF tickets (Settings, Tickets, layout editor). PDF only: the shop pages get the
# font from theme.css. The .ttf files are brand files, added when the image is built. "Apex Sans
# Light" is its own family because a pretix font family has only regular, bold and italic.
@receiver(register_fonts, dispatch_uid="pretix_venetian_fonts")
def register_pdf_fonts(sender, **kwargs):
    base = "pretix_venetian/fonts/apex-sans-"
    return {
        "Apex Sans": {
            "regular": {"truetype": base + "book.ttf"},
            "bold": {"truetype": base + "bold.ttf"},
            "pdf_only": True,
        },
        "Apex Sans Light": {
            "regular": {"truetype": base + "light.ttf"},
            "pdf_only": True,
        },
    }
