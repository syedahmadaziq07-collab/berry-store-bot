"""One owner-authorized production smoke test: real wallet, queue and delivery.

Run ID and ticket IDs are deterministic so a restart/repeated command cannot
create a second charge. No bypass of normal checkout, cost verification,
customer cap, reconciliation or owner identity. The command expires on the
authorized test date (Malaysia time).
"""
import asyncio
import logging
from datetime import datetime, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo
import httpx
from video_myr_worker import JobError, telegram_job_id, trusted_result_url
from studio_photo_storage import upload, MAX_BYTES

log=logging.getLogger(__name__)
TEST_DATE='2026-12-28'
# Dedicated namespace, far outside Telegram-generated update IDs, deterministic
# for this one explicitly approved test.
TEST_UPDATE_BASE=8202612280000000
MAX_COST_CENTS=600
MAX_DEBIT_CENTS=1500
MODES=(
    ('image','A crisp cheerful strawberry-shaped ceramic sculpture on a plain white studio background, original design, no text','1:1'),
    ('video','A small paper boat slowly drifting across a calm blue water surface, bright daylight, original silent clip','16:9'),
    ('i2v','Slow cinematic camera orbit around the strawberry sculpture, gentle motion','source'),
    ('transform','Keep the sculpture shape and change the background to pastel sage green','1:1'),
    ('voice','Selamat datang ke Berry AI Studio. Ini ialah ujian suara dalam bahasa Melayu.','Malay'),
    ('enhance','Enhance approved Studio video','1080p'),
    ('storyboard','An original paper boat sets off, glides along a river and arrives beside a little garden','1:1'),
)
PROBE='https://v3.fal.media/files/probe.jpg'
DONE={'delivered'}
STOP={'refunded','submission_unknown','delivery_unknown','cancelled'}

def allowed(update,flow):
    u=getattr(update,'effective_user',None);c=getattr(update,'effective_chat',None)
    if not flow or not flow.customer_mode or flow.owner_only or not u or not c:
        return False
    return (u.id==flow.owner_id and c.id==u.id and c.type=='private'
            and datetime.now(ZoneInfo('Asia/Kuala_Lumpur')).date().isoformat()==TEST_DATE)

def ticket_id(flow,idx):
    if type(idx) is not int or not 0<=idx<len(MODES): raise JobError('Invalid verification step')
    return telegram_job_id(flow.worker.store.tenant_id,TEST_UPDATE_BASE+idx)

def evidence(flow):
    out=[]
    for kind,prompt,ratio in MODES:
        source=PROBE if kind in ('i2v','transform','enhance') else None
        q,_,_,_=flow.builder(kind,prompt,ratio,source)
        out.append(q)
    return out

def read_ticket(flow,idx):
    try: return flow.status(flow.owner_id,ticket_id(flow,idx))
    except (JobError,KeyError): return None

def validate_ticket(ticket,idx):
    if not ticket:return
    p=ticket.get('payload',{});q=p.get('quote',{})
    kind,prompt,ratio=MODES[idx]
    if q.get('tool_key')!=kind or p.get('prompt')!=prompt or p.get('ratio')!=ratio:
        raise JobError('Verification ticket mismatch')
    if not all(type(q.get(k)) is int and q[k]>0 for k in ('all_in_cost_cents','debit_cents')):
        raise JobError('Verification ticket cost missing')

def preflight(flow):
    quotes=evidence(flow)
    existing=[read_ticket(flow,i) for i in range(len(MODES))]
    cost=debit=new_cost=new_debit=0
    for i,t in enumerate(existing):
        validate_ticket(t,i)
        q=t['payload']['quote'] if t else quotes[i]
        cost+=q['all_in_cost_cents'];debit+=q['debit_cents']
        if not t or t.get('state')=='pending':
            new_cost+=q['all_in_cost_cents'];new_debit+=q['debit_cents']
    if not (0<cost<=MAX_COST_CENTS and 0<debit<=MAX_DEBIT_CENTS):
        raise JobError('Approved test cap would be exceeded')
    if new_cost>flow.remaining() or Decimal(new_debit)>flow.worker.store.balance(flow.owner_id)*100:
        raise JobError('Insufficient owner wallet or production capacity')
    return existing,cost,debit

def photo_source(flow,url):
    url=trusted_result_url(url)
    try:
        with httpx.Client(timeout=30,follow_redirects=False) as client:
            with client.stream('GET',url) as r:
                r.raise_for_status();data=bytearray()
                for chunk in r.iter_bytes(65536):
                    data.extend(chunk)
                    if len(data)>MAX_BYTES: raise JobError('Verification source too large')
        return upload(flow.worker.store,data)
    except (httpx.HTTPError,ValueError):
        raise JobError('Verification source unavailable') from None

