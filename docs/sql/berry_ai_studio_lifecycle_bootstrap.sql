-- Bootstrap lifecycle tables and service-role-only routines from verified staging schema.
-- No customer records, budget grants or live enablement are included.
BEGIN;
CREATE SCHEMA IF NOT EXISTS berry_private;
GRANT USAGE ON SCHEMA berry_private TO service_role;
CREATE TABLE IF NOT EXISTS berry_private.ai_video_test_budgets (
  tenant_id uuid NOT NULL,
  budget_id uuid NOT NULL,
  test_user_id bigint NOT NULL,
  max_cost_cents bigint NOT NULL,
  max_generations integer NOT NULL,
  reserved_cost_cents bigint DEFAULT 0 NOT NULL,
  reserved_generations integer DEFAULT 0 NOT NULL,
  expires_at timestamp with time zone NOT NULL,
  CONSTRAINT ai_video_test_budgets_check CHECK (((reserved_cost_cents <= max_cost_cents) AND (reserved_generations <= max_generations))),
  CONSTRAINT ai_video_test_budgets_max_cost_cents_check CHECK (((max_cost_cents >= 1) AND (max_cost_cents <= 500))),
  CONSTRAINT ai_video_test_budgets_max_generations_check CHECK (((max_generations >= 1) AND (max_generations <= 5))),
  CONSTRAINT ai_video_test_budgets_pkey PRIMARY KEY (tenant_id, budget_id),
  CONSTRAINT ai_video_test_budgets_reserved_cost_cents_check CHECK ((reserved_cost_cents >= 0)),
  CONSTRAINT ai_video_test_budgets_reserved_generations_check CHECK ((reserved_generations >= 0)),
  CONSTRAINT ai_video_test_budgets_tenant_id_fkey FOREIGN KEY (tenant_id) REFERENCES public.tenants(id),
  CONSTRAINT ai_video_test_budgets_test_user_id_check CHECK ((test_user_id > 0))
);
ALTER TABLE berry_private.ai_video_test_budgets ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON berry_private.ai_video_test_budgets FROM PUBLIC,anon,authenticated,service_role;
GRANT SELECT ON berry_private.ai_video_test_budgets TO service_role;
CREATE TABLE IF NOT EXISTS berry_private.ai_video_jobs (
  tenant_id uuid NOT NULL,
  job_id uuid NOT NULL,
  user_id bigint NOT NULL,
  request_hash text NOT NULL,
  arguments jsonb NOT NULL,
  quote jsonb NOT NULL,
  debit_cents bigint NOT NULL,
  state text NOT NULL,
  budget_id uuid,
  budget_reserved_cents bigint,
  provider_request_id text,
  queue_status_url text,
  queue_result_url text,
  result_url text,
  delivery_id text,
  created_at timestamp with time zone DEFAULT now() NOT NULL,
  updated_at timestamp with time zone DEFAULT now() NOT NULL,
  submission_tags jsonb,
  last_recovery_scan_at timestamp with time zone,
  CONSTRAINT ai_video_jobs_arguments_check CHECK ((jsonb_typeof(arguments) = 'object'::text)),
  CONSTRAINT ai_video_jobs_debit_cents_check CHECK ((debit_cents > 0)),
  CONSTRAINT ai_video_jobs_pkey PRIMARY KEY (tenant_id, job_id),
  CONSTRAINT ai_video_jobs_quote_check CHECK ((jsonb_typeof(quote) = 'object'::text)),
  CONSTRAINT ai_video_jobs_request_hash_check CHECK ((request_hash ~ '^[0-9a-f]{64}$'::text)),
  CONSTRAINT ai_video_jobs_state_check CHECK ((state = ANY (ARRAY['reserved'::text, 'submitting'::text, 'submission_unknown'::text, 'queued'::text, 'succeeded'::text, 'delivering'::text, 'delivery_unknown'::text, 'delivered'::text, 'refunded'::text]))),
  CONSTRAINT ai_video_jobs_submission_tags_check CHECK (((submission_tags IS NULL) OR (jsonb_typeof(submission_tags) = 'object'::text))),
  CONSTRAINT ai_video_jobs_tenant_id_user_id_fkey FOREIGN KEY (tenant_id, user_id) REFERENCES public.ai_wallets(tenant_id, user_id)
);
ALTER TABLE berry_private.ai_video_jobs ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON berry_private.ai_video_jobs FROM PUBLIC,anon,authenticated,service_role;
GRANT SELECT,INSERT,UPDATE ON berry_private.ai_video_jobs TO service_role;
CREATE TABLE IF NOT EXISTS berry_private.ai_video_job_events (
  id bigint GENERATED ALWAYS AS IDENTITY NOT NULL,
  tenant_id uuid NOT NULL,
  job_id uuid NOT NULL,
  action text NOT NULL,
  state text NOT NULL,
  evidence jsonb DEFAULT '{}'::jsonb NOT NULL,
  created_at timestamp with time zone DEFAULT now() NOT NULL,
  CONSTRAINT ai_video_job_events_pkey PRIMARY KEY (id),
  CONSTRAINT ai_video_job_events_tenant_id_job_id_fkey FOREIGN KEY (tenant_id, job_id) REFERENCES berry_private.ai_video_jobs(tenant_id, job_id)
);
ALTER TABLE berry_private.ai_video_job_events ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON berry_private.ai_video_job_events FROM PUBLIC,anon,authenticated,service_role;
GRANT SELECT,INSERT ON berry_private.ai_video_job_events TO service_role;
CREATE TABLE IF NOT EXISTS berry_private.ai_video_tickets (
  tenant_id uuid NOT NULL,
  ticket_id uuid NOT NULL,
  user_id bigint NOT NULL,
  payload jsonb NOT NULL,
  expires_at timestamp with time zone NOT NULL,
  state text DEFAULT 'pending'::text NOT NULL,
  created_at timestamp with time zone DEFAULT now() NOT NULL,
  CONSTRAINT ai_video_tickets_pkey PRIMARY KEY (tenant_id, ticket_id),
  CONSTRAINT ai_video_tickets_state_check CHECK ((state = ANY (ARRAY['pending'::text, 'confirmed'::text, 'cancelled'::text]))),
  CONSTRAINT ai_video_tickets_tenant_id_fkey FOREIGN KEY (tenant_id) REFERENCES public.tenants(id),
  CONSTRAINT ai_video_tickets_user_id_check CHECK ((user_id > 0))
);
ALTER TABLE berry_private.ai_video_tickets ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON berry_private.ai_video_tickets FROM PUBLIC,anon,authenticated,service_role;
GRANT SELECT,INSERT,UPDATE ON berry_private.ai_video_tickets TO service_role;
CREATE TABLE IF NOT EXISTS berry_private.ai_video_reconciliation_cases (
  tenant_id uuid NOT NULL,
  case_id uuid NOT NULL,
  job_id uuid NOT NULL,
  action text NOT NULL,
  evidence jsonb NOT NULL,
  result jsonb NOT NULL,
  created_at timestamp with time zone DEFAULT now() NOT NULL,
  CONSTRAINT ai_video_reconciliation_cases_action_check CHECK ((action = ANY (ARRAY['hold'::text, 'bind_request'::text, 'confirm_delivery'::text]))),
  CONSTRAINT ai_video_reconciliation_cases_pkey PRIMARY KEY (tenant_id, case_id),
  CONSTRAINT ai_video_reconciliation_cases_tenant_id_job_id_fkey FOREIGN KEY (tenant_id, job_id) REFERENCES berry_private.ai_video_jobs(tenant_id, job_id)
);
ALTER TABLE berry_private.ai_video_reconciliation_cases ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON berry_private.ai_video_reconciliation_cases FROM PUBLIC,anon,authenticated,service_role;
GRANT SELECT,INSERT ON berry_private.ai_video_reconciliation_cases TO service_role;
GRANT UPDATE (reserved_cost_cents,reserved_generations) ON berry_private.ai_video_test_budgets TO service_role;
GRANT USAGE, SELECT ON SEQUENCE berry_private.ai_video_job_events_id_seq TO service_role;
CREATE INDEX IF NOT EXISTS ai_video_jobs_recovery_idx ON berry_private.ai_video_jobs USING btree (tenant_id, state, updated_at);
CREATE UNIQUE INDEX IF NOT EXISTS ai_video_jobs_provider_request_idx ON berry_private.ai_video_jobs USING btree (tenant_id, provider_request_id) WHERE (provider_request_id IS NOT NULL);
CREATE OR REPLACE FUNCTION public.berry_video_checkout(p_tenant uuid, p_user bigint, p_ticket uuid, p_action text, p_payload jsonb DEFAULT '{}'::jsonb)
 RETURNS jsonb
 LANGUAGE plpgsql
 SET search_path TO ''
