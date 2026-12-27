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
from telegram_audio_delivery import TelegramAudioDelivery
from studio_extended_offers import KINDS
from studio_photo_storage import MAX_BYTES as MAX_PHOTO_BYTES, upload as upload_photo, cleanup as cleanup_photos
from studio_community import history, community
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
    builder=StudioOfferBuilder(VerifiedFalPricing(env('FAL_KEY')),fx.get_rate,ops,extended=customers)
    delivery=MediaDelivery(TelegramImageDelivery(bot_token),TelegramVideoDelivery(bot_token),TelegramAudioDelivery(bot_token))
    worker=MyrVideoWorker(MyrVideoJobStore(url,key,tenant),FalProvider(env('FAL_KEY')),delivery,budget_id=budget,allow_external=True,budget_scope="customer" if customers else "test")
    flow=StudioController(worker,builder,owner_id=owner,customer_mode=customers,owner_only=production_owner_only)
    app.bot_data['berry_studio_pilot']=flow
    app.job_queue.run_repeating(recovery,interval=15,first=5,name='berry_studio_pilot_recovery')
    if customers:
        app.job_queue.run_repeating(readiness,interval=60,first=7,name='berry_studio_readiness')
        app.job_queue.run_repeating(photo_cleanup,interval=3600,first=60,name='berry_studio_photo_cleanup')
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
RATIOS = {'image': ('1:1', '16:9', '9:16'), 'video': ('16:9', '9:16'),
          'i2v': ('source',), 'transform': ('1:1','16:9','9:16'),
          'storyboard': ('1:1','16:9','9:16'), 'voice': ('Malay','English')}
LABELS={'video':'Video Studio','image':'Image Studio','i2v':'Gambar → Video','transform':'Transform Photo','voice':'Voice Studio','enhance':'Enhance Video','storyboard':'Storyboard'}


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
    if flow.builder.extended:
        try:
            profile=await asyncio.to_thread(community,flow.worker.store,update.effective_user.id)
            context.user_data['studio_language']=profile['language']
        except Exception: pass
        status += ' · '.join(f'{LABELS[k]}: '+('tersedia' if k in modes else 'dijeda') for k in KINDS)+'\n\n'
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
                    [('📷 Gambar → Video'+('' if 'i2v' in await _modes(flow) else ' · Dijeda'), 'ai_studio:image_to_video')]] if flow.builder.extended else [[('✍️ Teks → Video' + ('' if ready else ' · Dijeda'), 'studio_pilot:video')], [('📷 Gambar → Video · Belum tersedia','ai_studio:image_to_video')]]
        else:
            title = '🖼️ IMAGE STUDIO\n━━━━━━━━━━━━━━━━━━\nFLUX Schnell · 1 gambar'
            rows = [[('✍️ Teks → Gambar' + ('' if ready else ' · Dijeda'), 'studio_pilot:image')]]
        status = 'Pilih input. Harga disemak sebelum Confirm.' if ready else 'Generation dijeda; tiada caj.'
        await send(update, title + '\n\n' + status, rows + [BACK])
        return True
    if flow.builder.extended and name=='guide' and context.user_data.get('studio_language')=='en':
        await send(update,'📖 QUICK GUIDE\nChoose a tool, select available settings, submit the required input, review your price and Confirm only if you agree. Generation uses your Berry Credits and may pause if the budget is exhausted. My Creations shows job status.',[BACK]);return True
    if flow.builder.extended and name in ('image_to_video','transform','voice','enhance','storyboard','history','referral','checkin','leaderboard','language','lang_ms','lang_en','group','tools','youtube','downloader'):
        return await extended_section(update,context,name,flow)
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


