"""Telegram integration for budget-capped customer Studio and isolated owner pilot."""
import asyncio
import logging
from decimal import Decimal
from telegram import InlineKeyboardButton,InlineKeyboardMarkup
from ai_pricing_engine import OperationalCosts
from fal_pricing import VerifiedFalPricing
from fal_provider import FalProvider
from fx_rate_provider import FXRateProvider
from studio_runtime import StudioController,StudioOfferBuilder,MediaDelivery
from telegram_image_delivery import TelegramImageDelivery
from telegram_video_delivery import TelegramVideoDelivery
from video_myr_worker import MyrVideoJobStore,MyrVideoWorker,JobError

STAGING_URL='https://cirsdvkfkvypprnmyykk.supabase.co'
PRODUCTION_URL='https://gtqthdxltczovkiuoyyr.supabase.co'
log=logging.getLogger(__name__)


def install(app,env,owner,bot_token):
    pilot=env('BERRY_STUDIO_PILOT_ENABLED')=='true'
    customers=env('BERRY_STUDIO_CUSTOMERS_ENABLED')=='true'
    production_owner_only=env('BERRY_STUDIO_PRODUCTION_OWNER_ONLY')=='true'
    if not pilot and not customers: return None
    if pilot and customers: raise JobError('Studio modes are mutually exclusive')
    if customers:
        url=(env('SUPABASE_URL') or '').rstrip('/')
        key=env('SUPABASE_SERVICE_KEY')
        tenant=env('TENANT_ID')
        budget=env('BERRY_STUDIO_CUSTOMER_BUDGET_ID')
        expected=PRODUCTION_URL
    else:
        url=(env('BERRY_STUDIO_STAGING_URL') or '').rstrip('/')
        key=env('BERRY_STUDIO_STAGING_SERVICE_KEY')
        tenant=env('BERRY_STUDIO_STAGING_TENANT_ID')
        budget=env('BERRY_STUDIO_STAGING_BUDGET_ID')
        expected=STAGING_URL
    if url!=expected or not key or not tenant or not budget or not owner or not env('FAL_KEY'):
        raise JobError('Missing isolated Studio mode configuration')
    if app.job_queue is None: raise JobError('Studio recovery job queue required')
    ops=OperationalCosts(Decimal(env('BERRY_AI_PAYMENT_FEE_FRACTION')),Decimal(env('BERRY_AI_FIXED_COST_MYR')))
    fx=FXRateProvider(buffer_fraction=Decimal(env('BERRY_AI_FX_BUFFER') or '0.02'),
                      ecb_fallback=True,ecb_snapshot=env('BERRY_AI_FX_ECB_SNAPSHOT'))
    builder=StudioOfferBuilder(VerifiedFalPricing(env('FAL_KEY')),fx.get_rate,ops)
    delivery=MediaDelivery(TelegramImageDelivery(bot_token),TelegramVideoDelivery(bot_token))
    worker=MyrVideoWorker(MyrVideoJobStore(url,key,tenant),FalProvider(env('FAL_KEY')),delivery,budget_id=budget,allow_external=True,budget_scope="customer" if customers else "test")
    flow=StudioController(worker,builder,owner_id=owner,customer_mode=customers,owner_only=production_owner_only)
    app.bot_data['berry_studio_pilot']=flow
    app.job_queue.run_repeating(recovery,interval=15,first=5,name='berry_studio_pilot_recovery')
    if customers:
        app.job_queue.run_repeating(readiness,interval=60,first=7,name='berry_studio_readiness')
    return flow


def available(update,context):
    flow=getattr(getattr(context,'application',None),'bot_data',{}).get('berry_studio_pilot')
    u=getattr(update,'effective_user',None); c=getattr(update,'effective_chat',None)
    if not flow or not u or not c or c.type!='private' or c.id!=u.id: return None
    try: flow.authorize(u.id,True)
    except JobError: return None
    return flow


def markup(rows): return InlineKeyboardMarkup([[InlineKeyboardButton(label,callback_data=data) for label,data in row] for row in rows])


async def send(update,text,rows):
    q=update.callback_query
    if q:
        await q.message.reply_text(text,reply_markup=markup(rows))
    else: await update.message.reply_text(text,reply_markup=markup(rows))


BACK = [('⬅️ Back to AI Studio', 'ai_video')]
RATIOS = {'image': ('1:1', '16:9', '9:16'), 'video': ('16:9', '9:16')}


async def _modes(flow):
    # Read-only probe. Fail closed when pricing/FX or budget is unavailable.
    try:
        return await asyncio.to_thread(flow.available_modes)
    except Exception:
        return ()