AS $function$
DECLARE t berry_private.ai_video_tickets%ROWTYPE; j jsonb; e timestamptz;
BEGIN
 IF current_user NOT IN ('service_role','postgres') OR
 coalesce(current_setting('request.jwt.claims',true),'{}')::jsonb->>'role' IS DISTINCT FROM 'service_role' THEN
  RAISE EXCEPTION 'server role required' USING ERRCODE='42501'; END IF;
 IF p_tenant IS NULL OR p_user IS NULL OR p_user<=0 OR p_ticket IS NULL
 OR p_action IS NULL OR p_action NOT IN ('prepare','get','confirm','cancel') THEN RAISE EXCEPTION 'invalid checkout'; END IF;
 PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended('berry-video-ticket:'||p_tenant::text||':'||p_ticket::text,0));
 SELECT * INTO t FROM berry_private.ai_video_tickets WHERE tenant_id=p_tenant AND ticket_id=p_ticket FOR UPDATE;
 IF t.ticket_id IS NOT NULL AND t.user_id<>p_user THEN RAISE EXCEPTION 'ticket owner mismatch'; END IF;
 IF p_action='prepare' THEN
  IF p_payload->>'user_id' IS DISTINCT FROM p_user::text OR jsonb_typeof(p_payload->'arguments') IS DISTINCT FROM 'object'
   OR jsonb_typeof(p_payload->'quote') IS DISTINCT FROM 'object' OR p_payload->>'request_hash' IS NULL
   OR p_payload->>'request_hash' !~ '^[0-9a-f]{64}$' THEN RAISE EXCEPTION 'invalid ticket payload'; END IF;
  IF t.ticket_id IS NOT NULL THEN
   IF t.payload-'expires_at' <> p_payload-'expires_at' THEN RAISE EXCEPTION 'ticket replay conflict'; END IF;
  ELSE
   e:=(p_payload->>'expires_at')::timestamptz;
   IF e IS NULL OR e<=now() OR e>now()+interval '15 minutes' THEN RAISE EXCEPTION 'invalid quote expiry'; END IF;
   INSERT INTO berry_private.ai_video_tickets(tenant_id,ticket_id,user_id,payload,expires_at)
    VALUES(p_tenant,p_ticket,p_user,p_payload,e) RETURNING * INTO t;
  END IF;
 ELSIF t.ticket_id IS NULL THEN RAISE EXCEPTION 'unknown ticket';
 ELSIF p_action='confirm' THEN
  IF t.state='cancelled' THEN RAISE EXCEPTION 'ticket cancelled'; END IF;
  IF t.state='pending' THEN
   IF t.expires_at<=now() THEN RAISE EXCEPTION 'quote expired'; END IF;
   j:=public.berry_video_job(p_tenant,p_ticket,'reserve',t.payload);
   UPDATE berry_private.ai_video_tickets SET state='confirmed' WHERE tenant_id=p_tenant AND ticket_id=p_ticket;
   t.state:='confirmed';
  ELSE j:=public.berry_video_job(p_tenant,p_ticket,'get'); END IF;
 ELSIF p_action='cancel' THEN
  IF t.state='confirmed' THEN
   j:=public.berry_video_job(p_tenant,p_ticket,'get');
   IF j->>'state'='reserved' THEN
    j:=public.berry_video_job(p_tenant,p_ticket,'refund_before_submit');
    UPDATE berry_private.ai_video_tickets SET state='cancelled' WHERE tenant_id=p_tenant AND ticket_id=p_ticket;
    t.state:='cancelled';
   END IF;
  ELSE
   UPDATE berry_private.ai_video_tickets SET state='cancelled' WHERE tenant_id=p_tenant AND ticket_id=p_ticket;
   t.state:='cancelled';
  END IF;
 END IF;
 RETURN jsonb_build_object('ticket_id',t.ticket_id,'user_id',t.user_id,'state',t.state,'payload',t.payload,'job',j);
