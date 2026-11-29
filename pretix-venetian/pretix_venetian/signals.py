from django.dispatch import receiver
from django.utils.safestring import mark_safe
from django.utils.translation import gettext_lazy as _
from pretix.base.email import TemplateBasedMailRenderer
from pretix.base.signals import layout_text_variables, register_html_mail_renderers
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


def ticket_guest_name(position, order, event):
    """The guest on the ticket. A package line has no guest of its own, so it shows
    the buyer: the name on the order's address, or else the first guest named in the package."""
    if position.attendee_name:
        return position.attendee_name
    address = getattr(order, "invoice_address", None)
    if address is not None and address.name:
        return address.name
    for included in order.positions.filter(addon_to=position).order_by("positionid"):
        if included.attendee_name:
            return included.attendee_name
    for other in order.positions.order_by("positionid"):
        if other.attendee_name:
            return other.attendee_name
    return ""


def ticket_event_date(position, order, event):
    """"31 December 2026, 18:00", in the event's time zone."""
    if not event.date_from:
        return ""
    begin = event.date_from.astimezone(event.timezone)
    return f"{begin.day} {begin:%B %Y}, {begin:%H:%M}"


def ticket_name(position, order, event):
    """The product name without a trailing "ticket": the label above it already says so."""
    name = str(position.item.name)
    if position.variation:
        name = f"{name} - {position.variation.value}"
    if name.lower().endswith(" ticket"):
        name = name[: -len(" ticket")]
    return name


@receiver(layout_text_variables, dispatch_uid="pretix_venetian_ticket_variables")
def ticket_variables(sender, **kwargs):
    return {
        "vr_guest_name": {
            "label": _("Guest name, or the buyer on a package"),
            "editor_sample": "Maria Borg",
            "evaluate": ticket_guest_name,
        },
        "vr_ticket_name": {
            "label": _("Product name without the word ticket"),
            "editor_sample": "Masquerade Ball",
            "evaluate": ticket_name,
        },
        "vr_event_date": {
            "label": _("Event start, written out"),
            "editor_sample": "31 December 2026, 18:00",
            "evaluate": ticket_event_date,
        },
    }


# Back office (staff only): a light brand layer on every control page.
from pretix.control.signals import html_page_start as control_html_page_start  # noqa: E402


@receiver(control_html_page_start, dispatch_uid="pretix_venetian_control_css")
def add_control_theme(sender, **kwargs):
    return mark_safe(f'<link rel="stylesheet" href="/static/pretix_venetian/control.css?v={__version__}">')
