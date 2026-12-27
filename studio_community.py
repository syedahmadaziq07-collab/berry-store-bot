"""Service-role, tenant/user scoped feature queries for Berry Studio."""
from uuid import UUID
from video_myr_worker import JobError
import httpx

def rpc(store, function, user, **payload):
    if type(user) is not int or user<=0: raise JobError('Invalid Telegram identity')
    if function not in ('berry_studio_history','berry_studio_community'): raise JobError('Invalid function')
    if store._client is None: store._client=httpx.Client(timeout=15,follow_redirects=False)
    try:
        r=store._client.post(store._url+'/rest/v1/rpc/'+function,
            headers={'apikey':store._key,'Authorization':'Bearer '+store._key},
            json={'p_tenant':store.tenant_id,'p_user':user,**payload})
        r.raise_for_status()
        result=r.json()
        if not isinstance(result,(dict,list)): raise ValueError()
        return result
    except (httpx.HTTPError,ValueError,TypeError):
        raise JobError('Studio record unavailable') from None

def history(store,user):
    rows=rpc(store,'berry_studio_history',user)
    if not isinstance(rows,list) or len(rows)>20: raise JobError('Invalid history')
    for row in rows:
        row['job_id']=str(UUID(row['job_id']))
        if not isinstance(row['state'],str) or not isinstance(row['kind'],str): raise JobError('Invalid history')
    return rows

def community(store,user,action='view',value=''):
    if action not in ('view','checkin','language','refer','leaderboard'): raise JobError('Invalid community action')
    return rpc(store,'berry_studio_community',user,p_action=action,p_value=str(value))
