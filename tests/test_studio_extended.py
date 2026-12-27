"""Extended offers use the same idempotency, quote and delivery boundary."""
import unittest
import time
from decimal import Decimal
from unittest.mock import Mock
from uuid import uuid4
from ai_pricing_engine import FXRate, OperationalCosts
from studio_runtime import StudioController,StudioOfferBuilder,MediaDelivery
from studio_extended_offers import I2V,TRANSFORM,VOICE,ENHANCE,KINDS
from video_myr_worker import MyrVideoWorker, JobError
from test_telegram_video_flow import Store,USER

class ExtendedTests(unittest.TestCase):
    def setUp(self):
        self.store=Store();self.store.money=Decimal('50')
        self.store.customer_budget_remaining=Mock(return_value=5000)
        self.provider=Mock();self.delivery=Mock();self.delivery.send.return_value=10
        prices={'fal-ai/flux/schnell':(.003,'megapixels'),
                'minimax/h3-max-turbo/text-to-video':(.025,'seconds'),
                I2V:(.025,'seconds'),TRANSFORM:(.04,'images'),VOICE:(.06,'1000 characters'),ENHANCE:(.0072,'seconds')}
        self.pricing=Mock(); self.pricing.exact_price.side_effect=prices.__getitem__
        self.builder=StudioOfferBuilder(self.pricing,lambda: FXRate(Decimal('4.5'),'fixture',int(time.time())-1,Decimal('.02')),
                 OperationalCosts(Decimal('.03'),Decimal('.05')),extended=True)
        self.worker=MyrVideoWorker(self.store,self.provider,self.delivery,budget_id=str(uuid4()),budget_scope='customer',allow_external=True)
        self.flow=StudioController(self.worker,self.builder,owner_id=USER,customer_mode=True)
        self.photo='https://gtqthdxltczovkiuoyyr.supabase.co/storage/v1/object/sign/berry-studio-inputs/'+self.store.tenant_id+'/'+str(uuid4())+'.jpg?token=fixture'
    def test_all_modes_readonly(self):
        self.assertEqual(set(self.flow.available_modes()),set(('image','video')+KINDS))
        self.provider.submit.assert_not_called();self.assertEqual(self.store.debits,0)
    def test_modes_fail_independently(self):
        old=self.pricing.exact_price.side_effect
        def cost(model):
            if model==VOICE: raise ValueError('unavailable')
            return old(model)
        self.pricing.exact_price.side_effect=cost
        self.assertNotIn('voice',self.flow.available_modes());self.assertIn('image',self.flow.available_modes())
    def test_quote_bounds(self):
        for kind,ratio,src in [('i2v','source',self.photo),('transform','1:1',self.photo),('voice','Malay',None),('storyboard','16:9',None),('enhance','1080p','https://v3.fal.media/fixture.mp4')]:
            prompt='Enhance approved Studio video' if kind=='enhance' else 'fixture'
            q,a,_,expiry=self.builder(kind,prompt,ratio,src)
            self.assertGreaterEqual(q['debit_cents']-q['all_in_cost_cents'],100)
            self.assertLessEqual(expiry,int(time.time())+300)
            self.assertEqual(q['tool_key'],kind)
        with self.assertRaises(JobError): self.builder('i2v','test','source','https://api.telegram.org/file/botSECRET/abc')
        with self.assertRaises(JobError): self.builder('transform','test','1:1','https://example.com/photo.jpg')
    def test_new_generation_once_and_output_delivery(self):
        for i,(kind,ratio,src) in enumerate([('i2v','source',self.photo),('transform','1:1',self.photo),('voice','Malay',None),('storyboard','1:1',None)]):
            self.provider.reset_mock();self.delivery.reset_mock()
            t=self.flow.prepare(USER+1,100+i,kind,'fixture',ratio,src)
            model=t['payload']['quote']['provider_model_id']; root='/'.join(model.split('/')[:2])
            url=f'https://queue.fal.run/{root}/requests/fixture'
            self.provider.submit.return_value={'request_id':'fixture','response_url':url,'status_url':url+'/status'}
            self.provider.status.return_value={'request_id':'fixture','status':'IN_QUEUE'}
            before=self.store.debits
            self.flow.confirm(USER+1,t['ticket_id']);self.flow.confirm(USER+1,t['ticket_id'])
            self.assertEqual(self.store.debits,before+1);self.provider.submit.assert_called_once()
            self.provider.status.return_value={'request_id':'fixture','status':'COMPLETED'}
            result='https://v3.fal.media/fixture'
            self.provider.result.return_value={'images':[{'url':result}]} if kind in ('transform','storyboard') else {('audio' if kind=='voice' else 'video'):{'url':result}}
            self.flow.recover_once();self.delivery.send.assert_called_once_with(USER+1,kind,result)
            self.assertEqual(self.flow.status(USER+1,t['ticket_id'])['job']['state'],'delivered')
    def test_enhance_rejects_unowned_or_arbitrary_source(self):
        with self.assertRaises(JobError): self.flow.prepare(USER,12,'enhance','Enhance approved Studio video','1080p','https://v3.fal.media/random.mp4')
        self.provider.submit.assert_not_called();self.assertEqual(self.store.debits,0)
    def test_cap_and_invalid_price_blocks_new_offer(self):
        self.store.customer_budget_remaining.return_value=0
        with self.assertRaises(JobError): self.flow.prepare(USER,12,'voice','hello','Malay')
        self.provider.submit.assert_not_called();self.assertEqual(self.store.debits,0)
    def test_new_media_delivery(self):
        i,v,a=Mock(),Mock(),Mock();d=MediaDelivery(i,v,a)
        for kind in ('image','transform','storyboard'): d.send(USER,kind,'url')
        for kind in ('video','i2v','enhance'): d.send(USER,kind,'url')
        d.send(USER,'voice','url')
        self.assertEqual(i.send.call_count,3);self.assertEqual(v.send.call_count,3);a.send.assert_called_once_with(USER,'voice','url')
