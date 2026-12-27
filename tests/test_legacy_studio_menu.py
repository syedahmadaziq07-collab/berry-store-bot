"""Exercise the real legacy keyboard, sections and controller with no live I/O."""
import ast
import time
import unittest
from decimal import Decimal, InvalidOperation
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

# The admin-only CI environment intentionally has no Telegram SDK (and uses a
# different httpx pin). The dedicated production Studio workflow installs the
# SDK and executes every test below.
try:
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
except ModuleNotFoundError as exc:
    if exc.name != 'telegram':
        raise
    raise unittest.SkipTest('Telegram SDK required; covered by prod AI Studio integration CI') from exc
from ai_pricing_engine import FXRate, OperationalCosts
from studio_runtime import StudioController, StudioOfferBuilder
from video_myr_worker import MyrVideoWorker
import studio_telegram as ui
from test_telegram_video_flow import Store, USER

# bot.py starts application infrastructure on import. Compile its actual UI
# functions only; no Telegram API, credentials, environment or DB is used.
def load_ui():
    source = ast.parse(Path('bot.py').read_text(encoding='utf-8'))
    names = {'_ai_video_is_admin', '_studio_private_chat', '_legacy_studio_keyboard',
             '_berry_credits_label', '_berry_ai_public_name', 'show_ai_video',
             'show_ai_studio_section', 'show_ai_topup_plan'}
    nodes = [node for node in source.body if getattr(node, 'name', None) in names]
    ns = dict(InlineKeyboardButton=InlineKeyboardButton, InlineKeyboardMarkup=InlineKeyboardMarkup,
              Update=object, ContextTypes=NS(DEFAULT_TYPE=object), ADMIN_ID=USER,
              Decimal=Decimal, InvalidOperation=InvalidOperation,
              _wallet_balance=AsyncMock(return_value=Decimal('999')),
              _wallet_recent_transactions=AsyncMock(return_value=[]),
              _topup_enabled=Mock(return_value=False), show_support=AsyncMock(),
              BERRY_TOPUP_PLANS={'starter': ('Starter', 5, 6250)})
    async def safe_edit(query, text, reply_markup=None):
        await query.edit_message_text(text, reply_markup=reply_markup)
    ns['_safe_edit_or_send'] = safe_edit
    exec(compile(ast.Module(body=nodes, type_ignores=[]), 'bot.py', 'exec'), ns)
    return ns

EXPECTED = [
    ['ai_studio:video', 'ai_studio:image'],
    ['ai_studio:transform', 'ai_studio:voice'],
    ['ai_studio:enhance', 'ai_studio:storyboard'],
    ['ai_studio:topup', 'ai_studio:history'],
    ['ai_studio:wallet', 'ai_studio:referral'],
    ['ai_studio:templates', 'ai_studio:guide'],
    ['ai_studio:account', 'ai_studio:support'],
    ['ai_studio:tools'], ['home'],
]

def callbacks(markup):
    return [[b.callback_data for b in row] for row in markup.inline_keyboard]


class LegacyStudioTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ns = load_ui()
        self.store = Store()
        self.store.customer_budget_remaining = Mock(return_value=2000)
        self.provider = Mock()
        self.provider.submit.return_value = {
            'request_id': 'fixture',
            'status_url': 'https://queue.fal.run/fal-ai/flux/requests/fixture/status',
            'response_url': 'https://queue.fal.run/fal-ai/flux/requests/fixture',
        }
        self.provider.status.return_value = {'request_id': 'fixture', 'status': 'IN_QUEUE'}
        self.pricing = Mock()
        self.pricing.exact_price.side_effect = lambda model: (0.003, 'megapixels') if model == 'fal-ai/flux/schnell' else (0.025, 'seconds')
        builder = StudioOfferBuilder(self.pricing,
            lambda: FXRate(Decimal('4.5'), 'fixture', int(time.time())-1, Decimal('0.02')),
            OperationalCosts(Decimal('0.03'), Decimal('0.05')))
        self.worker = MyrVideoWorker(self.store, self.provider, Mock(),
            allow_external=True, budget_id=str(uuid4()), budget_scope='customer')
        self.flow = StudioController(self.worker, builder, owner_id=USER, customer_mode=True)
        self.msg = NS(reply_text=AsyncMock(), text='A comic scene')
        self.query = NS(edit_message_text=AsyncMock(), message=self.msg, answer=AsyncMock())
        self.update = NS(effective_user=NS(id=USER+1, username='fixture'),
            effective_chat=NS(id=USER+1, type='private'), callback_query=self.query,
            message=self.msg, update_id=123)
        self.ctx = NS(application=NS(bot_data={'berry_studio_pilot': self.flow}), user_data={})

    async def section(self, name):
        await self.ns['show_ai_studio_section'](self.update, self.ctx, name)

    def last(self):
        return self.msg.reply_text.await_args

    def assert_no_charge(self):
        self.assertEqual(self.store.debits, 0)
        self.provider.submit.assert_not_called()

    async def test_original_16_customer_buttons_and_balance(self):
        self.ctx.user_data.update(berry_studio_prompt={}, ai_video_flow={}, ai_image_flow={}, ai_quote_flow={})
        await self.ns['show_ai_video'](self.update, self.ctx)
        args = self.query.edit_message_text.await_args
        self.assertEqual(callbacks(args.kwargs['reply_markup']), EXPECTED)
        self.assertEqual(sum(map(len, EXPECTED)), 16)
        self.assertIn('6,250 Berry Credits', args.args[0])
        self.assertNotIn('Admin preview', args.args[0])
        self.assertFalse(self.ctx.user_data)
        self.ns['_wallet_balance'].assert_not_awaited()
        self.assert_no_charge()

    async def test_all_buttons_preserved_when_budget_zero_or_pricing_fails(self):
        for failure in ('budget', 'price'):
            self.store.customer_budget_remaining.return_value = 0 if failure == 'budget' else 2000
            if failure == 'price':
                self.pricing.exact_price.side_effect = RuntimeError('fixture')
                self.flow._probe_costs = None
            await self.ns['show_ai_video'](self.update, self.ctx)
            args = self.query.edit_message_text.await_args
            self.assertEqual(callbacks(args.kwargs['reply_markup']), EXPECTED)
            self.assertIn('Video: dijeda', args.args[0])
            self.assertIn('Image: dijeda', args.args[0])
        await self.section('wallet')
        self.assertIn('6,250 Berry Credits', self.last().args[0])
        await self.section('topup')
        self.assertIn('Tiada bayaran diterima', self.last().args[0])
        self.assert_no_charge()

    async def test_video_text_routes_to_real_minimax_quote_not_image_to_video(self):
        await self.section('video')
        self.assertIn('MiniMax Turbo · 10s · 480P · tanpa audio', self.last().args[0])
        self.assertEqual(callbacks(self.last().kwargs['reply_markup'])[0], ['studio_pilot:video'])
        await ui.callback(self.update, self.ctx, 'studio_pilot:video')
        self.assertEqual(callbacks(self.last().kwargs['reply_markup'])[:2],
                         [['studio_pilot:video:16:9'], ['studio_pilot:video:9:16']])
        await ui.callback(self.update, self.ctx, 'studio_pilot:video:9:16')
        self.assertTrue(await ui.prompt(self.update, self.ctx))
        ticket = next(iter(self.store.tickets.values()))
        self.assertEqual(ticket['payload']['arguments']['duration'], 10)
        self.assertEqual(ticket['payload']['arguments']['resolution'], '480P')
        self.assertFalse(ticket['payload']['arguments']['generate_audio'])
        self.assertEqual(ticket['payload']['arguments']['aspect_ratio'], '9:16')
        self.assertIn('Harga:', self.last().args[0])
        self.assert_no_charge()

    async def test_image_route_quote_then_confirm_once(self):
        await self.section('image')
        self.assertEqual(callbacks(self.last().kwargs['reply_markup'])[0], ['studio_pilot:image'])
        await ui.callback(self.update, self.ctx, 'studio_pilot:image')
        self.assertEqual(callbacks(self.last().kwargs['reply_markup'])[:3],
                         [['studio_pilot:image:1:1'], ['studio_pilot:image:16:9'], ['studio_pilot:image:9:16']])
        await ui.callback(self.update, self.ctx, 'studio_pilot:image:1:1')
        await ui.prompt(self.update, self.ctx)
        ticket = next(iter(self.store.tickets.values()))
        self.assertEqual(ticket['payload']['quote']['provider_model_id'], 'fal-ai/flux/schnell')
        self.assertEqual(ticket['payload']['arguments']['num_images'], 1)
        self.assert_no_charge()
        confirm = callbacks(self.last().kwargs['reply_markup'])[0][0]
        await ui.callback(self.update, self.ctx, confirm)
        await ui.callback(self.update, self.ctx, confirm)
        self.assertEqual(self.store.debits, 1)
        self.provider.submit.assert_called_once()

    async def test_unsupported_sections_no_job(self):
        for section in ('image_to_video','transform','voice','enhance','storyboard','history','referral',
                        'youtube','downloader','checkin','leaderboard','language','group'):
            await self.section(section)
            args = self.last() if section == 'image_to_video' else self.query.edit_message_text.await_args
            self.assertIn('belum', args.args[0].lower(), section)
            self.assertNotIn('studio_pilot:confirm', str(args.kwargs['reply_markup']))
        self.assertFalse(self.store.tickets)
        self.assert_no_charge()

    async def test_customer_info_and_support(self):
        for name in ('templates','guide','account','tools'):
            await self.section(name)
            self.assertTrue(self.query.edit_message_text.await_args)
        await self.section('support')
        self.ns['show_support'].assert_awaited_once()
        await self.section('transactions')
        self.ns['_wallet_recent_transactions'].assert_awaited_once_with(USER+1)
        self.assert_no_charge()

    async def test_stale_callbacks_invalid_ratio_receipt_and_pause(self):
        self.ctx.user_data['berry_studio_prompt'] = {'kind':'image','ratio':'1:1'}
        await ui.callback(self.update, self.ctx, 'studio_pilot:video:1:1')
        self.assertNotIn('berry_studio_prompt', self.ctx.user_data)
        self.ctx.user_data['pending_receipt'] = 'BTfixture'
        await ui.callback(self.update, self.ctx, 'studio_pilot:image:1:1')
        self.assertNotIn('berry_studio_prompt', self.ctx.user_data)
        del self.ctx.user_data['pending_receipt']
        await ui.callback(self.update, self.ctx, 'studio_pilot:image:1:1')
        self.store.customer_budget_remaining.return_value = 0
        self.assertTrue(await ui.prompt(self.update, self.ctx))
        await ui.callback(self.update, self.ctx, 'studio_pilot:image:1:1')
        self.assertNotIn('berry_studio_prompt', self.ctx.user_data)
        self.assertFalse(self.store.tickets)
        self.assert_no_charge()

    async def test_status_and_cancel_still_work_when_generation_paused(self):
        await ui.callback(self.update, self.ctx, 'studio_pilot:image:1:1')
        await ui.prompt(self.update, self.ctx)
        key = next(iter(self.store.tickets))
        self.store.customer_budget_remaining.return_value = 0
        await ui.callback(self.update, self.ctx, 'studio_pilot:status:'+key)
        self.assertIn('pending', self.last().args[0])
        await ui.callback(self.update, self.ctx, 'studio_pilot:cancel:'+key)
        self.assertEqual(self.store.tickets[key]['state'], 'cancelled')
        self.assert_no_charge()

    async def test_insufficient_wallet_and_changed_price(self):
        self.store.money = Decimal('0')
        await ui.callback(self.update, self.ctx, 'studio_pilot:image:1:1')
        await ui.prompt(self.update, self.ctx)
        self.assertIn('tidak mencukupi', self.last().args[0])
        self.assertFalse(self.store.tickets)
        self.store.money = Decimal('5')
        await ui.callback(self.update, self.ctx, 'studio_pilot:image:1:1')
        await ui.prompt(self.update, self.ctx)
        key = next(iter(self.store.tickets))
        self.pricing.exact_price.side_effect = lambda model: (0.1, 'megapixels')
        await ui.callback(self.update, self.ctx, 'studio_pilot:confirm:'+key)
        self.assert_no_charge()

    async def test_private_and_owner_only_guards(self):
        self.flow.owner_only = True
        await self.ns['show_ai_video'](self.update, self.ctx)
        self.assertIn('belum dibuka', self.query.edit_message_text.await_args.args[0])
        await ui.callback(self.update, self.ctx, 'studio_pilot:image:1:1')
        self.query.answer.assert_awaited()
        self.update.effective_user.id = USER
        self.update.effective_chat = NS(id=-100, type='group')
        await self.ns['show_ai_video'](self.update, self.ctx)
        self.assertIn('belum dibuka', self.query.edit_message_text.await_args.args[0])
        self.ns['_wallet_balance'].assert_not_awaited()
        self.assert_no_charge()

    async def test_staging_wallet_never_opens_production_wallet_or_topup(self):
        self.worker.budget_scope = 'test'
        self.flow.customer_mode = False
        self.flow.owner_only = True
        self.update.effective_user.id = USER
        self.update.effective_chat.id = USER
        await self.section('wallet')
        self.assertIn('staging', self.last().args[0])
        await self.section('transactions')
        self.assertIn('production tidak dibaca', self.last().args[0])
        await self.section('topup')
        self.assertIn('tidak menerima pembayaran', self.last().args[0])
        await self.ns['show_ai_topup_plan'](self.update, self.ctx, 'starter')
        self.assertIn('tidak menerima pembayaran', self.last().args[0])
        self.ns['_wallet_balance'].assert_not_awaited()
        self.ns['_wallet_recent_transactions'].assert_not_awaited()
        self.assert_no_charge()

    async def test_disabled_runtime_leaves_admin_preview_without_public_access(self):
        self.ctx.application.bot_data.clear()
        await self.ns['show_ai_video'](self.update, self.ctx)
        self.assertIn('belum dibuka', self.query.edit_message_text.await_args.args[0])
        self.update.effective_user.id = USER
        self.update.effective_chat.id = USER
        await self.ns['show_ai_video'](self.update, self.ctx)
        args = self.query.edit_message_text.await_args
        self.assertEqual(callbacks(args.kwargs['reply_markup']), EXPECTED)
        self.assertIn('Admin preview', args.args[0])
        self.assert_no_charge()

