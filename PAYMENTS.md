# Wallet payments and reseller accounting

Wallet balances, marketplace prices, reseller overrides, and transaction records are denominated in USDT. Existing numeric USD wallet balances and catalog prices are retained 1:1 when displayed as USDT; this does not exchange or move funds. PayPal is charged in USD and credited 1:1 as USDT; M-Pesa and Visa charges are converted from KES using the configured operator-maintained rate.

Deposits are credited only after a provider callback or server-side verification confirms the exact amount, currency, and payment reference. Browser redirects alone never credit funds. Keep provider credentials in the host's environment configuration, not in source control.

For local development, copy `.env.example` to `.env` and add a unique `DANTECH_SECRET_KEY`. The project loads `.env` at startup; `.env` is ignored by Git. For deployment, use the host's secret/environment settings instead.

PayPal and Binance Pay deposits use an owner-only waiting page that checks provider status while the customer waits. On verified success, it shows a confirmation and returns the customer to the wallet. A provider redirect by itself never credits the wallet.

## Shared configuration

| Variable | Purpose |
| --- | --- |
| `DANTECH_PAYMENT_MODE` | `sandbox` (default) or `live` |
| `DANTECH_PUBLIC_URL` | Public HTTPS origin; provider callbacks cannot reach localhost |
| `DANTECH_KES_PER_USDT` | Operator-maintained KES per USDT rate used for M-Pesa and Visa charges; rounded to whole KES |
| `DANTECH_CREDENTIALS_KEY` | Fernet key used to encrypt supplier API credentials and shared tool-account credentials at rest |
| `DANTECH_PLATFORM_OWNER_EMAIL` | Email of the active superuser whose wallet receives platform tool-sale income; required when more than one active superuser exists |

`DANTECH_KES_PER_USD` remains a fallback for existing deployments. Configure the up-to-date KES/USDT rate; the application does not currently fetch FX rates automatically.

Platform sale income from rentals, credit purchases, and activations is credited to the configured superuser's wallet. If this setting is blank, the app continues to use the sole active superuser; if multiple active superusers exist, set this to the intended recipient's email to avoid routing funds ambiguously.

## M-Pesa STK Push and Paybill

Configure:

| Variable | Purpose |
| --- | --- |
| `DANTECH_MPESA_CONSUMER_KEY` | Daraja consumer key |
| `DANTECH_MPESA_CONSUMER_SECRET` | Daraja consumer secret |
| `DANTECH_MPESA_SHORTCODE` | Paybill / business shortcode |
| `DANTECH_MPESA_PASSKEY` | STK Push passkey |
| `DANTECH_MPESA_CALLBACK_TOKEN` | Long random secret used to protect callback URLs |
| `DANTECH_MPESA_API_BASE` | Optional override; defaults to Safaricom sandbox when mode is `sandbox` |

On the first Paybill deposit, the app registers its validation and confirmation callbacks with Daraja. STK Push includes its callback URL in each request. Callback URLs:

* `https://<your-domain>/wallet/webhooks/mpesa/stk/`
* `https://<your-domain>/wallet/webhooks/mpesa/paybill/validate/`
* `https://<your-domain>/wallet/webhooks/mpesa/paybill/`

M-Pesa callback URLs include the configured callback token. Keep it secret and use HTTPS.

For each Paybill deposit, the configured shortcode is shown as the business number, and the app generates a unique account reference shown as the account number. Customers should use the amount and both numbers displayed in the Paybill instructions dialog; the account reference is matched automatically to the customer's pending deposit.

## Visa / card via Flutterwave

Configure `DANTECH_FLUTTERWAVE_SECRET_KEY` with a Flutterwave test secret key and `DANTECH_FLUTTERWAVE_WEBHOOK_SECRET` with the webhook secret hash. In Flutterwave, configure:

`https://<your-domain>/wallet/webhooks/flutterwave/`

Enable the `charge.completed` event. The app verifies the transaction with Flutterwave before crediting the wallet.

## Binance Pay