END $function$
;
REVOKE ALL ON FUNCTION public.berry_video_checkout(uuid,bigint,uuid,text,jsonb) FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION public.berry_video_checkout(uuid,bigint,uuid,text,jsonb) TO service_role;
CREATE OR REPLACE FUNCTION public.berry_video_reconcile(p_tenant uuid, p_job uuid, p_case uuid, p_action text, p_evidence jsonb)
 RETURNS jsonb
 LANGUAGE plpgsql
 SET search_path TO ''
AS $function$
DECLARE j berry_private.ai_video_jobs%ROWTYPE; c berry_private.ai_video_reconciliation_cases%ROWTYPE;
 r jsonb; v text; seen timestamptz;
BEGIN
 IF current_user NOT IN ('service_role','postgres') OR
 coalesce(current_setting('request.jwt.claims',true),'{}')::jsonb->>'role' IS DISTINCT FROM 'service_role' THEN
  RAISE EXCEPTION 'server role required' USING ERRCODE='42501'; END IF;
 IF p_tenant IS NULL OR p_job IS NULL OR p_case IS NULL OR p_action IS NULL
 OR p_action NOT IN ('hold','bind_request','confirm_delivery') OR p_evidence IS NULL
 OR jsonb_typeof(p_evidence)<>'object' THEN RAISE EXCEPTION 'invalid reconciliation'; END IF;
 IF EXISTS(SELECT 1 FROM jsonb_object_keys(p_evidence) k WHERE k NOT IN
 ('operator_ref','evidence_ref','evidence_sha256','request_hash','provider_model_id','provider_request_id',
 'correlation_tags','delivery_id','recipient_id','result_sha256','reason_code','observed_at','expected_state'))
 THEN RAISE EXCEPTION 'unexpected evidence fields'; END IF;
 IF coalesce(p_evidence->>'operator_ref','') !~ '^[A-Za-z0-9_.:-]{1,128}$'
 OR coalesce(p_evidence->>'evidence_sha256','') !~ '^[0-9a-f]{64}$'
 OR coalesce(p_evidence->>'evidence_ref','') !~ '^(fal-account-export|telegram-receipt|operator-hold):[A-Za-z0-9_./-]{1,200}$'
 OR coalesce(p_evidence->>'reason_code','') !~ '^[a-z_]{1,64}$' THEN RAISE EXCEPTION 'reviewed evidence required'; END IF;
 PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended('berry-video-job:'||p_tenant::text||':'||p_job::text,0));
 SELECT * INTO j FROM berry_private.ai_video_jobs WHERE tenant_id=p_tenant AND job_id=p_job FOR UPDATE;
 IF j.job_id IS NULL THEN RAISE EXCEPTION 'unknown job'; END IF;
 SELECT * INTO c FROM berry_private.ai_video_reconciliation_cases WHERE tenant_id=p_tenant AND case_id=p_case;
 IF FOUND THEN
  IF c.job_id<>p_job OR c.action<>p_action OR c.evidence<>p_evidence THEN RAISE EXCEPTION 'reconciliation replay conflict'; END IF;
  RETURN c.result;
 END IF;
 seen:=(p_evidence->>'observed_at')::timestamptz;
 IF seen IS NULL OR seen>now()+interval '1 minute' OR seen<now()-interval '15 minutes'
 OR p_evidence->>'expected_state' IS DISTINCT FROM j.state
 OR p_evidence->>'request_hash' IS DISTINCT FROM j.request_hash THEN RAISE EXCEPTION 'stale or mismatched evidence'; END IF;
 IF p_action='hold' THEN
  IF j.state NOT IN ('submitting','submission_unknown','delivering','delivery_unknown') THEN RAISE EXCEPTION 'job is not ambiguous'; END IF;
 ELSIF p_action='bind_request' THEN
  IF j.state NOT IN ('submitting','submission_unknown') OR j.provider_request_id IS NOT NULL
  OR j.submission_tags IS NULL OR p_evidence->'correlation_tags' IS DISTINCT FROM j.submission_tags
  OR p_evidence->>'provider_model_id' IS DISTINCT FROM j.quote->>'provider_model_id'
  OR p_evidence->>'evidence_ref' NOT LIKE 'fal-account-export:%'
  OR coalesce(p_evidence->>'provider_request_id','') !~ '^[A-Za-z0-9_-]+$'
  OR char_length(p_evidence->>'provider_request_id') NOT BETWEEN 1 AND 256
  THEN RAISE EXCEPTION 'verified correlated provider receipt required'; END IF;
  v:=p_evidence->>'provider_request_id'; j.provider_request_id:=v;
  j.queue_result_url:='https://queue.fal.run/'||split_part(j.quote->>'provider_model_id','/',1)||'/'||split_part(j.quote->>'provider_model_id','/',2)||'/requests/'||v;
  j.queue_status_url:=j.queue_result_url||'/status'; j.state:='queued';
 ELSIF p_action='confirm_delivery' THEN
  IF j.state NOT IN ('delivering','delivery_unknown') OR j.result_url IS NULL
  OR p_evidence->>'evidence_ref' NOT LIKE 'telegram-receipt:%'
  OR p_evidence->>'recipient_id' IS DISTINCT FROM j.user_id::text
  OR coalesce(p_evidence->>'delivery_id','') !~ '^[0-9]{1,30}$'
  OR p_evidence->>'result_sha256' IS DISTINCT FROM pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(j.result_url,'UTF8')),'hex')
  THEN RAISE EXCEPTION 'verified Telegram delivery receipt required'; END IF;
  j.delivery_id:=p_evidence->>'delivery_id'; j.state:='delivered';
 END IF;
 UPDATE berry_private.ai_video_jobs SET state=j.state,provider_request_id=j.provider_request_id,
 queue_status_url=j.queue_status_url,queue_result_url=j.queue_result_url,delivery_id=j.delivery_id,updated_at=now()
 WHERE tenant_id=p_tenant AND job_id=p_job;
 r:=jsonb_build_object('case_id',p_case,'job_id',p_job,'state',j.state,'action',p_action);
 INSERT INTO berry_private.ai_video_reconciliation_cases(tenant_id,case_id,job_id,action,evidence,result)
 VALUES(p_tenant,p_case,p_job,p_action,p_evidence,r);
 INSERT INTO berry_private.ai_video_job_events(tenant_id,job_id,action,state,evidence)
 VALUES(p_tenant,p_job,'reconcile_'||p_action,j.state,jsonb_build_object('case_id',p_case,
 'operator_ref',p_evidence->>'operator_ref','evidence_sha256',p_evidence->>'evidence_sha256','reason_code',p_evidence->>'reason_code'));
 RETURN r;
