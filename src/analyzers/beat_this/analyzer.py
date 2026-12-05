import importlib.util,time
import numpy as np
MODEL='final0'
def available():return importlib.util.find_spec('beat_this') is not None
def analyze(audio):
    if not available():raise RuntimeError('Beat This! nie jest zainstalowany w tym środowisku.')
    import torch
    from beat_this.inference import File2Beats
    device='cuda' if torch.cuda.is_available() else 'cpu';t=time.perf_counter();torch.cuda.reset_peak_memory_stats() if device=='cuda' else None
    model=File2Beats(checkpoint_path=MODEL,device=device,dbn=False);load=time.perf_counter()-t;t=time.perf_counter();beats,downbeats=model(str(audio.path));infer=time.perf_counter()-t
    bt=np.asarray(beats,dtype=float).reshape(-1);db=np.asarray(downbeats,dtype=float).reshape(-1)
    bpm=float(60/np.median(np.diff(bt))) if len(bt)>1 else None;local=[]
    for start in range(0,int(audio.duration),10):
        xs=bt[(bt>=start)&(bt<start+10)]
        if len(xs)>2:local.append({'start_seconds':start,'end_seconds':min(start+10,audio.duration),'bpm':float(60/np.median(np.diff(xs)))})
    meter=None;meter_status='ambiguous_or_unavailable'
    if len(bt)>2 and len(db)>2:
        indices=np.array([int(np.argmin(np.abs(bt-d))) for d in db]);spacings=np.diff(indices);spacings=spacings[(spacings>=2)&(spacings<=7)]
        if len(spacings)>1:
            vals,counts=np.unique(spacings,return_counts=True);ix=int(np.argmax(counts));candidate=int(vals[ix])
            if counts[ix]/len(spacings)>=.7:meter=candidate;meter_status='heuristic_from_beat_downbeat_spacing'
    return {'source':'Beat This!','beats':[float(x) for x in bt],'downbeats':[float(x) for x in db],'bpm':bpm,'local_bpm':local,'meter_estimate':{'value':meter,'status':meter_status},'warnings':['Metrum jest heurystyką odstępu między beatami a downbeatami; half-time/double-time i nieregularność mogą dać niejednoznaczny wynik.'],'benchmark':{'load_seconds':load,'inference_seconds':infer,'peak_vram_bytes':int(torch.cuda.max_memory_allocated()) if device=='cuda' else 0,'device':device,'precision':'float32' if device=='cpu' else 'model default'}}
