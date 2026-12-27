"""Budget-capped Berry AI Studio, with mutually exclusive owner and customer modes."""
from datetime import datetime, timezone
from decimal import Decimal, ROUND_CEILING
from threading import RLock
from time import time, monotonic
from uuid import UUID

from ai_pricing_engine import effective_fx, validate_operational_costs, price_product
from ai_product_catalog import MINIMAX_TURBO_VIDEO
from fal_pricing import Decimal_price, PricingUnavailable
from telegram_image_offer_builder import FLUX_ENDPOINT, flux_image_arguments, flux_billing_units
from video_myr_worker import JobError, JobQuote, request_hash, telegram_job_id, trusted_result_url
import studio_extended_offers as extended_offers


class MediaDelivery:
    def __init__(self, image, video, audio=None):
        self.image, self.video, self.audio = image, video, audio

    def send(self, user, kind, url):
        if kind in extended_offers.IMAGE_KINDS: return self.image.send(user,'image',url)
        if kind in extended_offers.VIDEO_KINDS: return self.video.send(user,'video',url)
        if kind=='voice' and self.audio: return self.audio.send(user,'voice',url)
        raise JobError('Unsupported media kind')


class StudioOfferBuilder:
    def __init__(self, pricing, fx_provider, operational, *, extended=False):
        self.pricing, self.fx_provider, self.operational = pricing, fx_provider, operational
        validate_operational_costs(operational)
        self.extended=extended is True

    def __call__(self, kind, prompt, ratio, source=None):
        if not isinstance(prompt,str) or not 1 <= len(prompt.strip()) <= 1500:
            raise JobError('Prompt must contain 1–1500 characters')
        prompt = prompt.strip(); now = int(time()); fx = self.fx_provider()
        if kind in extended_offers.KINDS:
            if not self.extended: raise JobError('Extended offers disabled')
            return extended_offers.quote(self,kind,prompt,ratio,source,now,fx)
        if source is not None: raise JobError('Unsupported source')
        if kind == 'video':
            if ratio not in ('16:9','9:16'):
                raise JobError('Unsupported video ratio')
            p = MINIMAX_TURBO_VIDEO
            price = price_product(p,self.pricing,fx_rate=fx,operational=self.operational,now=now)
            args = {'prompt':prompt,'duration':10,'resolution':'480P','prompt_expansion_mode':'balanced',
                    'aspect_ratio':ratio,'enable_safety_checker':True,'generate_audio':False,'sync_mode':False}
            quote = JobQuote(kind,p.model_id,p.mapping_revision,price['credits'],price['debit_cents'],
                             price['total_cost_cents']+price['estimated_payment_fee_cents'],'verified fal rate, buffered FX, rounded operating costs and fee')
            label = 'MiniMax Turbo · 10s · 480P · '+ratio
        elif kind == 'image':
            args = flux_image_arguments(prompt,ratio,1)
            rate,unit = self.pricing.exact_price(FLUX_ENDPOINT)
            if unit not in ('megapixel','megapixels'):
                raise PricingUnavailable('Unexpected image billing unit')
            costs = Decimal_price(rate)*flux_billing_units(args)*effective_fx(fx,now)+self.operational.fixed_operational_myr
            cents = int((costs*100).to_integral_value(rounding=ROUND_CEILING))
            fee = validate_operational_costs(self.operational)
            debit = 2*int((Decimal(cents+100)/(1-fee)/2).to_integral_value(rounding=ROUND_CEILING))
            all_in = cents+int((Decimal(debit)*fee).to_integral_value(rounding=ROUND_CEILING))
            quote = JobQuote(kind,FLUX_ENDPOINT,1,debit*25//2,debit,all_in,'verified fal megapixel rate, buffered FX, rounded operating costs and fee')
            label = 'FLUX Schnell · '+ratio+' · 1 image'
        else:
            raise JobError('Unsupported studio mode')
        return quote.payload(), args, label, now+300


class StudioController:
    def __init__(self, worker, builder, *, owner_id, customer_mode=False, owner_only=False):
        if type(owner_id) is not int or owner_id<=0 or not worker.budget_id or not worker.allow_external:
            raise JobError('Explicit owner identity and budget required')
        if type(customer_mode) is not bool or worker.budget_scope != ('customer' if customer_mode else 'test'):
            raise JobError('Studio mode and budget scope mismatch')
        if type(owner_only) is not bool:
            raise JobError('Invalid access mode')
        self.customer_mode=customer_mode
        self.owner_only=owner_only or not customer_mode
        self.worker,self.builder,self.owner_id=worker,builder,owner_id
        self._lock=RLock()
        self._probe_at=0.0
        self._probe_costs=None

    def authorize(self, user, private=True):
        if type(user) is not int or user<=0 or private is not True or (self.owner_only and user!=self.owner_id):
            raise JobError('AI Studio identity is not authorized')

    def remaining(self):
        return self.worker.store.customer_budget_remaining(self.worker.budget_id) if self.customer_mode else None

    def available_modes(self, force=False):
        """Read-only runtime readiness: exact prices, FX, wallet and current cap.
        No quote ticket, wallet debit, provider POST or Telegram send.
        """
        if not self.customer_mode:
            return ('image','video')
        with self._lock:
            now=monotonic()
            if force or self._probe_costs is None or now-self._probe_at>60:
                self._probe_costs=None  # invalidate old success before a fresh network probe
                costs={}
                # 1024x1024 has the maximum billable pixels of the reviewed
                # FLUX ratios; video duration/resolution do not vary by ratio.
                for kind,ratio in (('image','1:1'),('video','16:9')):
                    costs[kind]=self.builder(kind,'Read-only configuration check',ratio)[0]['all_in_cost_cents']
                if self.builder.extended:
                    for kind in extended_offers.KINDS:
                        try: costs[kind]=extended_offers.probe(self.builder,kind)
                        except Exception: continue  # one optional model must not disable base offers
                self.worker.store.balance(self.owner_id)
                self._probe_costs=costs
                self._probe_at=now
            remaining=self.remaining()
            return tuple(kind for kind,cost in self._probe_costs.items() if 0<cost<=remaining)

    def readiness_evidence(self):
        with self._lock:
            modes=self.available_modes(force=True)
            return modes,dict(self._probe_costs or {})
    def prepare(self,user,update_id,kind,prompt,ratio,source=None,source_ticket=None):
        self.authorize(user)
        with self._lock:
            if kind == "enhance":
                if not source_ticket: raise JobError("Select your own Studio video")
                job=self.status(user,source_ticket).get("job") or {}
                if job.get("state")!="delivered" or job.get("quote",{}).get("tool_key") not in ("video","i2v") or job.get("arguments",{}).get("duration")!=10:
                    raise JobError("Select a delivered 10-second Studio video")
                source=trusted_result_url(job.get("result_url"))
            q,args,label,expiry=self.builder(kind,prompt,ratio,source)
            if self.customer_mode and self.remaining() < q['all_in_cost_cents']:
                raise JobError('Studio capacity unavailable')
            if self.worker.store.balance(user)*100 < q['debit_cents']:
                raise JobError('Insufficient Berry Credits')
            ticket=telegram_job_id(self.worker.store.tenant_id,update_id)
            payload={'user_id':user,'quote':q,'arguments':args,'request_hash':request_hash(user,q,args),
                     'expires_at':datetime.fromtimestamp(expiry,timezone.utc).isoformat(),
                     'label':label,'prompt':prompt.strip(),'ratio':ratio}
            if source is not None: payload['source']=source
            if source_ticket is not None: payload['source_ticket']=str(UUID(source_ticket))
            return self.worker.store.checkout(user,ticket,'prepare',payload)

    def _bind(self,user,payload):
        q,args,_,expiry=self.builder(payload['quote']['tool_key'],payload['prompt'],payload['ratio'],payload.get('source'))
        h=request_hash(user,q,args)
        if q!=payload['quote'] or args!=payload['arguments'] or h!=payload['request_hash']:
            raise JobError('Price or settings changed; request a new quote')
        self.worker.verified_costs={h:q['all_in_cost_cents']}
        self.worker.verified_until=expiry

    def confirm(self,user,ticket_id):
        self.authorize(user); ticket_id=str(UUID(ticket_id))
        with self._lock:
            ticket=self.worker.store.checkout(user,ticket_id,'get')
            if ticket['state']=='pending':
                self._bind(user,ticket['payload'])
            result=self.worker.store.checkout(user,ticket_id,'confirm')
            return self._advance(user,ticket_id,result)

    def _advance(self,user,ticket_id,result):
        job=result.get('job')
        if not job:
            return result
        if job['state']=='reserved':
            try:
                self._bind(user,result['payload'])
                job=self.worker.submit(ticket_id,job['arguments'])
            except Exception:
                # Only a durable reserved state may be refunded. If it was
                # claimed/unknown the checkout cancellation cannot refund it.
                current=self.worker.store.action(ticket_id,'get')
                if current['state']=='reserved':
                    return self.worker.store.checkout(user,ticket_id,'cancel')
                return dict(result,job=current)
        if job['state']=='queued':
            try: job=self.worker.poll(ticket_id)
            except JobError: pass  # retain queued job for safe GET recovery
        if job['state']=='succeeded':
            try: job=self.worker.deliver(ticket_id)
            except JobError: job=self.worker.store.action(ticket_id,'get')
        return dict(result,job=job)

    def cancel(self,user,ticket_id):
        self.authorize(user)
        with self._lock:
            return self.worker.store.checkout(user,str(UUID(ticket_id)),'cancel')

    def status(self,user,ticket_id):
        self.authorize(user)
        ticket_id=str(UUID(ticket_id))
        with self._lock:
            ticket=self.worker.store.checkout(user,ticket_id,'get')
            if ticket['state']=='confirmed':
                ticket['job']=self.worker.store.action(ticket_id,'get')
            return ticket

    def recover_once(self):
        with self._lock:
            outcomes=[]
            for row in self.worker.store.recoverable(20):
                try:
                    ticket_id=str(UUID(row['job_id']))
                    job=self.worker.store.action(ticket_id,'get')
                    user=job['user_id']; self.authorize(user)
                    ticket=self.worker.store.checkout(user,ticket_id,'get')
                    if ticket['state']=='confirmed':
                        outcomes.append(self.confirm(user,ticket_id))
                except Exception:
                    continue  # no re-POST or refund in an unknown state
            return outcomes