async def _balance_label(flow, user_id):
    try:
        balance = Decimal(str(await asyncio.to_thread(flow.worker.store.balance, user_id)))
        if not balance.is_finite() or balance < 0:
            raise ValueError('Invalid balance')
        return f'{balance * 1250:,.2f}'.rstrip('0').rstrip('.') + ' Berry Credits'
    except Exception:
        return 'Tidak tersedia'


async def menu(update, context, keyboard):
    """Render the original keyboard, without exposing any extra capability."""
    flow = available(update, context)
    if not flow:
        return False
    for key in ('berry_studio_prompt', 'ai_video_flow', 'ai_image_flow', 'ai_quote_flow'):
        context.user_data.pop(key, None)
    balance = await _balance_label(flow, update.effective_user.id)
    modes = await _modes(flow)
    scope = ('Wallet staging — ujian pemilik' if not flow.customer_mode else
             'Wallet production — ujian pemilik' if flow.owner_only else 'Wallet Berry Credits')
    mode_label = 'tersedia' if flow.customer_mode else 'mod ujian'
    status = (f'{scope}\n'
              f'🎬 Video: {mode_label if "video" in modes else "dijeda"}\n'
              f'🖼️ Image: {mode_label if "image" in modes else "dijeda"}\n'
              'Pilihan lain: tekan untuk lihat status.\n\n')
    from berry_menu_visuals import ai_studio_message
    text = ai_studio_message(balance=balance, wallet_status=status,
                             footer='Harga sebelum Confirm. Tiada caj untuk membuka menu.')
    q = update.callback_query
    if q:
        try:
            await q.edit_message_text(text, reply_markup=keyboard, parse_mode='HTML')
        except Exception:
            await q.message.reply_text(text, reply_markup=keyboard, parse_mode='HTML')
    else:
        await update.message.reply_text(text, reply_markup=keyboard, parse_mode='HTML')
    return True


async def section(update, context, name, flow):
    """Route supported legacy sections; leave informational pages to bot.py."""
    if name in ('video', 'image'):
        context.user_data.pop('berry_studio_prompt', None)
        if context.user_data.get('pending_receipt'):
            await send(update, 'Selesaikan resit pembayaran dahulu.', [BACK])
            return True
        ready = name in await _modes(flow)
        if name == 'video':
            title = '🎬 VIDEO STUDIO\n━━━━━━━━━━━━━━━━━━\nMiniMax Turbo · 10s · 480P · tanpa audio'
            rows = [[('✍️ Teks → Video' + ('' if ready else ' · Dijeda'), 'studio_pilot:video')],
                    [('📷 Gambar → Video · Belum tersedia', 'ai_studio:image_to_video')]]
        else:
            title = '🖼️ IMAGE STUDIO\n━━━━━━━━━━━━━━━━━━\nFLUX Schnell · 1 gambar'
            rows = [[('✍️ Teks → Gambar' + ('' if ready else ' · Dijeda'), 'studio_pilot:image')]]
        status = 'Pilih input. Harga disemak sebelum Confirm.' if ready else 'Generation dijeda; tiada caj.'
        await send(update, title + '\n\n' + status, rows + [BACK])
        return True
    if name == 'image_to_video':
        await send(update, '🚧 Gambar → Video belum disokong oleh runtime ini. Tiada caj.',
                   [[('⬅️ Video Studio', 'ai_studio:video')], BACK])
        return True
    if name == 'wallet':
        scope = 'Wallet Berry Credits' if flow.customer_mode else 'Wallet staging — ujian pemilik'
        balance = await _balance_label(flow, update.effective_user.id)
        rows = [[('📜 Transaction History', 'ai_studio:transactions')],
                [('💳 Lihat Top Up Plans', 'ai_studio:topup')]]
        await send(update, f'💰 MY WALLET\n{scope}\nYour Balance: {balance}', rows + [BACK])
        return True
    if name == 'transactions' and not flow.customer_mode:
        await send(update, '🚧 Sejarah transaksi staging belum tersedia; wallet production tidak dibaca.', [BACK])
        return True
    if name == 'topup':
        if not flow.customer_mode:
            await send(update, '🔒 Wallet staging tidak menerima pembayaran sebenar.', [BACK])
            return True
        if not await _modes(flow):
            await send(update, '⚠️ Top Up Studio dijeda sementara. Tiada bayaran diterima.', [BACK])
            return True
        # Existing production QR checkout owns its feature flags and approval.
    return False


