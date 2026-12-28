-- DRAFT ONLY. Do not apply to production before review.
-- Sandbox links to order IDs through request_key; never mutate production orders.
begin;
create table public.berry_hitpay_sandbox_payments (
 tenant_id uuid not null,
 request_key text not null check (length(request_key) between 1 and 180),
 reference text primary key check (reference ~ '^BERRY-SANDBOX-[0-9a-f]{32}$'),
 scenario text not null check (scenario in ('product','wallet','turnitin')),
 amount numeric(12,2) not null check (amount between 0.01 and 1000.00),
 state text not null check (state in ('creating','unknown','pending','completed')),
 provider_request_id text unique,
 provider_payment_id text unique,
 qr_payload text,
 created_at timestamptz not null default now(),
 completed_at timestamptz,
 unique(tenant_id,request_key),
 check(state not in ('pending','completed') or (provider_request_id is not null and qr_payload is not null)),
 check(state <> 'completed' or (provider_payment_id is not null and completed_at is not null))
);
alter table public.berry_hitpay_sandbox_payments enable row level security;
revoke all on table public.berry_hitpay_sandbox_payments from public,anon,authenticated;
grant select,insert,update on table public.berry_hitpay_sandbox_payments to service_role;
commit;
