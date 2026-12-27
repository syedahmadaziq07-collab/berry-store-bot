"""Reviewed, bounded add-on offers. No external write occurs here."""
from decimal import Decimal, ROUND_CEILING
from video_myr_worker import JobError, JobQuote, trusted_result_url
from ai_pricing_engine import effective_fx, validate_operational_costs
from fal_pricing import Decimal_price, PricingUnavailable
from telegram_image_offer_builder import FLUX_ENDPOINT, flux_image_arguments, flux_billing_units
from studio_photo_storage import signed_input

I2V = 'minimax/h3-max-turbo/image-to-video'
TRANSFORM = 'fal-ai/flux-pro/kontext'
VOICE = 'fal-ai/minimax/speech-2.8-turbo'
ENHANCE = 'fal-ai/bytedance-upscaler/upscale/video'
KINDS = ('i2v','transform','voice','enhance','storyboard')
IMAGE_KINDS = ('image','transform','storyboard')
VIDEO_KINDS = ('video','i2v','enhance')
PROBE_SOURCE = 'https://v3.fal.media/files/probe.jpg'
VOICE_SETTINGS = {'voice_id':'Wise_Woman','pitch':0,'english_normalization':False,'speed':1,'vol':1}
AUDIO_SETTINGS = {'format':'mp3','sample_rate':32000,'bitrate':128000,'channel':1}

def source_image(source):
    try: return signed_input(source)
    except JobError: return trusted_result_url(source)

def quote(builder,kind,prompt,ratio,source,now,fx):
    if kind=='i2v':
        if ratio!='source': raise JobError('Image sets video ratio')
        endpoint=I2V; units=Decimal(12); expected=('seconds','second','video_second')
        args={'prompt':prompt,'duration':10,'resolution':'480P','image_url':source_image(source),
              'prompt_expansion_mode':'balanced','enable_safety_checker':True,'generate_audio':False,'sync_mode':False}
        label='MiniMax Turbo · Gambar ke video · 10s · 480P · tanpa audio'
    elif kind=='transform':
        if ratio not in ('1:1','16:9','9:16'): raise JobError('Unsupported aspect ratio')
        endpoint=TRANSFORM; units=Decimal(1); expected=('image','images')
        args={'prompt':prompt,'image_url':source_image(source),'num_images':1,'aspect_ratio':ratio,
              'sync_mode':False,'safety_tolerance':'1','output_format':'jpeg'}
        label='FLUX Kontext · Transform Photo · '+ratio
    elif kind=='voice':
        if ratio not in ('Malay','English') or source is not None: raise JobError('Unsupported language')
        # Charge the maximum 1500-character request, rounding up to 2k characters.
        endpoint=VOICE; units=Decimal(2); expected=('1000 characters','1,000 characters')
        args={'prompt':prompt,'voice_setting':VOICE_SETTINGS.copy(),'audio_setting':AUDIO_SETTINGS.copy(),
              'language_boost':ratio,'output_format':'url','enable_safety_checker':True}
        label='MiniMax Speech Turbo · '+ratio+' · MP3'
    elif kind=='enhance':
        if ratio!='1080p' or prompt!='Enhance approved Studio video': raise JobError('Unsupported enhance settings')
        endpoint=ENHANCE; units=Decimal(12); expected=('seconds','second','video_second')
        # Only approved 10s Studio outputs can be selected; 12s covers documented
        # up to 0.7s longer output. Fixed 1080p, 30fps, non-Pro pricing.
        args={'video_url':trusted_result_url(source),'target_resolution':'1080p','target_fps':30,
              'enhancement_tier':'standard','fidelity':'high','bit_depth':8,'enhancement_preset':'general'}
        label='ByteDance Enhance Video · 1080p · 30fps'
    elif kind=='storyboard':
        if ratio not in ('1:1','16:9','9:16') or source is not None: raise JobError('Unsupported storyboard settings')
        endpoint=FLUX_ENDPOINT; expected=('megapixel','megapixels')
        text='A cinematic visual storyboard contact sheet, six distinct sequential panels in a clean 2 by 3 grid, consistent characters and style, no text. Scene: '+prompt[:1300]
        args=flux_image_arguments(text,ratio,1); units=flux_billing_units(args)
        label='FLUX Schnell · Storyboard (1 gambar, 6 panel) · '+ratio
    else: raise JobError('Unsupported studio mode')
    rate,unit=builder.pricing.exact_price(endpoint)
    if unit not in expected: raise PricingUnavailable('Unexpected addon billing unit')
    costs=Decimal_price(rate)*units*effective_fx(fx,now)+builder.operational.fixed_operational_myr
    cents=int((costs*100).to_integral_value(rounding=ROUND_CEILING))
    fee=validate_operational_costs(builder.operational)
    debit=2*int((Decimal(cents+100)/(1-fee)/2).to_integral_value(rounding=ROUND_CEILING))
    all_in=cents+int((Decimal(debit)*fee).to_integral_value(rounding=ROUND_CEILING))
    q=JobQuote(kind,endpoint,1,debit*25//2,debit,all_in,'verified fal rate, fixed reviewed maximum units, buffered FX, cost and fee')
    return q.payload(),args,label,now+300

def probe(builder,kind):
    ratio={'i2v':'source','transform':'1:1','voice':'Malay','enhance':'1080p','storyboard':'1:1'}[kind]
    prompt='Enhance approved Studio video' if kind=='enhance' else 'Read-only configuration check'
    source=PROBE_SOURCE if kind in ('i2v','transform','enhance') else None
    return builder(kind,prompt,ratio,source)[0]['all_in_cost_cents']
