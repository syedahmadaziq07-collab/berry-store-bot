-- STAGING ONLY; no live provider requests, no real payments; transaction rolls back.
BEGIN;
SELECT set_config('request.jwt.claims','{"role":"service_role"}',true);
SELECT set_config('request.jwt.claim.role','service_role',true);
SELECT set_config('berry.test_tenant',gen_random_uuid()::text,true);
SELECT set_config('berry.test_budget',gen_random_uuid()::text,true);
DO $$
DECLARE t uuid:=current_setting('berry.test_tenant')::uuid; b uuid:=current_setting('berry.test_budget')::uuid;
BEGIN
 INSERT INTO public.tenants(id) VALUES(t);
 PERFORM public.ai_wallet_apply_transaction(t,900000081,10,'topup','test:studio:a','synthetic-a','Synthetic fixture');
 PERFORM public.ai_wallet_apply_transaction(t,900000082,10,'topup','test:studio:b','synthetic-b','Synthetic fixture');
 INSERT INTO berry_private.ai_studio_customer_budgets(tenant_id,budget_id,max_cost_cents,max_generations,expires_at,enabled)
 VALUES(t,b,200,2,now()+interval '10 minutes',true);
END $$;
SET LOCAL ROLE service_role;
DO $$
DECLARE t uuid:=current_setting('berry.test_tenant')::uuid; b uuid:=current_setting('berry.test_budget')::uuid;
 u bigint; q jsonb; p jsonb; j jsonb; tags jsonb; ticket uuid; blocked boolean; root text; model text; kind text; args jsonb;
BEGIN
 FOREACH u IN ARRAY ARRAY[900000081::bigint,900000082::bigint] LOOP
  ticket:=gen_random_uuid();
  IF u=900000081 THEN
   kind:='image'; model:='fal-ai/flux/schnell';
   args:=jsonb_build_object('prompt','synthetic','num_images',1,'enable_safety_checker',true);
  ELSE
   kind:='video'; model:='minimax/h3-max-turbo/text-to-video';
   args:=jsonb_build_object('prompt','synthetic','duration',10,'resolution','480P','generate_audio',false,'enable_safety_checker',true);
  END IF;
  q:=jsonb_build_object('tool_key',kind,'provider_model_id',model,'mapping_revision',1,'credits',2500,'debit_cents',200,'all_in_cost_cents',100,'cost_reference','synthetic');
  p:=jsonb_build_object('user_id',u,'request_hash',repeat('a',64),'quote',q,
   'arguments',args,
   'expires_at',now()+interval '5 minutes');
  PERFORM public.berry_video_checkout(t,u,ticket,'prepare',p);
  blocked:=false;
  BEGIN PERFORM public.berry_video_checkout(t,u+10,ticket,'confirm'); EXCEPTION WHEN raise_exception THEN blocked:=true; END;
  IF NOT blocked THEN RAISE EXCEPTION 'foreign ticket accepted'; END IF;
  PERFORM public.berry_video_checkout(t,u,ticket,'confirm');
  blocked:=false;
  BEGIN PERFORM public.berry_video_job(t,gen_random_uuid(),'reserve',p); EXCEPTION WHEN raise_exception THEN blocked:=true; END;
  IF NOT blocked THEN RAISE EXCEPTION 'second active job accepted'; END IF;
  j:=public.berry_video_job(t,ticket,'claim_submit',jsonb_build_object('budget_id',b,'budget_scope','customer'));
  tags:=j->'submission_tags';
  IF j->>'claimed'<>'true' THEN RAISE EXCEPTION 'claim failed'; END IF;
  j:=public.berry_video_job(t,ticket,'claim_submit',jsonb_build_object('budget_id',b,'budget_scope','customer'));
  IF j->>'claimed'<>'false' THEN RAISE EXCEPTION 'duplicate claim'; END IF;
  PERFORM public.berry_video_job(t,ticket,'submission_unknown');
  root:='https://queue.fal.run/'||split_part(model,'/',1)||'/'||split_part(model,'/',2)||'/requests/fixture'||u;
  PERFORM public.berry_video_job(t,ticket,'queued',jsonb_build_object('provider_request_id','fixture'||u,'queue_status_url',root||'/status','queue_result_url',root,'submission_tags',tags));
  PERFORM public.berry_video_job(t,ticket,'succeed',jsonb_build_object('provider_request_id','fixture'||u,'result_url','https://example.fal.media/test.jpg'));
  PERFORM public.berry_video_job(t,ticket,'claim_delivery');
  PERFORM public.berry_video_job(t,ticket,'delivered',jsonb_build_object('delivery_id','123'));
 END LOOP;
 ticket:=gen_random_uuid();
 PERFORM public.berry_video_checkout(t,u,ticket,'prepare',p);
 PERFORM public.berry_video_checkout(t,u,ticket,'confirm');
 blocked:=false;
 BEGIN PERFORM public.berry_video_job(t,ticket,'claim_submit',jsonb_build_object('budget_id',b,'budget_scope','customer')); EXCEPTION WHEN raise_exception THEN blocked:=true; END;
 IF NOT blocked THEN RAISE EXCEPTION 'budget exceeded'; END IF;
 IF (public.berry_studio_customer_budget_status(t,b)->>'remaining_cost_cents')::bigint<>0 THEN RAISE EXCEPTION 'capacity not exhausted'; END IF;
 j:=public.berry_video_checkout(t,u,ticket,'cancel');
 IF j->'job'->>'state'<>'refunded' THEN RAISE EXCEPTION 'pre-submit refund missing'; END IF;
END $$;
RESET ROLE;
DO $$
DECLARE t uuid:=current_setting('berry.test_tenant')::uuid; b uuid:=current_setting('berry.test_budget')::uuid;
BEGIN
 IF (SELECT reserved_generations FROM berry_private.ai_studio_customer_budgets WHERE tenant_id=t AND budget_id=b)<>2
  OR (SELECT reserved_cost_cents FROM berry_private.ai_studio_customer_budgets WHERE tenant_id=t AND budget_id=b)<>200
  OR (SELECT sum(balance) FROM public.ai_wallets WHERE tenant_id=t)<>16
  OR (SELECT count(*) FROM berry_private.ai_video_jobs WHERE tenant_id=t AND state='delivered')<>2
  THEN RAISE EXCEPTION 'cap or wallet mismatch'; END IF;
 IF has_table_privilege('anon','berry_private.ai_studio_customer_budgets','SELECT')
  OR has_column_privilege('service_role','berry_private.ai_studio_customer_budgets','max_cost_cents','UPDATE')
  THEN RAISE EXCEPTION 'budget privilege leak'; END IF;
END $$;
SELECT 'PASS: actual service_role, two customer identities, tenant budget, single active job, refund after cap, no privilege leak' AS result;
ROLLBACK;
