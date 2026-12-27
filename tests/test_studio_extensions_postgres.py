"""Ephemeral CI PostgreSQL, never the customer database."""
import os, unittest, uuid
from pathlib import Path
try:
    import psycopg
    from psycopg.types.json import Jsonb
except ImportError: psycopg=None
DSN='postgresql://step2_test:step2_test@127.0.0.1:5432/step2_test'
ROOT=Path(__file__).resolve().parents[1]
@unittest.skipUnless(psycopg and os.getenv('BERRY_EXT_LOCAL_POSTGRES')=='1','requires ephemeral local PostgreSQL')
class ExtensionsSQLTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db=psycopg.connect(DSN,autocommit=True)
        cls.db.execute("CREATE ROLE service_role NOLOGIN BYPASSRLS; CREATE ROLE anon NOLOGIN; CREATE ROLE authenticated NOLOGIN; CREATE TABLE public.tenants(id uuid PRIMARY KEY)")
        cls.db.execute("CREATE SCHEMA auth; CREATE FUNCTION auth.role() RETURNS text LANGUAGE sql AS $$ SELECT coalesce(current_setting('request.jwt.claims',true),'{}')::jsonb->>'role' $$")
        cls.db.execute("CREATE SCHEMA storage; CREATE TABLE storage.buckets(id text primary key,name text,public boolean,file_size_limit bigint,allowed_mime_types text[]); CREATE TABLE storage.objects(bucket_id text,name text,created_at timestamptz); GRANT USAGE ON SCHEMA storage TO service_role; GRANT SELECT ON storage.objects TO service_role")
        for path in ('ai_wallet_schema.sql','docs/sql/berry_ai_studio_lifecycle_bootstrap.sql','docs/sql/berry_ai_studio_job_upgrade.sql','docs/sql/berry_ai_studio_extensions.sql'):
            cls.db.execute((ROOT/path).read_text())
    @classmethod
    def tearDownClass(cls): cls.db.close()
    def setUp(self):
        self.db.execute('RESET ROLE')
        self.tenant=uuid.uuid4();self.other=uuid.uuid4();self.budget=uuid.uuid4()
        for t in (self.tenant,self.other): self.db.execute("INSERT INTO public.tenants VALUES (%s)",(t,))
        self.db.execute("INSERT INTO public.ai_wallets(tenant_id,user_id,balance) VALUES (%s,1,10),(%s,2,10),(%s,1,10)",(self.tenant,self.tenant,self.other))
        self.db.execute("INSERT INTO berry_private.ai_studio_customer_budgets(tenant_id,budget_id,max_cost_cents,max_generations,expires_at,enabled) VALUES (%s,%s,200,1,now()+interval '1 hour',true)",(self.tenant,self.budget))
    def role(self):
        self.db.execute('SET ROLE service_role')
        self.db.execute("SELECT set_config('request.jwt.claims','{\"role\":\"service_role\"}',false)")
    def job(self,job,action,payload):
        return self.db.execute("SELECT public.berry_video_job(%s,%s,%s,%s)",(self.tenant,job,action,Jsonb(payload))).fetchone()[0]
    def voice_payload(self,user=1):
        a={'prompt':'test','language_boost':'Malay','enable_safety_checker':True,'output_format':'url','voice_setting':{'voice_id':'Wise_Woman','pitch':0,'english_normalization':False,'speed':1,'vol':1},'audio_setting':{'format':'mp3','sample_rate':32000,'bitrate':128000,'channel':1}}
        q={'tool_key':'voice','provider_model_id':'fal-ai/minimax/speech-2.8-turbo','mapping_revision':1,'credits':2500,'debit_cents':200,'all_in_cost_cents':100,'cost_reference':'fixture'}
        return {'user_id':user,'quote':q,'arguments':a,'request_hash':'a'*64}
    def test_voice_cap_history_and_wrong_user(self):
        self.role();j=uuid.uuid4();self.job(j,'reserve',self.voice_payload())
        self.assertTrue(self.job(j,'claim_submit',{'budget_id':str(self.budget),'budget_scope':'customer'})['claimed'])
        self.assertFalse(self.job(j,'claim_submit',{'budget_id':str(self.budget),'budget_scope':'customer'})['claimed'])
        hist=lambda t,u:self.db.execute('SELECT public.berry_studio_history(%s,%s)',(t,u)).fetchone()[0]
        self.assertEqual(hist(self.tenant,1)[0]['job_id'],str(j));self.assertEqual(hist(self.tenant,2),[]);self.assertEqual(hist(self.other,1),[])
        j2=uuid.uuid4();self.job(j2,'reserve',self.voice_payload(2))
        with self.assertRaises(psycopg.Error): self.job(j2,'claim_submit',{'budget_id':str(self.budget),'budget_scope':'customer'})
        self.job(j2,'refund_before_submit',{})
    def test_reject_unreviewed_source(self):
        self.role();p=self.voice_payload();p['arguments']['language_boost']='invalid'
        with self.assertRaises(psycopg.Error): self.job(uuid.uuid4(),'reserve',p)
        self.db.execute('RESET ROLE')
        bal=self.db.execute('SELECT balance FROM public.ai_wallets WHERE tenant_id=%s AND user_id=1',(self.tenant,)).fetchone()[0]
        self.assertEqual(bal,10)
    def test_community_no_bonus_and_privacy(self):
        self.role()
        def act(t,u,a,v=''): return self.db.execute('SELECT public.berry_studio_community(%s,%s,%s,%s)',(t,u,a,v)).fetchone()[0]
        act(self.tenant,1,'view');act(self.tenant,2,'refer','1')
        self.assertEqual(act(self.tenant,1,'view')['referrals'],1)
        self.assertEqual(act(self.other,1,'view')['referrals'],0)
        self.assertTrue(act(self.tenant,1,'checkin')['added']);self.assertFalse(act(self.tenant,1,'checkin')['added'])
        self.assertEqual(act(self.tenant,1,'language','en')['language'],'en')
        self.assertNotIn('user_id',act(self.tenant,1,'leaderboard')['ranking'][0])
        self.db.execute('RESET ROLE');self.db.execute('SET ROLE anon')
        with self.assertRaises(psycopg.Error): act(self.tenant,1,'view')
