from django.dispatch import receiver
from pretix.presale.signals import footer_link, html_head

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
    return _HEAD


# Added alongside pretix's own "powered by pretix" notice, which stays
# (pretix licence, additional terms, item 2). The source link serves AGPL section 13.
@receiver(footer_link, dispatch_uid="pretix_venetian_footer_link")
def add_footer_links(sender, request=None, **kwargs):
    return [
        # Only the company name is a link; the slogan is added after it by theme.css.
        {"label": "Concept Stadium", "url": "https://conceptstadium.com/"},
        {"label": "Source code", "url": SOURCE_URL},
    ]
