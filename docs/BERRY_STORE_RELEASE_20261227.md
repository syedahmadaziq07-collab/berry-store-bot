# Berry Store release preparation — 27 Dec 2026 (MYT)

**Engineering checkpoint; not an approval to enable payment or inference.**
Base: main 863be5d99de2c551b94cf4ca3a9edf1ec563123e.

## Delivered in this candidate

- Top Up: make the existing checkout migration transactional, create/restrict
  the private schema, and stop on duplicate active **BT top-up** orders.
  Ordinary Browse Shop orders are not deleted, cancelled or altered.
- AI Video: quotation replay must match the original customer/product/ratio/prompt;
  hide private provider/cost fields from the customer view; conservatively round
  estimated fees and net margin, preserving the RM1 estimated minimum. Disabled
  generation cannot reach confirmation of an existing ticket.
- AI Image: replace ephemeral in-memory consent tickets with the
  service-role-only `berry_image_checkout` RPC; no confirm, debit or generation
  in the store. Preview/cancel is private-chat, test-identity only. Unknown
  cancellation outcomes are reported honestly; no prompt is logged in AI stages.
- Gemini Admin: authenticated, metadata-only release readiness panel and
  owner-only Telegram `/releasecheck`. Presence of an exposed RPC/table is
  not proof of its privileges, isolation or transactional correctness.

## Runtime release gates — remain closed

1. Confirm the correct Render service and its Supabase tenant and staging
   environment. Never copy a polling token into another bot service.
2. Restore/use an isolated staging database before testing candidate migrations.
   Test existing wallet/checkout/replay/receipt approval, then inspect ACL/RLS.
   Do not disposition previously disputed orders without bank evidence.
3. Verify exact fal endpoint schema, account entitlement and live pricing;
   establish real FX, all-in overheads, actual billed units and an owner-approved
   limited budget. The currently installed video worker has no live offer builder,
   approved budget or running recovery worker. Image checkout SQL rejects
   confirm by design and requires a verified paid-job integration, not a flag flip.
4. Verify Gemini admin login and tenant-scoped real reads, persist sessions/audit
   appropriately; missing business writes must stay locked until tested.
5. Take a recoverable database backup and obtain owner release approval before
   applying production migrations or enabling any customer money movement.
6. Run controlled end-to-end tests including provider result delivery, ledger
   reconciliation, duplicate confirmation, timeout/no retry and rollback.

No production DB changes, real payments, provider jobs, deployments, merges,
or changes to existing runtime feature flags are included in this checkpoint.

## Local validation

- Full Python discovery: 523 tests run, 0 failures/errors, 12 skipped
  (including database-dependent cases).
- Frontend: TypeScript check, 16 utility tests, and Vite production build passed.
- The isolated tests use fixtures/mocks; they do not verify live credentials,
  actual bank settlement or provider delivery.
