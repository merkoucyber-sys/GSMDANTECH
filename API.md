# GSMDANTECH Reseller API

The version 1 API base URL is configurable by a GSMDANTECH superuser. The
default is:

```text
https://gsmdantech.up.railway.app/api/v1/
```

To change it, open **Admin dashboard → Reseller API → Connection settings** and
enter the HTTPS site origin only, such as `https://api.example.com`. The
`/api/v1/` path is added automatically. The same page can disable API requests;
public documentation remains available while the API is disabled.

All endpoints require a reseller API key. Sign in to GSMDANTECH and open
**Account → Manage API access** to generate or revoke your key. A newly
generated key is shown only once. Keep it on a trusted server; never put it in
browser JavaScript, a mobile app, a public repository, or a URL.

Send the key as a bearer token:

```http
Authorization: Bearer gsmd_your_api_key
```

## Endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/catalog/` | List active offers and prices in USDT |
| `GET` | `/wallet/` | Read your wallet balance in USDT |
| `POST` | `/orders/` | Place an order from your wallet |
| `GET` | `/orders/` | List your latest orders; optional `?limit=1..100` |
| `GET` | `/orders/{order_id}/` | Read one of your orders |

The API only returns data and orders belonging to the authenticated reseller.
Catalog entries include the offer `id`, `name`, `type`, `duration`,
`description`, `price`, `currency`, and `requires_customer_email`.

## Place an order

Send JSON and a unique `Idempotency-Key` for each intended purchase. Reusing
the same key and request returns the existing order without charging or
submitting it again. Reusing that key with different order details returns
`409 idempotency_conflict`.

```http
POST /api/v1/orders/
Authorization: Bearer gsmd_your_api_key
Content-Type: application/json
Idempotency-Key: order-unique-reference-001
```

```json
{
  "offer_id": 12,
  "customer_email": "customer@example.com"
}
```

`customer_email` is required for activations and any offer marked as requiring
the provider email. The authenticated reseller's GSMDANTECH wallet is charged
the published offer price. Supplier orders are submitted using the same
fulfillment, retry, and refund behavior as website checkout. Manual offers are
recorded for staff fulfillment.

A successful request returns `201 Created` with an order `data` object and
`replayed: false`. A repeated idempotent request returns `200 OK` and
`replayed: true`. The response's `status` may be `completed`, `processing`,
`queued`, or `failed`. Completed orders may include the delivered
`credentials` object. Use the order detail endpoint or order list to check
orders that are still processing.

## Errors

Errors use this JSON shape:

```json
{
  "error": {
    "code": "insufficient_wallet_balance",
    "message": "..."
  }
}
```

Common HTTP statuses include `400` for invalid input, `401` for an absent or
invalid key, `402` for insufficient wallet funds, `403` for a non-reseller
account, `404` for an unavailable offer or an order not owned by you, `409`
for an idempotency conflict, `415` when an order body is not JSON, and `503`
when a superuser has temporarily disabled the API.

The API currently supports server-to-server callers. Do not expose bearer keys
to browser-based clients.
