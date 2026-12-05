import json,hashlib,os
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]
def _path(audio_hash,engine,config):
    cfg=json.dumps(config,sort_keys=True,separators=(',',':'));sig=hashlib.sha256(cfg.encode()).hexdigest()[:16]
    return ROOT/'cache'/'analysis'/audio_hash/(engine+'-'+sig+'.json')
def load(audio_hash,engine,config):
    p=_path(audio_hash,engine,config)
    if not p.exists():return None
    try:return json.loads(p.read_text(encoding='utf-8'))
    except (OSError,json.JSONDecodeError):return None
def save(audio_hash,engine,config,value):
    p=_path(audio_hash,engine,config);p.parent.mkdir(parents=True,exist_ok=True);tmp=p.with_suffix('.tmp')
    tmp.write_text(json.dumps(value,ensure_ascii=False),encoding='utf-8');os.replace(tmp,p)
