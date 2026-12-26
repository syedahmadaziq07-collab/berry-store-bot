# Berry AI Studio — focused owner pilot

Scope: text-to-image FLUX Schnell, text-to-video MiniMax Turbo 10s 480P, wallet debit/refund, manual QR topup, consent, budget-capped queue and recovery. No Gemini admin work. Customer-mode release candidate is implemented but not enabled.

## Verified staging
- Supabase `berry-ai-staging`: shared media upgrade and topup uniqueness migration applied after owner approval.
- `verify_ai_studio_staging_rollback.sql` passed for topup idempotency, wallet exactness, image and video job transitions, bound response, duplicate claim, ownership and cancellation. Test rows rolled back; zero synthetic test orders remain.
- Two fal account smoke jobs succeeded: FLUX 1024x1024 and MiniMax 10s 480P silent. Estimated combined provider cost USD 0.253; real invoice not reconciled. No Telegram API delivery was tested through these connector jobs.
- Local Python tests passed (535, 17 skipped including optional PostgreSQL tests). Focused branch CI validates new runtime.

## Enable only the isolated pilot
A runtime host must be configured with:
- `BERRY_STUDIO_PILOT_ENABLED=true`
- `BERRY_STUDIO_STAGING_URL=https://cirsdvkfkvypprnmyykk.supabase.co`
- `BERRY_STUDIO_STAGING_SERVICE_KEY` (secret, set directly on Render, never share in chat)
- `BERRY_STUDIO_STAGING_TENANT_ID` (approved synthetic tenant)
- `BERRY_STUDIO_STAGING_BUDGET_ID` (approved owner allowance, <= remaining approved account spend)
- Valid `ADMIN_ID`, `BOT_TOKEN`, `FAL_KEY`, reviewed FX buffer and operational/payment fee values, working PTB JobQueue.

The pilot uses only a staging wallet, never the main bot ledger. It is private owner-only, and stays disabled if any of the settings or the job queue are missing. A dedicated staging Telegram bot is preferred to avoid production polling conflicts. The current account smoke runs did not verify the Render runtime credential, FX, provider submission header, Telegram delivery, or the customer storefront.

Do not enable customer checkout before end-to-end pilot, actual billing reconciliation, production schema compatibility/backup and explicit owner release. Existing live store payment and generation gates stay unchanged.

## Customer release candidate (still disabled by default)
Production is missing lifecycle tables and RPCs. The additive release order, after explicit approval and backup/compatibility review, is:
1. Apply `docs/sql/berry_ai_studio_lifecycle_bootstrap.sql` (schema only, no copied data).
2. Apply `docs/sql/berry_ai_studio_job_upgrade.sql` and verify production schema/privileges. Preserve existing wallet and order rows.
3. Create an explicitly approved, tenant-scoped customer budget in `berry_private.ai_studio_customer_budgets` with amount in MYR cents, max generations, expiration and enabled status. Do not reuse the owner test budget. The cap is cumulative, not automatically renewed.
4. After the isolated Telegram pilot succeeds, set `BERRY_STUDIO_CUSTOMERS_ENABLED=true`, `BERRY_STUDIO_CUSTOMER_BUDGET_ID=<approved UUID>`, `BERRY_STUDIO_PILOT_ENABLED=false`, and enable customer QR checkout with `BERRY_TOPUP_CHECKOUT_ENABLED=true` and `BERRY_TOPUP_ADMIN_ONLY=false`. Use the existing production URL, tenant, key, FAL key, and bot token. These mode flags are mutually exclusive.
5. Verify real customer private-chat flow, receipt approval, accurate debit, one provider submission, delivery and refund. Disabling the budget prevents new submissions without erasing queued jobs. Retain recovery until queued and succeeded jobs finish. Do not restart or refund unknown external states automatically.

Staging customer SQL test `verify_ai_studio_customer_rollback.sql` passed under actual PostgreSQL `service_role`: separate image/video identities, single active job per user, budget exhaustion, refund, idempotent submit, and privilege boundary. The tests are synthetic and rolled back. Runtime unit tests cover customer identity, price, recovery and delivery. Real Telegram delivery from Render, runtime API keys/FX calls, and live QR payment still require an authorized owner pilot and production rollout; no production migration or deploy is implied by this change.

## Optional direct production owner pilot
If the store owner explicitly chooses production instead of staging, deploy with
`BERRY_STUDIO_PILOT_ENABLED=false`, `BERRY_STUDIO_CUSTOMERS_ENABLED=true`,
`BERRY_STUDIO_PRODUCTION_OWNER_ONLY=true`, and a **separate, owner-bound**
customer-budget row (set `allowed_user_id` to the confirmed owner Telegram ID).
This uses the real wallet and approved production provider credential; owner
must confirm the actual quote. No synthetic credit is added to production.
The normal customer's main menu does not expose Studio and direct callbacks
are denied by runtime and budget authorization. After the pilot succeeds,
switch to the separately approved customer budget and set owner-only false.


Customer launch performs an authenticated, read-only runtime check of both exact
fal model prices, FX freshness, real wallet connectivity and current cap.
No provider generation is submitted by the probe. The Studio shows only modes
whose conservative cost fits the remaining budget; Top Up is blocked if no
mode is available. Production readiness is not an end-to-end generation receipt.

If Frankfurter cannot supply a fresh USD/MYR reference, the Studio can read the
official ECB daily XML cross rate. An optional dated verified ECB snapshot
(`BERRY_AI_FX_ECB_SNAPSHOT=YYYY-MM-DD,USD-per-EUR,MYR-per-EUR`) is used only
if both live reference feeds fail and the published date remains within the
existing four-day freshness limit. It is a planning reference, not a settlement
quote; the configured FX buffer and cost floor still apply.
