"""Private, expiring photo inputs for model API. No Telegram token in provider URLs."""
from uuid import UUID,uuid4
from urllib.parse import urlparse
import httpx
from video_myr_worker import JobError, DATABASE_ORIGINS
BUCKET='berry-studio-inputs'
MAX_BYTES=2*1024*1024
TTL=24*3600

def signed_input(url):
    try:
        p=urlparse(url)
        if (p.scheme+'://'+p.netloc not in DATABASE_ORIGINS or p.username or p.password
            or p.fragment or not p.path.startswith('/storage/v1/object/sign/'+BUCKET+'/')
            or not p.query.startswith('token=') or '&' in p.query or len(url)>2048):
            raise ValueError()
        tenant,file=p.path.split('/')[-2:]
        if str(UUID(tenant))!=tenant or not file.endswith('.jpg') or str(UUID(file[:-4]))!=file[:-4]:
            raise ValueError()
    except (ValueError,TypeError,AttributeError): raise JobError('Invalid private photo URL') from None
    return url

def upload(store,raw,*,client=None):
    if not isinstance(raw,(bytes,bytearray)) or not 4<=len(raw)<=MAX_BYTES or not raw.startswith(b'\xff\xd8') or not raw.endswith(b'\xff\xd9'):
        raise JobError('Invalid or oversized JPEG')
    object_name=store.tenant_id+'/'+str(uuid4())+'.jpg'
    path=BUCKET+'/'+object_name
    headers={'apikey':store._key,'Authorization':'Bearer '+store._key}
    own=client is None
    client=client or httpx.Client(timeout=30,follow_redirects=False)
    try:
        r=client.post(store._url+'/storage/v1/object/'+path,headers={**headers,'Content-Type':'image/jpeg','x-upsert':'false'},content=bytes(raw))
        r.raise_for_status()
        r=client.post(store._url+'/storage/v1/object/sign/'+path,headers=headers,json={'expiresIn':TTL})
        r.raise_for_status()
        signed=r.json()['signedURL']
        if not isinstance(signed,str) or not signed.startswith('/object/sign/'+path+'?token='):
            raise ValueError()
        return signed_input(store._url+'/storage/v1'+signed)
    except (httpx.HTTPError,ValueError,KeyError,TypeError):
        raise JobError('Photo storage unavailable') from None
    finally:
        if own: client.close()

def cleanup(store,*,client=None):
    headers={'apikey':store._key,'Authorization':'Bearer '+store._key}
    own=client is None
    client=client or httpx.Client(timeout=30,follow_redirects=False)
    try:
        r=client.post(store._url+'/rest/v1/rpc/berry_studio_expired_inputs',headers=headers,json={'p_tenant':store.tenant_id})
        r.raise_for_status();names=r.json()
        if not isinstance(names,list) or len(names)>100: raise ValueError()
        safe=[]
        for name in names:
            folder,file=name.split('/')
            if folder!=store.tenant_id or not file.endswith('.jpg') or str(UUID(file[:-4]))!=file[:-4]: raise ValueError()
            safe.append(name)
        if safe:
            r=client.request('DELETE',store._url+'/storage/v1/object/'+BUCKET,headers=headers,json={'prefixes':safe})
            r.raise_for_status()
    except (httpx.HTTPError,ValueError,KeyError,TypeError):
        raise JobError('Photo cleanup unavailable') from None
    finally:
        if own: client.close()