async def extended_section(update,context,name,flow):
    user=update.effective_user.id
    if name in ('image_to_video','transform','voice','storyboard','enhance'):
        kind='i2v' if name=='image_to_video' else name
        if context.user_data.get('pending_receipt'):
            await send(update,'Selesaikan resit pembayaran dahulu.',[BACK]);return True
        if kind not in await _modes(flow):
            await send(update,'⚠️ '+LABELS[kind]+' dijeda; tiada caj.',[BACK]);return True
        if kind=='enhance':
            try: rows=await asyncio.to_thread(history,flow.worker.store,user)
            except Exception: await send(update,'⚠️ Sejarah belum dapat dibaca.',[BACK]);return True
            opts=[[('🎬 '+r['created_at'][:10]+' · '+r['job_id'][:8],'studio_pilot:enhance:'+r['job_id'])] for r in rows if r.get('can_enhance')]
            await send(update,'⬆️ ENHANCE VIDEO · 1080p, 30fps\nPilih video 10 saat yang pernah berjaya dihantar dari Studio. Harga disemak sebelum Confirm.'+('' if opts else '\nBelum ada video yang layak.'),opts+[BACK]);return True
        desc={'i2v':'MiniMax Turbo · 10s, 480P, tanpa audio. Gambar menentukan ratio.',
              'transform':'FLUX Kontext · edit gambar menggunakan arahan teks.',
              'voice':'MiniMax Speech Turbo · suara sintetik preset, MP3; BM/English.',
              'storyboard':'FLUX · satu gambar storyboard 6 panel, bukan enam fail berasingan.'}[kind]
        await send(update,LABELS[kind]+'\n'+desc+'\nHarga selepas input. Tiada caj sebelum Confirm.',[[('➡️ Mula','studio_pilot:'+kind)],BACK]);return True
    if name=='history':
        try:
            rows=await asyncio.to_thread(history,flow.worker.store,user)
            opts=[[((LABELS.get(r['kind'],r['kind'])+' · '+r['state']+' · '+r['created_at'][:10])[:60],'studio_pilot:detail:'+r['job_id'])] for r in rows]
            await send(update,'📁 MY CREATIONS\n20 job terbaru milik akaun anda. Pilih untuk lihat status atau buka hasil yang masih tersedia.'+('' if opts else '\nBelum ada generation.'),opts+[BACK])
        except Exception: await send(update,'⚠️ Sejarah belum dapat dibaca. Cuba lagi.',[BACK])
        return True
    if name=='group':
        await update.callback_query.message.reply_text('💬 Komuniti Berry Store — channel rasmi.',reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton('📢 Join Berry Store',url='https://t.me/berrystorrel')],[InlineKeyboardButton(BACK[0][0],callback_data=BACK[0][1])]]))
        return True
    if name=='tools':
        await send(update,'🧰 MORE TOOLS',[[('📺 Video Clipper','ai_studio:youtube'),('📥 My Media','ai_studio:downloader')],[('🎉 Weekly Check-in','ai_studio:checkin'),('🏆 Leaderboard','ai_studio:leaderboard')],[('🌐 Language','ai_studio:language'),('💬 Join Community','ai_studio:group')],BACK])
        return True
    if name=='downloader':
        # Only owned Studio outputs; never fetch arbitrary social-platform URLs.
        await send(update,'📥 MY MEDIA\nBuka atau simpan hasil AI yang anda sendiri jana di Berry Studio. Pautan platform luar tidak disokong.',[[('📁 My Creations','ai_studio:history')],BACK]);return True
    if name=='youtube':
        try:
            rows=await asyncio.to_thread(history,flow.worker.store,user)
            opts=[[('🎬 '+r['created_at'][:10]+' · '+r['job_id'][:8],'studio_pilot:clipmenu:'+r['job_id'])] for r in rows if r.get('can_enhance')]
            await send(update,'📺 VIDEO CLIPPER\nPotong video senyap hasil Studio anda kepada klip 5 saat. Tiada caj kredit. Tidak menerima pautan luar.'+('' if opts else '\nBelum ada video yang layak.'),opts+[BACK])
        except Exception: await send(update,'⚠️ Sejarah belum dapat dibaca.',[BACK])
        return True
    try:
        action={'checkin':'checkin','leaderboard':'leaderboard','lang_ms':'language','lang_en':'language'}.get(name,'view')
        val={'lang_ms':'ms','lang_en':'en'}.get(name,'')
        result=await asyncio.to_thread(community,flow.worker.store,user,action,val)
        if name=='referral':
            me=await context.bot.get_me()
            url='https://t.me/'+me.username+'?start=ref_'+str(user)
            await send(update,'🎁 REFERRAL\nKongsi link jemputan ini:\n'+url+'\nJumlah jemputan baru: '+str(result['referrals'])+'\nTiada bonus kredit automatik.',[BACK])
        elif name=='checkin':
            await send(update,('🎉 Check-in minggu ini berjaya!' if result['added'] else '✅ Anda sudah check-in minggu ini.')+'\nJumlah minggu: '+str(result['checkins'])+'\nCheck-in tidak menambah atau menolak kredit.',[BACK])
        elif name=='leaderboard':
            lines=[f"#{x['place']} · "+('Anda' if x['you'] else 'Creator')+f" · {x['count']} minggu" for x in result['ranking']]
            await send(update,'🏆 LEADERBOARD CHECK-IN\n'+('\n'.join(lines) or 'Belum ada check-in.'),[BACK])
        else:
            context.user_data['studio_language']=result['language']
            await send(update,('🌐 Language: English' if result['language']=='en' else '🌐 Bahasa: Melayu')+'\nPilihan bahasa panduan Studio / Studio guide language.',[[('🇲🇾 Bahasa Melayu','ai_studio:lang_ms'),('🇬🇧 English','ai_studio:lang_en')],BACK])
    except Exception:
        await send(update,'⚠️ Rekod Studio belum dapat disahkan. Cuba lagi.',[BACK])
    return True