Configure `DANTECH_BINANCE_PAY_API_KEY` and `DANTECH_BINANCE_PAY_SECRET` with merchant API credentials. Deposits use USDT only. The app creates a Merchant API order, shows the returned QR on an owner-scoped checkout page, and checks the order server-side while that page is open. The webhook remains enabled as a second confirmation path.

Automatic Binance Pay checkout is disabled by default. Set `DANTECH_BINANCE_PAY_MERCHANT_API_ENABLED=true` only when using an eligible Binance Pay merchant account with its Merchant API credentials. A normal Binance account should use the manual Binance Pay recipient instructions and staff-reviewed deposit claims instead.

Configure the Binance Pay payment notification URL as:

`https://<your-domain>/wallet/webhooks/binance/`

The notification signature and order status are verified before crediting. The QR checkout page displays the merchant reference and exact amount; the user cannot set a wallet balance by submitting a transaction ID.

## PayPal

Configure `DANTECH_PAYPAL_CLIENT_ID` and `DANTECH_PAYPAL_CLIENT_SECRET` with sandbox credentials. The app uses PayPal's sandbox API by default. Create a PayPal webhook that subscribes to `PAYMENT.CAPTURE.COMPLETED`, then set its ID as `DANTECH_PAYPAL_WEBHOOK_ID`.

Webhook URL:

`https://<your-domain>/wallet/webhooks/paypal/`

PayPal charges USD and the wallet receives the same numeric amount in USDT. The app verifies webhook signatures and completed orders on the server.

## Manual deposit instructions and review

Staff can use **Payment details** in the admin panel to maintain bank account details, M-Pesa Paybill/Till numbers, a PayPal receiving email, and a Binance Pay recipient ID. These values are shown to signed-in customers as manual payment instructions; do not enter API keys or secrets there.

Customers submit the USDT amount they expect to receive and the provider's transfer reference. Claims remain pending until staff independently confirm the transfer in the receiving account and approve it from **Deposit claims**. Approval credits the wallet once and records a deposit transaction. A customer-entered transaction ID is not proof of payment, and manual transfers do not trigger automatic callbacks.

## Reseller prices and supplier integration

Staff can set rental and credit prices per reseller from **Reseller prices**. An override applies to both the reseller's catalog display and the actual wallet debit; products without an override use the base catalog price. All prices are USDT.

Tool rentals use the saved product duration in hours, days, or months; each month is exactly 30 days. Credit purchases require the email registered with the service provider, and that email is saved with the wallet transaction. This records the requested destination but does not submit a supplier order.

The supplier manager stores supplier records and encrypted API credentials, and products can be mapped to a supplier product code with a recorded supplier cost. Four FlashX offers are listed in the tool catalog at 4, 25, 35, and 50 USDT; their service IDs come from the Perfect Panel v2 reference and are listing metadata only. For FlashX, configure the REST API URL as `https://api.flashxpro.com/api/v1`, save a rotated API key, then use **Test connection** to make read-only requests to the balance and catalog endpoints. PureUnlockerPro uses Dhru Fusion: configure `https://pureunlockerpro.com/distributor-api.html`, your account email as the API username, and your `pup_live_…` API key. Use **Test connection** and **Sync catalog** to fetch account credits and activation plans (12 hours, 3 months, 6 months, and 12 months); customer prices must be set before publishing. These activate a customer's PureUnlockerPro account; they are not tool rentals. Each activation requires the customer's PureUnlockerPro account email, spends upstream credits (1 credit = 1 USD), and returns login details shown only in the order owner's history. Confirmed successes complete automatically; unclear API responses remain open for staff review, and confirmed failures are refunded. A Cloudflare Error 1010 means the API host blocked the server-to-server request; PureUnlockerPro must allow requests to its distributor API from the app's hosting server.

## Deferred payment method and production checks

USDT TRC20 deposits are not enabled. Automatic matching requires a receiving address and a specified chain indexer/API; do not accept unverified transaction IDs as proof of payment.

Test provider sandbox accounts and callback delivery on a public HTTPS deployment first. Confirm the configured FX rate, callback URLs, and merchant account before setting `DANTECH_PAYMENT_MODE=live` and supplying live credentials. The app never stores card numbers or security codes.
