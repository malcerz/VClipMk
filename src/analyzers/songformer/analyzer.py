import json,shlex,subprocess
from pathlib import Path
import soundfile as sf
from src.audio.io import decode_audio

def analyze(audio):
    root=Path(__file__).resolve().parents[3];env=root/'environments'/'songformer'/'bin'/'python';env_wsl='/mnt/j/VClipMk/environments/songformer/bin/python'
    check=subprocess.run(['wsl.exe','-d','Ubuntu','--','bash','-lc',f'test -x {shlex.quote(env_wsl)}'],capture_output=True,text=True,encoding='utf-8',errors='replace')
    if check.returncode:raise RuntimeError('SongFormer WSL venv is not installed; run scripts/setup_songformer_wsl.sh.')
    decoded=decode_audio(audio.path,sr=24000);wav=root/'temp'/(audio.sha256+'_songformer.wav');sf.write(wav,decoded.samples,decoded.sr)
    out=root/'temp'/(audio.sha256+'_songformer.json');inp='/mnt/j/VClipMk/temp/'+wav.name;outp='/mnt/j/VClipMk/temp/'+out.name
    worker='/mnt/j/VClipMk/src/analyzers/songformer/wsl_worker.py';py=env_wsl
    cmd=' '.join(map(shlex.quote,[py,worker,inp,outp]));run=subprocess.run(['wsl.exe','-d','Ubuntu','--','bash','-lc',cmd],capture_output=True,text=True,encoding='utf-8',errors='replace')
    if run.returncode:raise RuntimeError(f'SongFormer WSL failed: {(run.stderr or run.stdout or "no diagnostic output")[-3000:]}')
    payload=json.loads(out.read_text(encoding='utf-8'));raw=payload['result'];segments=raw if isinstance(raw,list) else raw.get('segments',raw.get('sections',[])) if isinstance(raw,dict) else []
    sections=[]
    for i,item in enumerate(segments):
        if not isinstance(item,dict):continue
        a=float(item.get('start',item.get('start_time',0)));b=float(item.get('end',item.get('end_time',a)));sections.append({'index':i+1,'start':a,'end':b,'duration':max(0,b-a),'label':item.get('label',item.get('tag',item.get('name','unknown'))),'confidence':item.get('confidence'),'source':'SongFormer'})
    return {'source':'SongFormer','sections':sections,'raw_output':None if sections else str(raw),'benchmark':payload['benchmark']}