async def accept_photo(update,context):
    state=context.user_data.get('berry_studio_prompt')
    if not state or state.get('stage')!='photo': return False
    if context.user_data.get('pending_receipt'):
        context.user_data.pop('berry_studio_prompt',None);return False
    flow=available(update,context)
    if not flow: return False
    if state['kind'] not in await _modes(flow):
        context.user_data.pop('berry_studio_prompt',None)
        await send(update,'⚠️ Generation dijeda. Tiada caj.',[BACK]);return True
    try:
        photo=next(p for p in reversed(update.message.photo) if type(p.file_size) is int and 4<=p.file_size<=MAX_PHOTO_BYTES)
        f=await context.bot.get_file(photo.file_id)
        raw=await f.download_as_bytearray()
        from time import monotonic
        last=context.user_data.get('studio_last_upload')
        if last is not None and monotonic()-last<30: raise JobError('Wait before another upload')
        context.user_data['studio_last_upload']=monotonic()
        source=await asyncio.to_thread(upload_photo,flow.worker.store,raw)
        state.update(stage='text',source=source)
        await send(update,'Gambar diterima. Hantar arahan teks sekarang. Harga akan dipaparkan.',[BACK])
    except Exception:
        await send(update,'⚠️ Gambar tidak dapat dibaca. Cuba hantar foto biasa, bukan dokumen. Tiada debit.',[BACK])
    return True


async def quote_reply(update,context,flow,kind,text,ratio,source=None,source_ticket=None):
    try:
        t=await asyncio.to_thread(flow.prepare,update.effective_user.id,update.update_id,kind,text,ratio,source,source_ticket)
        p=t['payload'];q=p['quote'];ident=t['ticket_id']
        wallet='wallet Berry Credits' if flow.customer_mode else 'wallet staging'
        await send(update,f"{p['label']}\nHarga: {q['credits']:,} Berry Credits (RM{q['debit_cents']/100:.2f})\nQuote sah 5 minit. Confirm akan debit {wallet} dan menghantar satu job.",[[('✅ Confirm','studio_pilot:confirm:'+ident),('❌ Cancel','studio_pilot:cancel:'+ident)]])
    except JobError as exc:
        if str(exc)=='Insufficient Berry Credits':
            rows=[[('💳 Top Up Berry Credits','ai_studio:topup')]] if flow.customer_mode else []
            await send(update,'⚠️ Baki Berry Credits tidak mencukupi. Tiada debit.',rows+[BACK])
        else: await send(update,'⚠️ Generation belum tersedia. Tiada debit.',[BACK])
    except Exception: await send(update,'⚠️ Harga atau sambungan belum dapat disahkan. Tiada debit.',[BACK])


