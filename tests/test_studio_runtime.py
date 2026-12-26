import time
import unittest
from decimal import Decimal
from unittest.mock import Mock
from uuid import uuid4
from concurrent.futures import ThreadPoolExecutor
from ai_pricing_engine import FXRate, OperationalCosts
from studio_runtime import StudioController,StudioOfferBuilder,MediaDelivery
from video_myr_worker import MyrVideoWorker,JobError
from test_telegram_video_flow import Store,USER

class StudioTests(unittest.TestCase):
    def setUp(self):
        self.store=Store();self.provider=Mock();self.delivery=Mock();self.delivery.send.return_value=11
        self.pricing=Mock();self.pricing.exact_price.side_effect=lambda model: (0.003,'megapixels') if model=='fal-ai/flux/schnell' else (0.025,'seconds')
        self.builder=StudioOfferBuilder(self.pricing,lambda:FXRate(Decimal('4.5'),'fixture',int(time.time())-1,Decimal('0.02')),OperationalCosts(Decimal('0.03'),Decimal('0.05')))
        self.worker=MyrVideoWorker(self.store,self.provider,self.delivery,allow_external=True,budget_id=str(uuid4()))
        self.flow=StudioController(self.worker,self.builder,owner_id=USER)
    def test_image_offer_actual_schema_and_margin(self):
        q,args,label,expiry=self.builder('image','test','1:1')
        self.assertEqual(args['image_size'],{'width':1024,'height':1024});self.assertEqual(args['num_images'],1);self.assertTrue(args['enable_safety_checker'])
        self.assertNotIn('aspect_ratio',args);self.assertGreaterEqual(q['debit_cents']-q['all_in_cost_cents'],100)
    def test_video_offer_no_generated_audio_and_margin(self):
        q,args,_,_=self.builder('video','test','9:16');self.assertEqual(args['duration'],10);self.assertFalse(args['generate_audio']);self.assertEqual(args['aspect_ratio'],'9:16');self.assertGreaterEqual(q['debit_cents']-q['all_in_cost_cents'],100)
    def test_image_submit_poll_delivery_once(self):
        self.provider.submit.return_value={'request_id':'img1','status_url':'https://queue.fal.run/fal-ai/flux/requests/img1/status','response_url':'https://queue.fal.run/fal-ai/flux/requests/img1'}
        self.provider.status.return_value={'request_id':'img1','status':'IN_QUEUE'}
        ticket=self.flow.prepare(USER,7,'image','hello','1:1')['ticket_id'];self.assertEqual(self.store.debits,0)
        with ThreadPoolExecutor(max_workers=4) as pool:list(pool.map(lambda _: self.flow.confirm(USER,ticket),range(4)))
        self.assertEqual(self.store.debits,1);self.provider.submit.assert_called_once()
        self.provider.status.return_value={'request_id':'img1','status':'COMPLETED'}
        self.provider.result.return_value={'images':[{'url':'https://v3.fal.media/test.jpg'}]}
        self.flow.recover_once();self.delivery.send.assert_called_once_with(USER,'image','https://v3.fal.media/test.jpg')
        self.assertEqual(self.store.jobs[ticket]['state'],'delivered')
    def test_wrong_user_and_missing_budget_rejected(self):
        with self.assertRaises(JobError):self.flow.prepare(USER+1,5,'image','hello','1:1')
        self.worker.budget_id=None
        with self.assertRaises(JobError):StudioController(self.worker,self.builder,owner_id=USER)
    def test_customer_mode_recovery_uses_real_job_owner(self):
        self.worker.budget_scope='customer'
        self.store.customer_budget_remaining=lambda _:1000
        flow=StudioController(self.worker,self.builder,owner_id=USER,customer_mode=True)
        user=USER+1
        self.provider.submit.return_value={'request_id':'img1','status_url':'https://queue.fal.run/fal-ai/flux/requests/img1/status','response_url':'https://queue.fal.run/fal-ai/flux/requests/img1'}
        self.provider.status.return_value={'request_id':'img1','status':'IN_QUEUE'}
        ticket=flow.prepare(user,8,'image','hello','1:1')['ticket_id']
        with self.assertRaises(JobError): flow.confirm(USER,ticket)
        flow.confirm(user,ticket)
        with self.assertRaises(JobError): flow.status(USER,ticket)
        self.provider.status.return_value={'request_id':'img1','status':'COMPLETED'}
        self.provider.result.return_value={'images':[{'url':'https://v3.fal.media/test.jpg'}]}
        flow.recover_once()
        self.delivery.send.assert_called_once_with(user,'image','https://v3.fal.media/test.jpg')
        self.assertEqual(flow.status(user,ticket)['job']['state'],'delivered')
        with self.assertRaises(JobError):flow.authorize(user,False)
    def test_customer_budget_exhaustion_blocks_quote(self):
        self.worker.budget_scope='customer'
        self.store.customer_budget_remaining=lambda _:0
        flow=StudioController(self.worker,self.builder,owner_id=USER,customer_mode=True)
        with self.assertRaises(JobError):flow.prepare(USER+1,9,'image','hello','1:1')
        self.provider.submit.assert_not_called()
        self.assertEqual(self.store.debits,0)
    def test_customer_readiness_is_read_only_and_capacity_aware(self):
        self.worker.budget_scope='customer'
        self.store.customer_budget_remaining=lambda _:2000
        flow=StudioController(self.worker,self.builder,owner_id=USER,customer_mode=True)
        self.assertEqual(flow.available_modes(),('image','video'))
        self.store.customer_budget_remaining=lambda _:0
        self.assertEqual(flow.available_modes(),())
        modes,costs=flow.readiness_evidence()
        self.assertEqual(modes,())
        self.assertEqual(set(costs),{'image','video'})
        self.assertTrue(all(isinstance(c,int) and 0<c<2000 for c in costs.values()))
        self.provider.submit.assert_not_called()
        self.assertEqual(self.store.debits,0)
        self.pricing.exact_price.side_effect=RuntimeError('pricing failed')
        with self.assertRaises(RuntimeError): flow.available_modes(force=True)
        self.assertEqual(self.store.debits,0)
    def test_production_owner_only(self):
        self.worker.budget_scope='customer'
        self.store.customer_budget_remaining=lambda _:1000
        flow=StudioController(self.worker,self.builder,owner_id=USER,customer_mode=True,owner_only=True)
        self.assertTrue(flow.customer_mode)
        self.assertTrue(flow.owner_only)
        with self.assertRaises(JobError): flow.prepare(USER+1,10,'image','hello','1:1')
        self.assertEqual(flow.prepare(USER,11,'image','hello','1:1')['state'],'pending')
        self.provider.submit.assert_not_called()
    def test_mode_scope_mismatch_denied(self):
        with self.assertRaises(JobError):StudioController(self.worker,self.builder,owner_id=USER,customer_mode=True)
    def test_dispatch_media(self):
        image,video=Mock(),Mock();d=MediaDelivery(image,video);d.send(USER,'image','url');image.send.assert_called_once();video.send.assert_not_called()
