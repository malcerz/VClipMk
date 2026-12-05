import time,gc,traceback
import numpy as np
from pathlib import Path
from PySide6.QtCore import QThread,Signal
from src.audio.io import decode_audio
from src.analyzers.dsp.analyzer import analyze as run_dsp
from src.project.result import build
from src.project.cache import load as cache_load,save as cache_save
class AnalysisWorker(QThread):
    progress=Signal(str,int);finished_result=Signal(dict);failed=Signal(str)
    def __init__(self,path,engines,precision='auto',fields=None):super().__init__();self.path=Path(path);self.engines=engines;self.precision=precision;self.cancel_requested=False;self.fields=fields
    def cancel(self):self.cancel_requested=True
    def check_cancel(self):
        if self.cancel_requested:raise InterruptedError('Analiza anulowana przez użytkownika.')
    def clear_model(self):
        gc.collect()
        try:
            import torch
            if torch.cuda.is_available():torch.cuda.synchronize();torch.cuda.empty_cache()
        except Exception:pass
    def cached(self,audio,engine,config,fn):
        value=cache_load(audio.sha256,engine,config)
        if value is not None:return value,True
        value=fn();cache_save(audio.sha256,engine,config,value);return value,False
    def run(self):
        started=time.perf_counter();warnings=[];bench={};beat=song=music=None
        try:
            self.progress.emit('Dekodowanie audio przez FFmpeg',4);audio=decode_audio(self.path);self.check_cancel()
            self.progress.emit('Librosa — sprawdzanie cache / DSP całego utworu',12)
            dsp,hit=self.cached(audio,'librosa',{'version':'0.11.0','sr':audio.sr,'hop':512},lambda:run_dsp(audio));bench['Librosa']={'cache_hit':hit,'total_seconds':time.perf_counter()-started};self.check_cancel()
            if 'Beat This!' in self.engines:
                self.progress.emit('Beat This! — cache / inferencja',38);config={'model':'final0','version':'1.1.0','dbn':False}
                try:
                    from src.analyzers.beat_this.analyzer import analyze
                    beat,hit=self.cached(audio,'beat_this',config,lambda:analyze(audio));bench['Beat This!']=dict(beat.get('benchmark') or {});bench['Beat This!']['cache_hit']=hit
                except Exception as e:warnings.append(f'Beat This! unavailable: {e}')
                self.clear_model();self.check_cancel()
            if 'SongFormer' in self.engines:
                self.progress.emit('SongFormer (WSL) — cache / inferencja',57);config={'model':'ASLP-lab/SongFormer','revision':'main','torch':'2.9.1+cu128','transformers':'4.51.1'}
                try:
                    from src.analyzers.songformer.analyzer import analyze
                    song,hit=self.cached(audio,'songformer',config,lambda:analyze(audio));bench['SongFormer']=dict(song.get('benchmark') or {});bench['SongFormer']['cache_hit']=hit
                except Exception as e:warnings.append(f'SongFormer unavailable: {e}')
                self.clear_model();self.check_cancel()
            if 'Music Flamingo' in self.engines:
                self.progress.emit('Music Flamingo 2601 — cache / inferencja',72);config={'model':'nvidia/music-flamingo-2601-hf','revision':'main','precision':self.precision,'prompt_version':4}
                try:
                    from src.analyzers.music_flamingo.analyzer import analyze
                    hit=False
                    music=None if self.fields else cache_load(audio.sha256,'music_flamingo',config)
                    if music is not None:
                        hit=True
                    else:
                        music=analyze(audio,self.precision,fields=self.fields,cancelled=lambda:self.cancel_requested)
                        if not self.fields and music['status']=='success':
                            cache_save(audio.sha256,'music_flamingo',config,music)
                    bench['Music Flamingo']={**music['benchmark'],'cache_hit':hit}
                    if music['status']!='success':
                        warnings.append("Music Flamingo: "+music['status'])
                except InterruptedError:
                    raise
                except OSError as e:
                    music={'status':'unavailable','answers':{}}
                    warnings.append(f'Music Flamingo unavailable: {e}')
                except Exception as e:
                    music={'status':'failed','answers':{}}
                    warnings.append(f'Music Flamingo failed: {e}')
                self.clear_model();self.check_cancel()
            bench['total_seconds']=time.perf_counter()-started
            try:
                import psutil;bench['process_ram_at_end_bytes']=psutil.Process().memory_info().rss
            except Exception:bench['process_ram_at_end_bytes']=None
            result=build(audio,dsp,beat,song,music,bench,warnings);status=result['model_metadata']
            for name,key,value in [('Librosa','Librosa',dsp),('Beat This!','Beat This!',beat),('SongFormer','SongFormer',song),('Music Flamingo','Music Flamingo 2601',music)]:
                status[key]['status']='skipped' if name not in self.engines else (value.get('status','success') if value else 'failed')
            step=max(1,(len(audio.samples)+4999)//5000)
            starts=np.arange(0,len(audio.samples),step)
            result['_waveform']={
                'seconds':(starts/audio.sr).tolist(),
                'low':np.minimum.reduceat(audio.samples,starts).tolist(),
                'high':np.maximum.reduceat(audio.samples,starts).tolist(),
            }
            result['_dsp_runtime']=dsp;result['_beat_runtime']=beat;result['_song_runtime']=song;result['_music_runtime']=music
            self.progress.emit('Gotowe',100);self.finished_result.emit(result)
        except InterruptedError as e:self.failed.emit(str(e))
        except Exception as e:self.failed.emit(str(e)+'\n'+traceback.format_exc())
