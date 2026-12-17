# Admin Guide: VIP Paywall & Access Keys

## Turning the paywall on

The paywall is **off by default**. Set on Railway:

* `PAYWALL_ENABLED=true`
* `UPI_ID=yourname@upi` (shown on the banner)
* `ADMIN_PASS=<long random secret>` (needed to create keys; there is no default)

> Before charging users for INVEST/SKIP signals, check whether you need SEBI Research
> Analyst registration.

When enabled, `/today` replaces `decision_label` with `LOCKED` and nulls the probability for
anyone without a valid key, on the server, so the data never reaches the browser.

## Creating a key

Keys are created with a POST and the admin secret in a header (never in the URL, where it
would end up in logs and browser history). Leave `key` out to get a random one. `days` is optional.

```bash
curl -X POST https://your-app.up.railway.app/admin/vip-keys \
  -H "X-Admin-Pass: $ADMIN_PASS" -H "Content-Type: application/json" \
  -d '{"notes": "Paid 299 via UPI on 5-Jan", "days": 30}'
# -> {"status":"success","key":"VIP-3kQ9x...","expires":"in 30 days"}
```

Send the returned key to the user. **Only a SHA-256 hash is stored**, so the key cannot be shown
again; if it's lost, issue a new one.

## Revoking a key

```bash
curl -X DELETE https://your-app.up.railway.app/admin/vip-keys \
  -H "X-Admin-Pass: $ADMIN_PASS" -H "Content-Type: application/json" \
  -d '{"key": "VIP-3kQ9x..."}'
```

## Notes

* Keys that existed before this change (stored in plaintext) are hashed automatically on the
  next server start and keep working.
* The old `GET /add-vip-key?admin_pass=...` route has been removed.
