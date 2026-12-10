from pathlib import Path
import json, hashlib, shutil
from dataclasses import dataclass
import numpy as np
from src.process_utils import silent_run
SUPPORTED={".mp3",".wav",".flac",".m4a",".ogg"}
@dataclass
class AudioData:
    path: Path
    samples: np.ndarray
    sr: int
    duration: float
    sha256: str
    channels: int
    sample_rate_original: int|None=None

def inspect_audio(path):
    p=Path(path)
    if p.suffix.lower() not in SUPPORTED: raise ValueError(f"Nieobsługiwany format: {p.suffix}")
    ffprobe=shutil.which("ffprobe")
    if ffprobe:
        q=silent_run([ffprobe,"-v","error","-show_entries","stream=sample_rate,channels:format=duration","-of","json",str(p)],capture_output=True,text=True,check=True,log_module="ffprobe")
        d=json.loads(q.stdout); stream=next((x for x in d.get("streams",[]) if "sample_rate" in x),{})
        return {"duration":float(d.get("format",{}).get("duration",0)),"sample_rate":int(stream.get("sample_rate",0) or 0),"channels":int(stream.get("channels",0) or 0)}
    return {"duration":None,"sample_rate":None,"channels":None}
def decode_audio(path,sr=22050):
    p=Path(path); meta=inspect_audio(p); ff=shutil.which("ffmpeg")
    if not ff: raise RuntimeError("FFmpeg nie jest dostępny w PATH.")
    q=silent_run([ff,"-v","error","-i",str(p),"-f","f32le","-acodec","pcm_f32le","-ac","1","-ar",str(sr),"pipe:1"],capture_output=True,check=True,log_module="ffmpeg")
    x=np.frombuffer(q.stdout,dtype="<f4").copy()
    if not len(x): raise ValueError("Nie udało się zdekodować audio.")
    h=hashlib.sha256()
    with p.open("rb") as f:
        for b in iter(lambda:f.read(1024*1024),b""): h.update(b)
    return AudioData(p,x,sr,len(x)/sr,h.hexdigest(),meta.get("channels",1) or 1,meta.get("sample_rate"))
