# pretix-trustpayments

Card payments for pretix through [Trust Payments](https://www.trustpayments.com/) hosted Payment Pages. The guest pays on Trust Payments' page; no card data reaches the pretix server.

**Status: provisional.** The request works on the hotel's test site; a signed notification from Trust Payments has not been seen yet. See "To verify before a real payment".

## How it works

1. **Redirect.** At the end of checkout (or from the order page, for orders that needed approval) pretix sends the guest to Payment Pages with the amount, currency, an order reference and a `sitesecurity` hash. Inside the pretix widget overlay the guest first leaves the frame.
2. **Notification.** Trust Payments POSTs the result to `/<organizer>/<event>/trustpayments/notify/<order>/<secret>/<payment>/`. The plugin checks the `responsesitesecurity` hash, the site reference, the order reference, the amount and the currency, and only then marks the payment confirmed or failed. This is the only thing that confirms a payment.
3. **Return.** The guest comes back to `/trustpayments/return/...`, which only redirects to the order page. If the notification has not arrived yet, the page says the payment is being confirmed.

Rules the notification handler keeps:

- A repeat changes nothing.
- A confirmed payment is never moved back by a later decline or "suspended" notification.
- A notification with a missing or wrong hash gets HTTP 403 and an entry in the order log.
- A signed notification with the wrong amount, currency, site or order reference is logged and ignored.
- With no password set and no Webservices user, nothing is ever confirmed.
- With a Webservices user set, the handler asks Trust Payments about the transaction and uses that answer in place of the posted fields.

## Refunds

Not sent to Trust Payments in this version. Refund in the Trust Payments portal (MyST), then record a manual refund on the order in pretix.

## Settings (event, Settings, Payment, Trust Payments)

| Setting | Meaning |
| --- | --- |
| Site reference | From Trust Payments. Test and live sites have different references. |
| Site security password | Shared secret agreed with Trust Payments support. Used for the request hash and, by Trust Payments, to sign notifications. |
| Notification password | Only if it differs from the site security password. Empty means the site security password is used. |
| Webservices user and password | Optional. Lets the handler confirm a notification by asking Trust Payments, without a hash. |
| Request hash fields | Field names in the order set up for the site. Default: Trust Payments' documented default list (see `DEFAULT_REQUEST_HASH_FIELDS` in `gateway.py`). |
| Payment Pages profile | `stprofile`, default `default`. |
| Payment Pages address | Default `https://payments.securetrading.net/process/payments/choice`. |

## To verify before a real payment

The wire format first followed Trust Payments' own WooCommerce plugin (`trust-payments-hosted-payment-pages-integration` 3.2.0). Points still marked `UNVERIFIED` in `pretix_trustpayments/gateway.py` have not been checked.

Checked on 27 November 2026 against the hotel's test site reference:

- The Payment Pages address accepts a GET with a query string and shows the amount and order reference.
- The test site needed no `sitesecurity` hash. With no site security password set, the plugin sends none.
- A real test payment reached Trust Payments and its notification reached the plugin, with the fields asked for in `stextraurlnotifyfields` but no `responsesitesecurity`. Trust Payments support: that field is sent once site security is set up for the site reference.
- Simulated notifications sent through Cloudflare to the deployed plugin (test event): wrong signature refused with 403, wrong amount ignored, valid success marks the order paid, repeats and a later decline change nothing, and the overlay page moves on to the paid order.

Read in the help centre on 28 November 2026:

- Request hash ("Generating site security hash"): the default field list and its order, blank fields left out, password last, `h` prefix, `sitesecuritytimestamp` in UTC and not in the future, three hours to pay.
- Notification hash ("Response site security"): values in ASCII order of the field names, `notificationreference` and `responsesitesecurity` left out, the same password last, no `h` prefix. Redirects carry the hash too.
- Notifications come from `3.250.209.64/26`.
- Support does not review an integration before go-live; the hotel's account manager handles compliance.

Still open:

- How a repeated field (`ruleidentifier`, `stextraurlnotifyfields`) enters the request hash. The plugin appends every value in the order submitted. Asked of support on 28 November 2026. A wrong guess shows as "Invalid details" on the card page.
- A real signed notification, and one payment confirmed end to end, on the test site and then on the live one.
- The Webservices check against the real service (written from the WooCommerce plugin and the vendor Python library).
- The return page ignores the hash on the redirect and never confirms a payment. If that changes, verify a fixed field list: the hash joins values with no separators.
- The meaning of `settlestatus` 1 (manual settlement), treated here as paid.

## Tests

```bash
pip install pretix==2026.9.3 pytest pytest-django
pip install -e .
pytest
```

`tests/test_gateway.py` needs only Python. `tests/test_views.py` runs the provider and both views against pretix.
