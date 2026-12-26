-- REVIEW DRAFT: isolated staging only; requires catalog mutation migration first.
-- Do not delete a variant with existing orders or credentials.
BEGIN;
CREATE FUNCTION public.berry_admin_variant_mutation(
 p_tenant uuid,p_operation text,p_id text,p_payload jsonb,p_actor text,p_key uuid
) RETURNS jsonb LANGUAGE plpgsql SECURITY INVOKER SET search_path='' AS $$
DECLARE v_product_id integer; v_id integer; v_variant public.product_variants%ROWTYPE;
 v_previous public.berry_admin_mutations%ROWTYPE; v_hash text; v_result jsonb;
BEGIN
 IF current_user NOT IN ('service_role','postgres') OR
  coalesce(current_setting('request.jwt.claims',true),'{}')::jsonb->>'role' IS DISTINCT FROM 'service_role' THEN
  RAISE EXCEPTION 'server role required' USING ERRCODE='42501'; END IF;
 IF p_tenant IS NULL OR p_key IS NULL OR p_actor IS DISTINCT FROM 'admin'
  OR p_operation IS NULL OR p_operation NOT IN ('variant_create','variant_update','variant_delete')
  OR p_id IS NULL OR p_id !~ '^[1-9][0-9]{0,9}$'
  OR jsonb_typeof(p_payload) IS DISTINCT FROM 'object'
  OR jsonb_typeof(p_payload->'product_id') IS DISTINCT FROM 'number'
  OR p_payload->>'product_id' !~ '^[1-9][0-9]{0,9}$' THEN RAISE EXCEPTION 'invalid variant identity'; END IF;
 v_product_id:=(p_payload->>'product_id')::integer;
 v_id:=p_id::integer;
 IF p_operation='variant_create' AND v_id<>v_product_id THEN RAISE EXCEPTION 'product id mismatch'; END IF;
 IF p_operation='variant_delete' THEN
  IF p_payload-'product_id'<>'{}'::jsonb THEN RAISE EXCEPTION 'invalid delete payload'; END IF;
 ELSE
  IF EXISTS (SELECT 1 FROM jsonb_object_keys(p_payload) AS f(key) WHERE key NOT IN ('product_id','variant_name','price','stock','description','delivery_note'))
   OR NOT (p_payload ?& ARRAY['variant_name','price','stock','description','delivery_note'])
   OR jsonb_typeof(p_payload->'variant_name') IS DISTINCT FROM 'string'
   OR char_length(trim(p_payload->>'variant_name')) NOT BETWEEN 1 AND 200
   OR jsonb_typeof(p_payload->'stock') IS DISTINCT FROM 'number'
   OR p_payload->>'stock' !~ '^[0-9]+$' OR (p_payload->>'stock')::numeric>1000000
   OR p_payload->>'price' IS NULL OR (p_payload->>'price')::numeric NOT BETWEEN 0 AND 1000000
   OR (p_payload->>'price')::numeric<>round((p_payload->>'price')::numeric,2)
   OR EXISTS (SELECT 1 FROM jsonb_each(p_payload) AS f(key,value) WHERE key IN ('description','delivery_note') AND (jsonb_typeof(value)<>'string' OR char_length(value#>>'{}')>10000))
  THEN RAISE EXCEPTION 'invalid variant payload'; END IF;
 END IF;
 v_hash:=encode(sha256(convert_to(jsonb_build_object('operation',p_operation,'id',p_id,'payload',p_payload)::text,'UTF8')),'hex');
 PERFORM pg_advisory_xact_lock(hashtextextended(p_tenant::text||':'||p_key::text,0));
 SELECT * INTO v_previous FROM public.berry_admin_mutations WHERE tenant_id=p_tenant AND idempotency_key=p_key;
 IF FOUND THEN
  IF v_previous.request_hash<>v_hash THEN RAISE EXCEPTION 'idempotency key reused for a different request'; END IF;
  RETURN v_previous.result;
 END IF;
 PERFORM 1 FROM public.products WHERE id=v_product_id AND tenant_id=p_tenant FOR UPDATE;
 IF NOT FOUND THEN RAISE EXCEPTION 'product not found'; END IF;
 IF p_operation='variant_create' THEN
  INSERT INTO public.product_variants(tenant_id,product_id,variant_name,price,stock,description,delivery_note)
   VALUES(p_tenant,v_product_id,trim(p_payload->>'variant_name'),(p_payload->>'price')::numeric,(p_payload->>'stock')::integer,p_payload->>'description',p_payload->>'delivery_note') RETURNING * INTO v_variant;
 ELSE
  SELECT * INTO v_variant FROM public.product_variants WHERE tenant_id=p_tenant AND product_id=v_product_id AND id=v_id FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'variant not found'; END IF;
  IF p_operation='variant_delete' THEN
   IF EXISTS (SELECT 1 FROM public.orders WHERE tenant_id=p_tenant AND variant_id=v_id)
    OR EXISTS (SELECT 1 FROM public.credentials WHERE tenant_id=p_tenant AND variant_id=v_id) THEN
    RAISE EXCEPTION 'variant has existing orders or credentials; deletion blocked'; END IF;
   DELETE FROM public.product_variants WHERE tenant_id=p_tenant AND product_id=v_product_id AND id=v_id;
  ELSE
   UPDATE public.product_variants SET variant_name=trim(p_payload->>'variant_name'),price=(p_payload->>'price')::numeric,
    stock=(p_payload->>'stock')::integer,description=p_payload->>'description',delivery_note=p_payload->>'delivery_note'
    WHERE tenant_id=p_tenant AND product_id=v_product_id AND id=v_id RETURNING * INTO v_variant;
  END IF;
 END IF;
 v_result:=jsonb_build_object('id',v_variant.id,'operation',p_operation,'status','committed');
 INSERT INTO public.berry_admin_mutations(tenant_id,idempotency_key,request_hash,result,actor)
  VALUES(p_tenant,p_key,v_hash,v_result,p_actor);
 RETURN v_result;
END $$;
REVOKE ALL ON FUNCTION public.berry_admin_variant_mutation(uuid,text,text,jsonb,text,uuid) FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION public.berry_admin_variant_mutation(uuid,text,text,jsonb,text,uuid) TO service_role;
COMMIT;