END $function$
;
REVOKE ALL ON FUNCTION public.berry_video_reconcile(uuid,uuid,uuid,text,jsonb) FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION public.berry_video_reconcile(uuid,uuid,uuid,text,jsonb) TO service_role;
CREATE OR REPLACE FUNCTION public.berry_video_recoverable_jobs(p_tenant uuid, p_limit integer DEFAULT 20)
 RETURNS jsonb
 LANGUAGE plpgsql
 SET search_path TO ''
AS $function$
DECLARE result jsonb;
BEGIN
 IF current_user NOT IN ('service_role','postgres') OR
  coalesce(current_setting('request.jwt.claims',true),'{}')::jsonb->>'role' IS DISTINCT FROM 'service_role' THEN
  RAISE EXCEPTION 'server role required' USING ERRCODE='42501'; END IF;
 IF p_tenant IS NULL OR p_limit IS NULL OR p_limit NOT BETWEEN 1 AND 20 THEN
  RAISE EXCEPTION 'invalid recovery scope'; END IF;
 -- Rotate examined candidates even if cost/identity gates hold them. Scan is not a submit claim.
 WITH candidates AS (
  SELECT tenant_id,job_id FROM berry_private.ai_video_jobs
  WHERE tenant_id=p_tenant AND state IN ('reserved','queued','succeeded')
  ORDER BY last_recovery_scan_at ASC NULLS FIRST,updated_at,job_id
  LIMIT p_limit FOR UPDATE SKIP LOCKED
 ), scanned AS (
  UPDATE berry_private.ai_video_jobs j SET last_recovery_scan_at=clock_timestamp()
  FROM candidates c WHERE j.tenant_id=c.tenant_id AND j.job_id=c.job_id
  RETURNING j.job_id,j.state,j.arguments
 ) SELECT coalesce(jsonb_agg(jsonb_build_object('job_id',job_id,'state',state,'arguments',arguments)),'[]'::jsonb)
 INTO result FROM scanned;
 RETURN result;
END $function$
;
REVOKE ALL ON FUNCTION public.berry_video_recoverable_jobs(uuid,integer) FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION public.berry_video_recoverable_jobs(uuid,integer) TO service_role;
COMMIT;