async def callback(update,context,data):
    flow=available(update,context)
    if not flow:
        await update.callback_query.answer('AI Studio belum tersedia.',show_alert=True);return
    context.user_data.pop('berry_studio_prompt', None)
    if context.user_data.get('pending_receipt'):
        await send(update,'Selesaikan resit pembayaran dahulu.',[[('🏠 Home','home')]]);return
    pieces=data.split(':')
    if len(pieces) >= 2 and pieces[1] in RATIOS:
        if pieces[1] not in await _modes(flow):
            await send(update, '⚠️ Generation dijeda. Tiada debit.', [BACK])
            return
    if len(pieces)==2 and pieces[1] in RATIOS:
        kind=pieces[1];ratios=RATIOS[kind]
        await send(update,'Pilih nisbah '+kind+':',[[ (ratio,f'studio_pilot:{kind}:{ratio}') ] for ratio in ratios]+[[('⬅️ Studio','ai_video')]])
    elif len(pieces)==4 and pieces[1] in RATIOS:
        kind=pieces[1];ratio=':'.join(pieces[2:])
        if ratio not in RATIOS[kind]:
            await send(update,'⚠️ Nisbah tidak disokong. Tiada debit.',[BACK]);return
        context.user_data['berry_studio_prompt']={'kind':kind,'ratio':ratio}
        await send(update,'Hantar prompt teks (1–1500 aksara). Harga dipaparkan sebelum Confirm.',[[('⬅️ Studio','ai_video')]])
    elif len(pieces)==3 and pieces[1] in ('confirm','cancel','status'):
        try:
            result=await asyncio.to_thread(getattr(flow,pieces[1]),update.effective_user.id,pieces[2])
            state=(result.get('job') or {}).get('state',result.get('state'))
            messages={'queued':'⏳ Sedang menjana. Hasil akan dihantar automatik.', 'delivered':'✅ Hasil sudah dihantar.', 'cancelled':'✅ Dibatalkan.', 'refunded':'✅ Kredit dipulangkan; tiada submission baharu.', 'submission_unknown':'⚠️ Submission perlu semakan. Tiada percubaan kedua automatik.', 'delivery_unknown':'⚠️ Penghantaran perlu semakan. Tiada penghantaran berganda.'}
            await send(update,messages.get(state,'⏳ Job direkod; status: '+str(state)),[[('🔎 Semak status','studio_pilot:status:'+pieces[2])],[('🍓 Studio','ai_video')]])
        except Exception:
            await send(update,'⚠️ Tindakan belum disahkan. Semak status tiket yang sama; jangan buat pesanan berganda.',[[('🔎 Semak status','studio_pilot:status:'+pieces[2])],[('🍓 Studio','ai_video')]])


async def prompt(update,context):
    state=context.user_data.pop('berry_studio_prompt',None)
    if not state:return False
    flow=available(update,context); text=(update.message.text or '').strip()
    if not flow or text=='🏠 Home' or context.user_data.get('pending_receipt'):return False
    if state.get('kind') not in await _modes(flow):
        await send(update, '⚠️ Generation dijeda. Tiada debit.', [BACK])
        return True
    try:
        t=await asyncio.to_thread(flow.prepare,update.effective_user.id,update.update_id,state['kind'],text,state['ratio'])
        p=t['payload'];q=p['quote'];ident=t['ticket_id']
        wallet='wallet Berry Credits' if flow.customer_mode else 'wallet staging'
        await send(update,f"{p['label']}\nHarga: {q['credits']:,} Berry Credits (RM{q['debit_cents']/100:.2f})\nQuote sah 5 minit. Confirm akan debit {wallet} dan menghantar satu job.",[[('✅ Confirm','studio_pilot:confirm:'+ident),('❌ Cancel','studio_pilot:cancel:'+ident)]])
    except JobError as exc:
        if str(exc)=='Insufficient Berry Credits':
            rows=[[('💳 Top Up Berry Credits','ai_studio:topup')]] if flow.customer_mode else []
            await send(update,'⚠️ Baki Berry Credits tidak mencukupi. Tiada debit.',rows+[[('🍓 Studio','ai_video')]])
        else:
            await send(update,'⚠️ Generation belum tersedia. Tiada debit.',[[('🍓 Studio','ai_video')]])
    except Exception:
        await send(update,'⚠️ Harga atau sambungan belum dapat disahkan. Tiada debit.',[[('🍓 Studio','ai_video')]])
    return True


async def recovery(context):
    flow=context.application.bot_data.get('berry_studio_pilot')
    if flow:
        await asyncio.to_thread(flow.recover_once)


async def readiness(context):
    flow=context.application.bot_data.get('berry_studio_pilot')
    if not flow or not flow.customer_mode:return
    try:
        modes,costs=await asyncio.to_thread(flow.readiness_evidence)
        log.info('[AI_STUDIO] runtime readiness verified; maximum verified cost MYR cents: image=%s video=%s; available_modes=%s',costs.get('image'),costs.get('video'),','.join(modes) or 'none')
    except Exception as exc:
        log.warning('[AI_STUDIO] runtime readiness failed: %s',type(exc).__name__)
