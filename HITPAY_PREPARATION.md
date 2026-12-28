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


## Queued for the first January 2027 deployment (not deployed)
This draft adds a separate owner-only HitPay sandbox harness. Normal customer
checkout and manual QR are not changed. The sandbox endpoint and commands are
not registered unless the explicit sandbox flag is true. The adapter has no
live URL and rejects live mode. No live credentials should be supplied.

For an isolated test bot and durable staging database (a persistent disk, not
Render ephemeral storage), configure secrets in the hosting dashboard:
- BERRY_HITPAY_SANDBOX_ENABLED=true
- BERRY_HITPAY_MODE=sandbox
- BERRY_HITPAY_SANDBOX_API_KEY=<sandbox business API key>
- BERRY_HITPAY_SANDBOX_WEBHOOK_SALT=<sandbox endpoint-specific salt>
- BERRY_HITPAY_SANDBOX_DB_PATH=<absolute path on persistent staging storage>

Register the sandbox HTTPS endpoint /webhooks/hitpay/sandbox in the **sandbox**
HitPay dashboard. Subscribe to payment_request.completed; use the endpoint's
salt (not the legacy API-key salt). Do not use a production webhook.

Owner commands, on the isolated test bot:
- /hitpay_sandbox product 10.00
- /hitpay_sandbox wallet 10.00
- /hitpay_sandbox turnitin 10.00
- /hitpay_sandbox_status BERRY-SANDBOX-<reference>

The three scenarios share the same sandbox ledger and QR/PAID template.
A signed completion updates only this isolated test ledger. It must match the
stored provider request, exact MYR amount, reference and successful DuitNow
payment; duplicate provider payment IDs cannot be assigned to another request.
An uncertain POST is not retried for the same reservation. Check the provider
sandbox dashboard to reconcile, and never infer payment from a scan or tap.
No production DB migration, wallet write, stock delivery or Turnitin upload.

Local tests: python -m unittest test_hitpay_prepare test_hitpay_staged -v
The mock tests do not prove real merchant or sandbox account acceptance.

### Release gates
- Keep the draft unmerged until the next approved deployment; no Render action
  before 1 Jan 2027. Rebase/check other queued changes before merging.
- Keep all sandbox flags off in production by default.
- Test live sandbox credentials only with the isolated test bot and persistent
  storage. Obtain HitPay approval for the actual business/catalog and payment
  usage; obtain confirmation of the legitimate compliant sales channel.
- Digital goods and services inside Telegram require Telegram Stars (XTR),
  including top-ups used for those goods/services. Do not connect HitPay
  payment completion to digital fulfillment in Telegram. If the merchant
  operates a genuinely separate, permitted sales channel, a live HitPay
  integration needs a separate review, durable transaction/fulfillment
  implementation, reconciliation, and explicit launch approval.
