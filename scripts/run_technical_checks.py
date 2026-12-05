from pathlib import Path
import json,sys,subprocess,time
import numpy as np
import soundfile as sf
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from src.audio.io import decode_audio
from src.analyzers.dsp.analyzer import analyze as dsp_analyze
from src.project.result import build,export

def synth(bpm,sr=22050,duration=30):
    n=int(sr*duration);y=np.zeros(n,dtype=np.float32);period=60/bpm;length=int(.12*sr);t=np.arange(length)/sr;click=(np.exp(-t*38)*np.sin(2*np.pi*2100*t)+.45*np.exp(-t*18)*np.sin(2*np.pi*85*t)).astype(np.float32)
    for i in np.arange(0,duration,period):p=int(i*sr);e=min(n,p+length);y[p:e]+=click[:e-p]
    return y

def main():
    import torch,bitsandbytes as bnb
    report={'environment':{'python':sys.version,'torch':torch.__version__,'cuda_runtime':torch.version.cuda,'gpu':torch.cuda.get_device_name(0) if torch.cuda.is_available() else None,'gpu_cc':torch.cuda.get_device_capability(0) if torch.cuda.is_available() else None,'bitsandbytes':bnb.__version__,'pyside6':__import__('PySide6').__version__},'tests':[]}
    assert torch.cuda.is_available();x=torch.randn(1024,1024,device='cuda');z=x@x;torch.cuda.synchronize();report['tests'].append({'name':'CUDA tensor op','status':'PASS','shape':list(z.shape),'peak_vram_bytes':int(torch.cuda.max_memory_allocated())})
    for bits,cls in ((4,bnb.nn.Linear4bit),(8,bnb.nn.Linear8bitLt)):
        m=cls(64,64,bias=False).cuda();y=m(torch.randn(4,64,device='cuda'));torch.cuda.synchronize();report['tests'].append({'name':f'bitsandbytes {bits}-bit CUDA op','status':'PASS','shape':list(y.shape)});del m,y;torch.cuda.empty_cache()
    tmp=ROOT/'temp';tmp.mkdir(exist_ok=True);start=time.perf_counter();sr=22050;length=90;wav=tmp/'technical_synthetic.wav';sf.write(wav,synth(120,sr,length),sr);audio=decode_audio(wav);dsp=dsp_analyze(audio)
    report['tests'].append({'name':'FFmpeg import + full-track Librosa DSP','status':'PASS','duration_seconds':audio.duration,'decoded_samples':len(audio.samples),'dsp_frames':len(dsp['rms']),'key_estimate':dsp['key_estimate'],'bpm_alternative':dsp['bpm_alternative'],'seconds':round(time.perf_counter()-start,3)})
    ff=__import__('shutil').which('ffmpeg');formats=[('mp3','libmp3lame'),('flac','flac'),('m4a','aac'),('ogg','libvorbis')];fmt=[]
    for ext,codec in formats:
        path=tmp/f'format_test.{ext}';subprocess.run([ff,'-v','error','-y','-i',str(wav),'-c:a',codec,str(path)],check=True);data=decode_audio(path);fmt.append({'format':ext,'seconds':round(data.duration,2),'samples':len(data.samples)})
    report['tests'].append({'name':'MP3/WAV/FLAC/M4A/OGG decode via FFmpeg','status':'PASS','formats':[{'format':'wav','seconds':round(audio.duration,2)}]+fmt})
    out=tmp/'technical_export';result=build(audio,dsp,None,None,None,{'test':True},[]);export(result,out);loaded=json.loads((out/'analysis.json').read_text(encoding='utf-8'));report['tests'].append({'name':'analysis.json and CSV/MD exports','status':'PASS','schema_version':loaded['schema_version'],'files':sorted(p.name for p in out.iterdir())})
    from PySide6.QtWidgets import QApplication
    from PySide6.QtCore import QEventLoop,QTimer
    from src.gui.app import MainWindow
    app=QApplication.instance() or QApplication([]);win=MainWindow();report['tests'].append({'name':'GUI smoke (offscreen widget construction)','status':'PASS','tabs':win.tabs.count()});win.close()
    from src.workers.analysis import AnalysisWorker
    worker=AnalysisWorker(wav,{'Librosa'});loop=QEventLoop();ticks={'n':0};cancel_result={'message':None};ticker=QTimer();ticker.timeout.connect(lambda:ticks.update(n=ticks['n']+1));ticker.start(10);worker.failed.connect(lambda msg:(cancel_result.update(message=msg),loop.quit()));worker.finished_result.connect(lambda _:loop.quit());worker.start();QTimer.singleShot(100,worker.cancel);QTimer.singleShot(30000,loop.quit);loop.exec();worker.wait();ticker.stop();report['tests'].append({'name':'analysis cancel + responsive event loop','status':'PASS' if cancel_result['message'] and ticks['n']>=5 else 'FAIL','ui_timer_ticks':ticks['n'],'message':cancel_result['message']})
    from beat_this.inference import File2Beats
    t=time.perf_counter();model=File2Beats(checkpoint_path='final0',device='cuda',dbn=False);load_s=time.perf_counter()-t;fixtures=[]
    for bpm in (80,120,160):
        path=tmp/f'metronome_{bpm}bpm.wav';sf.write(path,synth(bpm,duration=30),sr);tic=time.perf_counter();beats,down=model(str(path));infer=time.perf_counter()-tic;bt=np.asarray(beats,dtype=float).reshape(-1);estimated=float(60/np.median(np.diff(bt))) if len(bt)>1 else None;expected=np.arange(0,30,60/bpm);matched=[min(abs(expected-t)) for t in bt] if len(bt) else [];fixtures.append({'target_bpm':bpm,'estimated_bpm':estimated,'beat_count':len(bt),'downbeat_count':len(down),'median_abs_beat_error_seconds':float(np.median(matched)) if matched else None,'inference_seconds':round(infer,3)})
    report['tests'].append({'name':'Beat This! final0 pretrained synthetic BPM fixtures','status':'PASS' if all(x['estimated_bpm'] is not None for x in fixtures) else 'FAIL','model_load_seconds':round(load_s,3),'fixtures':fixtures,'peak_vram_bytes':int(torch.cuda.max_memory_allocated())});del model;torch.cuda.empty_cache()
    report['summary']='PASS' if all(x.get('status')=='PASS' for x in report['tests']) else 'FAIL';(ROOT/'reports'/'TECHNICAL_CHECKS.json').write_text(json.dumps(report,indent=2,ensure_ascii=False),encoding='utf-8');print(json.dumps(report,indent=2,ensure_ascii=False));return 0 if report['summary']=='PASS' else 1
if __name__=='__main__':raise SystemExit(main())