def state(ticket):
    return (ticket.get('job') or {}).get('state',ticket['state'])

async def run(update,context,flow):
    user=flow.owner_id; chat=update.effective_chat.id
    async def say(text):
        await context.bot.send_message(chat_id=chat,text=text)
    try:
        existing,cost,debit=await asyncio.to_thread(preflight,flow)
        await say(f'🔬 Ujian pemilik 7 mode bermula. Kos bound RM{cost/100:.2f}; debit kredit bound RM{debit/100:.2f}. Sila jangan mulakan job lain sehingga selesai.')
        image_url=None;source=None
        # Costs already confirmed/previously reserved count toward this run's fixed overall ceiling.
        cumulative_cost=cumulative_debit=0
        for idx,(kind,prompt,ratio) in enumerate(MODES):
            t=await asyncio.to_thread(read_ticket,flow,idx)
            validate_ticket(t,idx)
            if t is not None and state(t) in STOP:
                raise JobError('Previous test held or ended; do not repeat automatically')
            if t is None:
                if kind in ('i2v','transform'):
                    if source is None:
                        if image_url is None: raise JobError('Missing delivered image')
                        source=await asyncio.to_thread(photo_source,flow,image_url)
                t=await asyncio.to_thread(flow.prepare,user,TEST_UPDATE_BASE+idx,kind,prompt,ratio,
                    source if kind in ('i2v','transform') else None,
                    ticket_id(flow,1) if kind=='enhance' else None)
            validate_ticket(t,idx)
            q=t['payload']['quote'];cumulative_cost+=q['all_in_cost_cents'];cumulative_debit+=q['debit_cents']
            if cumulative_cost>MAX_COST_CENTS or cumulative_debit>MAX_DEBIT_CENTS:
                # No debit: pending ticket can be cancelled via normal flow.
                if t['state']=='pending': await asyncio.to_thread(flow.cancel,user,t['ticket_id'])
                raise JobError('Test cap exceeded by new quote')
            if t['state']=='pending':
                await say(f'⏳ {idx+1}/7 {kind}: confirmation test, RM{q["debit_cents"]/100:.2f} Berry Credits.')
                t=await asyncio.to_thread(flow.confirm,user,t['ticket_id'])
            # Recovery already runs every 15 seconds; do not submit/retry
            # unknown jobs or bypass the existing worker's durable claims.
            for _ in range(60):
                s=state(t)
                if s in DONE or s in STOP: break
                await asyncio.sleep(10)
                t=await asyncio.to_thread(flow.status,user,t['ticket_id'])
            s=state(t)
            log.info('[STUDIO_VERIFY] run=%s mode=%s state=%s',TEST_DATE,kind,s)
            if s!='delivered' or not (t.get('job') or {}).get('delivery_id'):
                await say(f'⚠️ Ujian dihentikan pada {kind}: {s}. Tiada auto-repeat atau debit tambahan. Semak My Creations.')
                return
            if kind=='image': image_url=trusted_result_url(t['job']['result_url'])
            await say(f'✅ {idx+1}/7 {kind}: job dan penghantaran Telegram disahkan.')
        log.info('[STUDIO_VERIFY] run=%s all seven delivered; bounded_cost_cents=%d bounded_debit_cents=%d',TEST_DATE,cumulative_cost,cumulative_debit)
        await say(f'✅ Semua 7/7 mode dihantar. Kos bound RM{cumulative_cost/100:.2f}, debit kredit RM{cumulative_debit/100:.2f}. Lihat My Creations.')
    except Exception as exc:
        log.warning('[STUDIO_VERIFY] run=%s stopped type=%s',TEST_DATE,type(exc).__name__)
        await say('⚠️ Ujian dihentikan sebelum job berikutnya. Semak My Creations dan log; tiada percubaan berulang automatik.')
    finally:
        context.application.bot_data.pop('berry_verify_running',None)

async def command(update,context):
    flow=context.application.bot_data.get('berry_studio_pilot')
    if not allowed(update,flow):
        return
    if context.user_data.get('pending_receipt'):
        await update.effective_message.reply_text('Selesaikan resit pembayaran dahulu.');return
    if context.application.bot_data.get('berry_verify_running'):
        await update.effective_message.reply_text('Ujian pemilik sedang berjalan.');return
    context.application.bot_data['berry_verify_running']=True
    context.application.create_task(run(update,context,flow),update=update)
