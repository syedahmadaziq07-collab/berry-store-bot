-- DRAFT ONLY: do not apply until separate approved live rollout.
-- Dedicated ledger; existing Telegram orders, wallet, and Turnitin are untouched.
begin;
create table public.berry_hitpay_live_payments (
    tenant_id uuid not null,
    external_order_id text not null check (external_order_id ~ '^WEB-[A-Za-z0-9_-]{8,80}$'),
    reference text primary key check (reference ~ '^BERRY-LIVE-[0-9a-f]{32}$'),
    amount numeric(12,2) not null check (amount >= 0.01 and amount <= 1000000.00),
    state text not null check (state in ('creating','unknown','pending','completed')),
    provider_request_id text unique,
    provider_payment_id text unique,
    qr_payload text,
    expires_at timestamptz,
    created_at timestamptz not null default now(),
    completed_at timestamptz,
    unique (tenant_id, external_order_id),
    check (state not in ('pending','completed') or
        (provider_request_id is not null and qr_payload is not null)),
    check (state <> 'completed' or (provider_payment_id is not null and completed_at is not null))
);
alter table public.berry_hitpay_live_payments enable row level security;
revoke all on table public.berry_hitpay_live_payments from public, anon, authenticated;
grant select, insert, update on table public.berry_hitpay_live_payments to service_role;
commit;
