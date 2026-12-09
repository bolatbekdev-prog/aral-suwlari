"""On-demand reverse geocoding; failures retain the exact GPS pin."""
import os
import time
import threading
import httpx
_lock=threading.Lock()
_cache={}
_next=0.0

def reverse(lat,lon):
    global _next
    key=(round(lat,5),round(lon,5))
    fallback={'address':f'Картадағы орын: {lat:.6f}, {lon:.6f}','approximate':True}
    with _lock:
        now=time.monotonic()
        if key in _cache and now-_cache[key][0]<3600: return _cache[key][1]
        if now<_next: return fallback
        _next=now+1
        try:
            response=httpx.get(os.environ.get('REVERSE_GEOCODER_URL','https://photon.komoot.io/reverse'),
                params={'lat':lat,'lon':lon,'limit':1},headers={'User-Agent':'AralSuwlari/1.0 (https://aral-suwlari.vercel.app)'},timeout=6)
            response.raise_for_status()
            features=response.json().get('features',[])
            props=features[0]['properties'] if features else {}
            address=', '.join(dict.fromkeys(str(props[k]) for k in ('city','district','street','housenumber') if props.get(k)))
            result={'address':address[:500],'approximate':True} if address else fallback
        except (httpx.HTTPError,ValueError,KeyError,TypeError): result=fallback
        if len(_cache)>=512: _cache.clear()
        _cache[key]=(now,result)
        return result
