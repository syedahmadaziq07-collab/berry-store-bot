"""Bounded free clipping of a customer's own silent Studio video."""
import os
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
import httpx
from video_myr_worker import JobError, trusted_result_url

_LOCK=threading.Lock()
MAX_BYTES=20*1024*1024
def clip(url,start=0,*,client=None):
    if start not in (0,5): raise JobError('Invalid clip segment')
    url=trusted_result_url(url)
    if not _LOCK.acquire(blocking=False): raise JobError('Clipper busy')
    try:
        with tempfile.TemporaryDirectory(prefix='berry-clip-') as d:
            inp=Path(d)/'source.mp4';out=Path(d)/'clip.mp4'
            own=client is None
            client=client or httpx.Client(timeout=20,follow_redirects=False)
            try:
                with client.stream('GET',url) as r:
                    r.raise_for_status(); n=0
                    with inp.open('wb') as f:
                        for chunk in r.iter_bytes(65536):
                            n+=len(chunk)
                            if n>MAX_BYTES: raise JobError('Source video too large')
                            f.write(chunk)
            finally:
                if own: client.close()
            ffmpeg=shutil.which('ffmpeg')
            if not ffmpeg:
                import imageio_ffmpeg
                ffmpeg=imageio_ffmpeg.get_ffmpeg_exe()
            # Provider output from a successful silent 10s Studio job only.
            # Disable network protocols, limit CPU time and output size.
            subprocess.run([ffmpeg,'-nostdin','-v','error','-protocol_whitelist','file,pipe',
                '-threads','1','-ss',str(start),'-i',str(inp),'-t','5','-map','0:v:0','-an',
                '-vf','scale=trunc(iw/2)*2:trunc(ih/2)*2','-c:v','libx264','-preset','ultrafast',
                '-threads','1','-pix_fmt','yuv420p','-movflags','+faststart','-fs',str(12*1024*1024),str(out)],
                check=True,timeout=30,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            if not out.is_file() or not 0<out.stat().st_size<=12*1024*1024: raise JobError('Clip unavailable')
            return out.read_bytes()
    except (OSError,httpx.HTTPError,subprocess.SubprocessError,ImportError):
        raise JobError('Clip unavailable; no charge') from None
    finally: _LOCK.release()