async def callback(update,context,data):
    flow=available(update,context)
    if not flow:
        await update.callback_query.answer('AI Studio belum tersedia.',show_alert=True);return
    context.user_data.pop('berry_studio_prompt', None)
    if context.user_data.get('pending_receipt'):
        await send(update,'Selesaikan resit pembayaran dahulu.',[[('🏠 Home','home')]]);return
    pieces=data.split(':')
    if flow.builder.extended and len(pieces)==3 and pieces[1] in ('clipmenu','clip0','clip5'):
        try:
            t=await asyncio.to_thread(flow.status,update.effective_user.id,pieces[2]); j=t.get('job') or {}
            if j.get('state')!='delivered' or j.get('quote',{}).get('tool_key') not in ('video','i2v') or j.get('arguments',{}).get('duration')!=10:
                raise JobError('No owned source video')
            if pieces[1]=='clipmenu':
                await send(update,'Pilih bahagian klip 5 saat.',[[('0–5s','studio_pilot:clip0:'+pieces[2]),('5–10s','studio_pilot:clip5:'+pieces[2])],BACK])
                return
            from time import monotonic
            last=context.user_data.get('studio_last_clip')
            if last is not None and monotonic()-last<60: await send(update,'Tunggu sebelum buat klip seterusnya.',[BACK]);return
            context.user_data['studio_last_clip']=monotonic()
            from studio_clip import clip
            from io import BytesIO
            data=await asyncio.to_thread(clip,j['result_url'],0 if pieces[1]=='clip0' else 5)
            buf=BytesIO(data);buf.name='berry-clip.mp4'
            await context.bot.send_video(chat_id=update.effective_user.id,video=buf,caption='Berry Studio · 5 saat · Tiada caj kredit')
        except Exception: await send(update,'⚠️ Klip tidak dapat dihasilkan. Tiada caj.',[BACK])
        return
    if flow.builder.extended and len(pieces)==3 and pieces[1]=='detail':
        try:
            t=await asyncio.to_thread(flow.status,update.effective_user.id,pieces[2]); j=t.get('job') or {}
            rows=[[('🔎 Semak status','studio_pilot:detail:'+pieces[2])],BACK]
            if j.get('state')=='delivered' and j.get('result_url'):
                from video_myr_worker import trusted_result_url
                url=trusted_result_url(j['result_url'])
                await update.callback_query.message.reply_text('Job: '+pieces[2]+'\nStatus: delivered\nPautan provider mungkin luput; simpan hasil asal anda.',reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton('📥 Buka hasil',url=url)],[InlineKeyboardButton(BACK[0][0],callback_data=BACK[0][1])]]))
            else: await send(update,'Status: '+str(j.get('state',t.get('state'))),rows)
        except Exception: await send(update,'⚠️ Job tidak tersedia untuk akaun ini.',[BACK])
        return
    if flow.builder.extended and len(pieces)==3 and pieces[1]=='enhance':
        if 'enhance' not in await _modes(flow):
            await send(update,'⚠️ Enhance dijeda. Tiada debit.',[BACK]);return
        await quote_reply(update,context,flow,'enhance','Enhance approved Studio video','1080p',source_ticket=pieces[2]);return
    if len(pieces) >= 2 and pieces[1] in RATIOS:
        if pieces[1] not in await _modes(flow):
            await send(update, '⚠️ Generation dijeda. Tiada debit.', [BACK])
            return
    if len(pieces)==2 and pieces[1] in RATIOS:
        kind=pieces[1];ratios=RATIOS[kind]
        await send(update,'Pilih nisbah '+kind+':',[[ (ratio,f'studio_pilot:{kind}:{ratio}') ] for ratio in ratios]+[[('⬅️ Studio','ai_video')]])
    elif len(pieces) in (3,4) and pieces[1] in RATIOS:
        kind=pieces[1];ratio=':'.join(pieces[2:])
        if ratio not in RATIOS[kind]:
            await send(update,'⚠️ Nisbah tidak disokong. Tiada debit.',[BACK]);return
        context.user_data['berry_studio_prompt']={'kind':kind,'ratio':ratio}
        if kind in ('i2v','transform'):
            context.user_data['berry_studio_prompt']['stage']='photo'
            await send(update,'Hantar foto milik anda (maksimum 2 MB) sebagai gambar Telegram. Foto disimpan sementara dalam storan persendirian, dan dihantar ke fal hanya jika Confirm. Jangan hantar gambar sensitif.',[BACK])
        else:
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
    if state.get('stage')=='photo':
        context.user_data['berry_studio_prompt']=state
        await send(update,'Hantar foto dahulu, bukan teks.',[BACK]);return True
    await quote_reply(update,context,flow,state['kind'],text,state['ratio'],state.get('source'))
    return True


async def photo_cleanup(context):
    flow=context.application.bot_data.get('berry_studio_pilot')
    if flow and flow.customer_mode:
        try: await asyncio.to_thread(cleanup_photos,flow.worker.store)
        except Exception: log.warning('[AI_STUDIO] photo cleanup unavailable')


async def recovery(context):
    flow=context.application.bot_data.get('berry_studio_pilot')
    if flow:
        await asyncio.to_thread(flow.recover_once)


async def readiness(context):
    flow=context.application.bot_data.get('berry_studio_pilot')
    if not flow or not flow.customer_mode:return
    try:
        modes,costs=await asyncio.to_thread(flow.readiness_evidence)
        log.info('[AI_STUDIO] runtime readiness verified; maximum verified cost MYR cents: %s; available_modes=%s',costs,','.join(modes) or 'none')
    except Exception as exc:
        log.warning('[AI_STUDIO] runtime readiness failed: %s',type(exc).__name__)
