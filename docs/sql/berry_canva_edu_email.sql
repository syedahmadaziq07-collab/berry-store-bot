-- Nullable, additive field; other orders and existing data remain unchanged.
-- Orders are service-role-only and RLS-enabled in Berry production.
ALTER TABLE public.orders ADD COLUMN IF NOT EXISTS canva_edu_email text;
COMMENT ON COLUMN public.orders.canva_edu_email IS 'Customer-provided Canva EDU invitation email; server-only';
NOTIFY pgrst, 'reload schema';