class ExtendedUITests(unittest.IsolatedAsyncioTestCase):
    """New feature-specific fixtures, reusing legacy harness helpers."""
    section=LegacyStudioTests.section
    last=LegacyStudioTests.last
    assert_no_charge=LegacyStudioTests.assert_no_charge
    def setUp(self):
        LegacyStudioTests.setUp(self)
        self.flow.builder.extended=True
        from studio_extended_offers import I2V,TRANSFORM,VOICE,ENHANCE
        prices={'fal-ai/flux/schnell':(.003,'megapixels'),'minimax/h3-max-turbo/text-to-video':(.025,'seconds'),
                I2V:(.025,'seconds'),TRANSFORM:(.04,'images'),VOICE:(.06,'1000 characters'),ENHANCE:(.0072,'seconds')}
        self.pricing.exact_price.side_effect=prices.__getitem__
        self.store.money=Decimal('50')
    # Legacy assertions are executed by the parent class with extended=False.
    # Test a photo journey without Telegram, fal, or production database I/O.
    async def test_photo_then_prompt_quote_no_debit(self):
        await self.section('image_to_video')
        self.assertIn('MiniMax',self.last().args[0])
        await ui.callback(self.update,self.ctx,'studio_pilot:i2v:source')
        self.assertEqual(self.ctx.user_data['berry_studio_prompt']['stage'],'photo')
        self.update.message.photo=[NS(file_size=10,file_id='fixture')]
        f=NS(download_as_bytearray=AsyncMock(return_value=b'\xff\xd8hello\xff\xd9'))
        self.ctx.bot=NS(get_file=AsyncMock(return_value=f))
        from unittest.mock import patch
        signed="https://gtqthdxltczovkiuoyyr.supabase.co/storage/v1/object/sign/berry-studio-inputs/"+self.store.tenant_id+"/"+str(uuid4())+".jpg?token=fixture"
        with patch.object(ui,"upload_photo",return_value=signed):
            self.assertTrue(await ui.accept_photo(self.update,self.ctx))
        self.update.message.text='Animate slowly'
        self.assertTrue(await ui.prompt(self.update,self.ctx))
        t=next(iter(self.store.tickets.values()))
        self.assertEqual(t['payload']['quote']['tool_key'],'i2v')
        self.assertEqual(t['payload']['arguments']['image_url'],signed)
        self.assert_no_charge()
    async def test_receipt_never_photo_source(self):
        await ui.callback(self.update,self.ctx,'studio_pilot:transform:1:1')
        self.ctx.user_data['pending_receipt']='BTfixture'
        self.assertFalse(await ui.accept_photo(self.update,self.ctx))
        self.assert_no_charge()
    async def test_voice_and_storyboard_routes(self):
        for kind,ratio in [('voice','Malay'),('storyboard','1:1')]:
            await self.section(kind)
            self.assertIn('Mula',self.last().kwargs['reply_markup'].inline_keyboard[0][0].text)
            await ui.callback(self.update,self.ctx,f'studio_pilot:{kind}:{ratio}')
            self.update.update_id+=1
            self.assertTrue(await ui.prompt(self.update,self.ctx))
        self.assertEqual({x['payload']['quote']['tool_key'] for x in self.store.tickets.values()},{'voice','storyboard'})
        self.assert_no_charge()
