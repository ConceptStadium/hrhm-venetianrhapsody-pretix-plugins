# Venetian Rhapsody pretix plugins

Source code of the modifications running on the Venetian Rhapsody Masquerade ticket shop (Hard Rock Hotel Malta, NYE 2026), published under the GNU AGPL v3 (see `LICENSE`), as pretix's licence requires. pretix itself: <https://github.com/pretix/pretix>.

| Plugin | What it does |
| --- | --- |
| `pretix-venetian` | Brand theme: stylesheet and footer credit, loaded through pretix's `html_head` and `footer_link` signals. |
| `pretix-trustpayments` | Card payments through Trust Payments hosted Payment Pages. Provisional; see its README. |

## Not included

The Apex Sans font files and the Hard Rock Hotel Malta logo are licensed brand assets of the hotel and are not distributed here. The theme expects them at `pretix_venetian/static/pretix_venetian/fonts/apex-sans-{book,bold,light}.woff2` and `pretix_venetian/static/pretix_venetian/logo.svg`; without them it falls back to system fonts and shows no logo.

## Install

Into a custom image based on `pretix/standalone`, following pretix's small-scale Docker guide:

```dockerfile
FROM pretix/standalone:2026.9.3
USER root
COPY pretix-venetian /tmp/pretix-venetian
RUN pip3 install --no-cache-dir /tmp/pretix-venetian
USER pretixuser
RUN cd /pretix/src && make production
```

Then enable the plugin in the event settings.

Maintained by Concept Stadium (<https://conceptstadium.com/>).
