"""Bound, server-side MP3 delivery with no duplicate submission."""
import httpx
from video_myr_worker import JobError, trusted_result_url

class TelegramAudioDelivery:
    def __init__(self, token, *, client=None):
        if not isinstance(token,str) or not token.strip(): raise JobError('Dedicated bot configuration required')
        self._token,self._client=token,client
    def send(self,user_id,tool_key,result_url):
        if type(user_id) is not int or user_id<=0 or tool_key!='voice':
            raise JobError('Invalid audio recipient')
        result_url=trusted_result_url(result_url)
        if self._client is None: self._client=httpx.Client(timeout=60,follow_redirects=False)
        try:
            r=self._client.post('https://api.telegram.org/bot'+self._token+'/sendAudio',
                json={'chat_id':user_id,'audio':result_url,'title':'Berry AI Voice'})
            r.raise_for_status(); p=r.json(); result=p['result']
            if p.get('ok') is not True or type(result.get('message_id')) is not int or result['message_id']<=0 or result.get('chat',{}).get('id')!=user_id:
                raise ValueError()
            return result['message_id']
        except (httpx.HTTPError,ValueError,KeyError,TypeError):
            raise JobError('Telegram audio delivery unconfirmed; reconcile before another send') from None
