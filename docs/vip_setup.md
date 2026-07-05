# Admin Guide: VIP Paywall & Access Keys

This guide explains how the Freemium paywall is structured and how you can generate, manage, and distribute VIP Access Keys to users who have paid the subscription fee (e.g. via GPay or UPI).

---

## ── HOW THE PAYWALL WORKS ──

The paywall is designed as a secure **Freemium barrier**:
1. **Unregistered/Free Users**:
   - The user gets basic metrics (IPO Price, Issue Size, Date).
   - But the critical **ML Predictions** (AI Score, skip/invest label, expected listing profit, and advanced Smart Tip diagnostics) are locked.
   - The UI shows a lock icon 🔒 and locks metrics behind a paywall banner.
2. **Registered VIP Users**:
   - By entering an activated key, the key is saved in the browser's `localStorage` (`vip_key`).
   - For all subsequent data requests, the frontend appends `?key=YOUR_KEY` to the `/today` endpoint.
   - The API verifies the key against the local SQLite database.
   - If verified, the server responds with full, unredacted neural network predictions.

---

## ── SERVER-SIDE SECURITY ──

To prevent users from simply reading the locked data out of Chrome DevTools or inspect elements, the redaction happens **entirely on the server side** in `app.py` before any data is sent over the network:

```python
is_vip = check_vip_key(key)

if not is_vip and not df.empty:
    df["decision_label"] = "LOCKED"
    df["predicted_probability"] = 0.0
    df["final_decision"] = 0
```

Since the probability score is replaced with `0.0` and labels with `"LOCKED"`, the client never receives the original data.

---

## ── CREATING VIP ACCESS KEYS ──

To generate a new key, run an HTTP request to your web app's admin endpoint.

### Admin Endpoint URL
`GET /add-vip-key?admin_pass={ADMIN_PASS}&key={NEW_KEY}&notes={OPTIONAL_NOTES}`

### Parameters
* `admin_pass` (Required): The password configured on your hosting server as the `ADMIN_PASS` environment variable (defaults to `GPayAdminPass123` if not configured).
* `key` (Required): The secret access key you want to activate. This should be a clean, unique string (e.g., `VIP-3829-XJ`).
* `notes` (Optional): A descriptor to keep track of the key (e.g., "GPay payment verified from John Doe").

### Example Request
If your website is hosted at `https://ipo-predictions.up.railway.app`:

```
https://ipo-predictions.up.railway.app/add-vip-key?admin_pass=GPayAdminPass123&key=VIP-JOHN-55&notes=Paid 299 on 5-July
```

### Server Response
If successful, the API returns a JSON confirming activation:
```json
{
  "status": "success",
  "message": "Access Key 'VIP-JOHN-55' successfully activated!"
}
```

---

## ── CUSTOMIZING PRICE & UPI ID ──

The pricing and payment details displayed to users on the dashboard paywall banner are read from environment variables:

1. **UPI ID**: Set the `UPI_ID` environment variable on your server (e.g., `UPI_ID=john@okaxis`). This will populate the UPI ID directly in the paywall badge.
2. **Pricing Text**: If you want to change the price or subscription length (e.g., ₹199 instead of ₹299), open [templates/index.html](file:///c:/Users/ASAD/Desktop/ipofinal2/ipo-cloud/templates/index.html) and search for the paywall description line:
   ```html
   <div class="paywall-desc">Get instant access to AI Investment Probability Ratings and exact skip/invest decision tags. Send <strong>₹299/month</strong> to our UPI ID, then enter your activated access key!</div>
   ```
   Modify the HTML text directly to reflect your updated prices.
