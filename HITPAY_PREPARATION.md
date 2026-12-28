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


## Production backend staged on 29 December (NOT ACTIVE)
The production adapter in hitpay_live.py uses the real HitPay endpoint
https://api.hit-pay.com/v1/payment-requests, not the sandbox endpoint. It validates
a dynamic MYR QR, CRC and exact amount, and signs no outbound payments itself.
It renders a real fixed-amount card, verifies the provider completion webhook,
and atomically marks an independent order's dedicated ledger row completed.
It does not deliver goods, credit a wallet, or mutate Telegram orders.

Files:
- hitpay_live.py: live API, QR display, HMAC webhook, tenant-scoped durable ledger.
- HITPAY_LIVE_SCHEMA_DRAFT.sql: explicit draft, NOT applied; service-role-only RLS
  and uniqueness on order/provider request/provider payment IDs. No existing
  table changes. Review and test against a disposable database before rollout.
- test_hitpay_live.py: mock provider and database integration tests.
- bot.py: disabled webhook registration; no Telegram customer buttons changed.

Keep these flags unset or false for January's ordinary deployment.
Credentials alone are insufficient to enable live calls:
- BERRY_HITPAY_LIVE_ENABLED=false
- BERRY_HITPAY_LIVE_CHANNEL=approved_independent_store (only after actual approval)
- BERRY_HITPAY_LIVE_API_KEY=<live business API key>
- BERRY_HITPAY_LIVE_WEBHOOK_SALT=<live endpoint-specific salt>

Separate approved sales channel required. For an independent storefront, obtain
merchant/catalog approval, implement authenticated server-side price source and
fulfillment, apply reviewed ledger schema, register HTTPS endpoint
/webhooks/hitpay/live using payment_request.completed, verify sandbox and actual
merchant response fields with a controlled test, and explicitly approve the
live launch. Do not connect the Telegram digital-product, wallet or Turnitin
checkout to this adapter; Telegram requires Stars for digital goods/services.
Live creation accepts only independent WEB-* orders from trusted server code;
no public route to create requests and no existing checkout connection were
added. An ambiguous provider POST needs merchant reconciliation; no automatic
retry or payment based on a tap. Handle cancellation/refunds/late payments in
the future approved fulfillment implementation.

All 26 mock tests passed locally (no live funds, API request or database changes).
The SQL draft has not been executed against Postgres. No Render deployment,
no environment changes, no merchant account registration.


## Linked checkout and database draft — queued, disabled
The shared checkout chooser can show an owner-only **sandbox** option for
real pending order IDs (ORD / BT / TT) only if sandbox is explicitly enabled
and BERRY_HITPAY_SANDBOX_ORDER_TEST=true. Customer menu is unchanged.
Use on a separate staging bot with test orders only:
- BERRY_HITPAY_SANDBOX_DB_BACKEND=supabase
- BERRY_HITPAY_SANDBOX_ORDER_TEST=true
- Existing Supabase staging URL, service-role key, and tenant ID.
- Review/apply HITPAY_SANDBOX_CHECKOUT_SCHEMA_DRAFT.sql only to staging.
- Owner command /hitpay_sandbox_order <ORDER_ID> or the owner sandbox button.

The code reads tenant-scoped orders and verifies exact owner, pending status,
no receipt, authoritative DB amount, top-up plan price and actual Turnitin
pending_payment state. The sandbox request key binds each test to the order
and user; uniqueness and compare-and-set prevent duplicate completion.
No order approval RPC, stock, receipt, wallet or Turnitin data is changed.
The live backend/ledger remains separate for an approved independent channel.
There is no live digital checkout/fulfillment integration; Telegram Stars
remain required for digital products and services inside Telegram.
The two SQL drafts are not applied and not integration-tested against Postgres.
Eight additional mock binding/ledger tests passed. No deployment.
