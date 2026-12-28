# Berry Store — HitPay preparation (not live)

This branch adds an isolated owner-only demo and a sandbox-only payment request adapter.
No customer checkout, wallet, order approval, Supabase migration or production deploy is changed.

## Preview
On a separate test bot only, install requirements and set BERRY_HITPAY_PREVIEW=true.
In a private chat with the configured ADMIN_ID, invoke /hitpay_preview 10.00.
The QR encodes plain demo text; it is not a DuitNow QR and cannot accept money.
Check status and cancel are isolated demo interactions; cancel invalidates the current preview.
The flag defaults to false. No key or account is needed for this preview.

## Sandbox integration (not connected to bot commands)
The adapter prepares a fixed MYR payment via the HitPay sandbox API and validates a modern
signed payment_request.completed webhook against the stored expected sandbox request.
It is deliberately not wired to a public webhook endpoint or wallet; no live host exists.
Run python -m unittest test_hitpay_prepare -v for mock tests.

## Before accepting money
- Obtain merchant approval, expressly covering the product catalog and wallet use.
- Telegram requires Stars for digital goods/services in bots and mini apps; do not use HitPay
  to sell these inside Telegram or to top up credit for that purpose. A genuinely separate
  website can consider HitPay subject to merchant approval.
- Use separate sandbox credentials and an independent HTTPS test endpoint, then verify real
  sandbox response fields, expiry, status query, event signature, failure and cancellation.
- Store pending payment ID/reference/amount/currency/tenant/user/expiry durably; unique
  provider request and payment IDs; reconcile ambiguous creation and late payments.
- Add transactional fulfilment and an outbox only after an explicit, compliant rollout plan.
  A cancellation hides UI; it is not proof that payment failed. Never credit based on a tap.
- Never commit keys; register the specific webhook event in the merchant dashboard and
  use its separate signing salt. No true funds or live endpoint were tested here.

References:
- https://docs.hitpayapp.com/apis/guide/embedded-qr-code-payments/domestic-qr
- https://docs.hitpayapp.com/apis/guide/quickstarts/malaysia
- https://core.telegram.org/bots/payments-stars
