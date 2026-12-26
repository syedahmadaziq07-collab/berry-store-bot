# Berry AI Studio — focused owner pilot

Scope: text-to-image FLUX Schnell, text-to-video MiniMax Turbo 10s 480P, wallet debit/refund, manual QR topup, consent, budget-capped queue and recovery. No Gemini admin work. No customer rollout yet.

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
