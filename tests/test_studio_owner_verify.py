"""Owner test harness: real production checkout is never invoked by these fixtures."""
import unittest
from decimal import Decimal
from datetime import datetime
from types import SimpleNamespace as NS
from unittest.mock import Mock,AsyncMock,patch
from uuid import uuid4
import studio_owner_verify as v
from video_myr_worker import JobError

class VerificationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.owner=123
        store=NS(tenant_id=str(uuid4()),balance=Mock(return_value=Decimal('18')))
        self.flow=NS(owner_id=self.owner,customer_mode=True,owner_only=False,worker=NS(store=store),
            remaining=Mock(return_value=5000),status=Mock(side_effect=JobError('not found')),
            builder=Mock(side_effect=lambda kind,prompt,ratio,source:({'tool_key':kind,'all_in_cost_cents':70,'debit_cents':175},{},kind,0)),
            prepare=Mock(),confirm=Mock())
        self.update=NS(effective_user=NS(id=self.owner),effective_chat=NS(type='private',id=self.owner),effective_message=NS(reply_text=AsyncMock()))
    def test_owner_private_date(self):
        with patch.object(v,'datetime') as dt:
            dt.now.return_value=datetime(2026,12,28)
            self.assertTrue(v.allowed(self.update,self.flow))
            self.update.effective_user.id=self.owner+1
            self.assertFalse(v.allowed(self.update,self.flow))
            self.update.effective_user.id=self.owner
            self.update.effective_chat.type='group'
            self.assertFalse(v.allowed(self.update,self.flow))
            self.update.effective_chat.type='private'
            dt.now.return_value=datetime(2026,12,29)
            self.assertFalse(v.allowed(self.update,self.flow))
    def test_deterministic_tickets_and_preflight(self):
        ids=[v.ticket_id(self.flow,i) for i in range(7)]
        self.assertEqual(len(set(ids)),7)
        self.assertEqual(ids,[v.ticket_id(self.flow,i) for i in range(7)])
        existing,cost,debit=v.preflight(self.flow)
        self.assertEqual(existing,[None]*7);self.assertEqual((cost,debit),(490,1225))
        self.flow.confirm.assert_not_called()
    def test_cost_and_balance_fail_closed(self):
        self.flow.worker.store.balance.return_value=Decimal('1')
        with self.assertRaises(JobError):v.preflight(self.flow)
        self.flow.worker.store.balance.return_value=Decimal('99')
        self.flow.builder.side_effect=lambda kind,prompt,ratio,source:({'tool_key':kind,'all_in_cost_cents':90,'debit_cents':200},{},kind,0)
        with self.assertRaises(JobError):v.preflight(self.flow)
        self.flow.confirm.assert_not_called()
    async def test_nonowner_cannot_start(self):
        context=NS(application=NS(bot_data={'berry_studio_pilot':self.flow},create_task=Mock()),user_data={})
        self.update.effective_user.id=124
        with patch.object(v,'allowed',return_value=False):
            await v.command(self.update,context)
        context.application.create_task.assert_not_called()
    async def test_all_steps_follow_checkout_and_stop_at_cap(self):
        context=NS(bot=NS(send_message=AsyncMock()),application=NS(bot_data={}))
        tickets={}
        def prepare(user,update_id,kind,prompt,ratio,source=None,source_ticket=None):
            idx=update_id-v.TEST_UPDATE_BASE;tid=v.ticket_id(self.flow,idx)
            self.assertEqual(user,self.owner)
            if kind in ('i2v','transform'):self.assertEqual(source,'signed-fixture')
            if kind=='enhance':self.assertEqual(source_ticket,v.ticket_id(self.flow,1))
            t={'ticket_id':tid,'state':'pending','payload':{'quote':{'tool_key':kind,'all_in_cost_cents':70,'debit_cents':175},'prompt':prompt,'ratio':ratio}}
            tickets[tid]=t;return t
        def status(user,tid):
            if tid not in tickets:raise JobError('missing')
            return tickets[tid]
        def confirm(user,tid):
            t=tickets[tid];t['state']='confirmed';t['job']={'state':'delivered','delivery_id':'1','result_url':'https://v3.fal.media/test.jpg'}
            return t
        self.flow.prepare.side_effect=prepare;self.flow.status.side_effect=status;self.flow.confirm.side_effect=confirm
        with patch.object(v,'photo_source',return_value='signed-fixture'):
            await v.run(self.update,context,self.flow)
        self.assertEqual(self.flow.confirm.call_count,7)
        self.assertTrue(any('Semua 7/7' in c.kwargs['text'] for c in context.bot.send_message.await_args_list))
        # Re-running uses the exact same tickets; no second confirm or debit.
        with patch.object(v,'photo_source',return_value='signed-fixture'):
            await v.run(self.update,context,self.flow)
        self.assertEqual(self.flow.confirm.call_count,7)
