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


async def menu(update,context):
    flow=available(update,context)
    if not flow: return False
    context.user_data.pop('berry_studio_prompt',None)
    try:
        balance=await asyncio.to_thread(flow.worker.store.balance,update.effective_user.id)
        label=f'{balance*1250:,.2f}'.rstrip('0').rstrip('.')
    except Exception: label='Tidak tersedia'
    rows=[[('🖼️ AI Image · FLUX','studio_pilot:image'),('🎬 AI Video · MiniMax 10s','studio_pilot:video')]]
    if flow.customer_mode:
        try: modes=await asyncio.to_thread(flow.available_modes)
        except Exception: modes=()
        ready=bool(modes)
        heading='🍓 BERRY AI STUDIO — UJIAN PEMILIK PRODUCTION' if flow.owner_only else '🍓 BERRY AI STUDIO'
        if ready:
            options={'image':('🖼️ AI Image · FLUX','studio_pilot:image'),'video':('🎬 AI Video · MiniMax 10s','studio_pilot:video')}
            rows=[[options[k] for k in modes]]
            rows.append([('💳 Top Up Berry Credits','ai_studio:topup'),('💰 Wallet / History','ai_studio:wallet')])
            intro='Baki: '+label+' Berry Credits\nPilih generation yang tersedia. Harga ditunjukkan sebelum anda sahkan.'
            if len(modes)<2: intro+='\nSesetengah generation dijeda kerana had kapasiti.'
        else:
            rows=[[('💰 Wallet / History','ai_studio:wallet')]]
            intro='Baki: '+label+' Berry Credits\nGeneration baharu dijeda buat sementara. Job sedia ada tetap diproses.'

    else:
        heading='🍓 BERRY AI STUDIO — UJIAN PEMILIK'
        intro='Baki staging: '+label+' Berry Credits\nPilih jenis generation. Tiada kaitan dengan baki pelanggan produksi.'
    rows.append([('🏠 Home','home')])
    await send(update,heading+'\n'+intro,rows)
    return True


async def callback(update,context,data):
    flow=available(update,context)
    if not flow:
        await update.callback_query.answer('AI Studio belum tersedia.',show_alert=True);return
    if context.user_data.get('pending_receipt'):
        await send(update,'Selesaikan resit pembayaran dahulu.',[[('🏠 Home','home')]]);return
    pieces=data.split(':')
    if len(pieces)==2 and pieces[1] in ('image','video'):
        kind=pieces[1];ratios=('1:1','16:9','9:16') if kind=='image' else ('16:9','9:16')
        await send(update,'Pilih nisbah '+kind+':',[[ (ratio,f'studio_pilot:{kind}:{ratio}') ] for ratio in ratios]+[[('⬅️ Studio','ai_video')]])
    elif len(pieces)>=3 and pieces[1] in ('image','video'):
        kind=pieces[1];ratio=':'.join(pieces[2:]);allowed=('1:1','16:9','9:16') if kind=='image' else ('16:9','9:16')
        if ratio not in allowed:return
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
