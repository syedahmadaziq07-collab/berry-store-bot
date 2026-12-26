"""Telegram integration for the isolated, owner-only AI Studio runtime pilot."""
import asyncio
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


def install(app,env,owner,bot_token):
    if env('BERRY_STUDIO_PILOT_ENABLED')!='true': return None
    # No fallback to production tenant/service key. All four staging values
    # must be explicitly supplied to the running Telegram service.
    url=env('BERRY_STUDIO_STAGING_URL').rstrip('/')
    key=env('BERRY_STUDIO_STAGING_SERVICE_KEY')
    tenant=env('BERRY_STUDIO_STAGING_TENANT_ID')
    budget=env('BERRY_STUDIO_STAGING_BUDGET_ID')
    if url!=STAGING_URL or not key or not tenant or not budget or not owner or not env('FAL_KEY'):
        raise JobError('Missing isolated studio pilot configuration')
    if app.job_queue is None: raise JobError('Studio recovery job queue required')
    ops=OperationalCosts(Decimal(env('BERRY_AI_PAYMENT_FEE_FRACTION')),Decimal(env('BERRY_AI_FIXED_COST_MYR')))
    fx=FXRateProvider(buffer_fraction=Decimal(env('BERRY_AI_FX_BUFFER') or '0.02'))
    builder=StudioOfferBuilder(VerifiedFalPricing(env('FAL_KEY')),fx.get_rate,ops)
    delivery=MediaDelivery(TelegramImageDelivery(bot_token),TelegramVideoDelivery(bot_token))
    worker=MyrVideoWorker(MyrVideoJobStore(url,key,tenant),FalProvider(env('FAL_KEY')),delivery,budget_id=budget,allow_external=True)
    flow=StudioController(worker,builder,owner_id=owner)
    app.bot_data['berry_studio_pilot']=flow
    app.job_queue.run_repeating(recovery,interval=15,first=5,name='berry_studio_pilot_recovery')
    return flow


def available(update,context):
    flow=getattr(getattr(context,'application',None),'bot_data',{}).get('berry_studio_pilot')
    u=getattr(update,'effective_user',None); c=getattr(update,'effective_chat',None)
    return flow if flow and u and c and u.id==flow.owner_id and c.type=='private' and c.id==u.id else None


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
        balance=await asyncio.to_thread(flow.worker.store.balance,flow.owner_id)
        label=f'{balance*1250:,.2f}'.rstrip('0').rstrip('.')
    except Exception: label='Tidak tersedia'
    await send(update,'🍓 BERRY AI STUDIO — UJIAN PEMILIK\nBaki staging: '+label+' Berry Credits\nPilih jenis generation. Tiada kaitan dengan baki pelanggan produksi.',[
        [('🖼️ Image · FLUX','studio_pilot:image'),('🎬 Video · MiniMax 10s','studio_pilot:video')],
        [('🏠 Home','home')]])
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
    elif len(pieces)==3 and pieces[1] in ('confirm','cancel'):
        try:
            result=await asyncio.to_thread(getattr(flow,pieces[1]),flow.owner_id,pieces[2])
            state=(result.get('job') or {}).get('state',result.get('state'))
            messages={'queued':'⏳ Sedang menjana. Hasil akan dihantar automatik.', 'delivered':'✅ Hasil sudah dihantar.', 'cancelled':'✅ Dibatalkan.', 'refunded':'✅ Kredit dipulangkan; tiada submission baharu.', 'submission_unknown':'⚠️ Submission perlu semakan. Tiada percubaan kedua automatik.', 'delivery_unknown':'⚠️ Penghantaran perlu semakan. Tiada penghantaran berganda.'}
            await send(update,messages.get(state,'⏳ Job direkod; status: '+str(state)),[[('🍓 Studio','ai_video')]])
        except Exception:
            await send(update,'⚠️ Tindakan belum disahkan. Semak status tiket yang sama; jangan buat pesanan berganda.',[[('🍓 Studio','ai_video')]])


async def prompt(update,context):
    state=context.user_data.pop('berry_studio_prompt',None)
    if not state:return False
    flow=available(update,context); text=(update.message.text or '').strip()
    if not flow or text=='🏠 Home' or context.user_data.get('pending_receipt'):return False
    try:
        t=await asyncio.to_thread(flow.prepare,flow.owner_id,update.update_id,state['kind'],text,state['ratio'])
        p=t['payload'];q=p['quote'];ident=t['ticket_id']
        await send(update,f"{p['label']}\nHarga: {q['credits']:,} Berry Credits (RM{q['debit_cents']/100:.2f})\nQuote sah 5 minit. Confirm akan debit wallet staging dan menghantar satu job fal.",[[('✅ Confirm','studio_pilot:confirm:'+ident),('❌ Cancel','studio_pilot:cancel:'+ident)]])
    except Exception:
        await send(update,'⚠️ Harga, baki atau sambungan belum dapat disahkan. Tiada debit.',[[('🍓 Studio','ai_video')]])
    return True


async def recovery(context):
    flow=context.application.bot_data.get('berry_studio_pilot')
    if flow:
        await asyncio.to_thread(flow.recover_once)
