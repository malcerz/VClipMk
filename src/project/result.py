import json,csv,re,ast
from pathlib import Path
from datetime import datetime,timezone
SCHEMA='1.0.0'
def _music_fields(music):
    if not music:return {}
    if "answers" in music:
        names = {"genre":"genre", "mood":"mood", "instruments":"instruments",
                 "vocals":"vocals", "production":"production_style", "dynamics":"dynamics",
                 "summary":"musical_description"}
        return {names[key]+"_en": value for key,value in music["answers"].items() if key in names}
    raw=music.get('answer_raw_en',''); start=raw.find('{')
    if start<0:return {'raw_en':raw}
    try:
        obj,end=json.JSONDecoder().raw_decode(raw[start:]);return obj if isinstance(obj,dict) else {'raw_en':raw}
    except Exception:
        try:
            obj=ast.literal_eval(raw[start:]);return obj if isinstance(obj,dict) else {'raw_en':raw}
        except Exception:return {'raw_en':raw}
def build(audio,dsp,beat=None,song=None,music=None,bench=None,warnings=None):
    def item(value,source):return {'value':value,'source':source} if value is not None else {'value':None,'source':source,'status':'unavailable'}
    mf=_music_fields(music);beats=beat.get('beats') if beat else None;down=beat.get('downbeats') if beat else None;sections=song.get('sections') if song else None
    cuts=list(dsp.get('cut_candidates') or [])
    if beat:
        cuts.extend({'time':round(t,3),'kind':'beat','relative_strength':None,'source':'Beat This!'} for t in beat.get('beats',[]))
        cuts.extend({'time':round(t,3),'kind':'downbeat','relative_strength':None,'source':'Beat This!'} for t in beat.get('downbeats',[]))
    cuts.sort(key=lambda c:c['time'])
    return {
      'schema_version':SCHEMA,'application_version':'0.1.1','created_at':datetime.now(timezone.utc).isoformat(),
      'audio':{'path':str(audio.path),'name':audio.path.name,'duration_seconds':audio.duration,'sample_rate_original':audio.sample_rate_original,'analysis_sample_rate':audio.sr,'channels':audio.channels,'sha256':audio.sha256},
      'genre':{'pl':item(mf.get('genre_pl'),'Music Flamingo'),'en':item(mf.get('genre_en'),'Music Flamingo'),'subgenres_pl':item(mf.get('subgenres_pl'),'Music Flamingo'),'subgenres_en':item(mf.get('subgenres_en'),'Music Flamingo')},
      'mood':{'pl':item(mf.get('mood_pl'),'Music Flamingo'),'en':item(mf.get('mood_en'),'Music Flamingo'),'emotional_changes_pl':item(mf.get('emotional_changes_pl'),'Music Flamingo'),'emotional_changes_en':item(mf.get('emotional_changes_en'),'Music Flamingo')},
      'instrumentation':{'pl':item(mf.get('instruments_pl'),'Music Flamingo'),'en':item(mf.get('instruments_en'),'Music Flamingo'),'production_style_pl':item(mf.get('production_style_pl'),'Music Flamingo'),'production_style_en':item(mf.get('production_style_en'),'Music Flamingo')},
      'vocals':{'pl':item(mf.get('vocals_pl'),'Music Flamingo'),'en':item(mf.get('vocals_en'),'Music Flamingo')},
      'tempo':{'bpm':item(beat.get('bpm') if beat else dsp.get('bpm_alternative'),'Beat This!' if beat else 'Librosa'),'local_bpm':beat.get('local_bpm') if beat else None,'bpm_alternative':item(dsp.get('bpm_alternative'),'Librosa')},
      'meter':item(beat.get('meter_estimate') if beat else None,'Beat This!'),'musical_key':item(dsp.get('key_estimate'),'Librosa'),
      'beats':{'items':beats,'source':'Beat This!' if beat else None,'status':'available' if beat else 'unavailable'},'downbeats':{'items':down,'source':'Beat This!' if beat else None,'status':'available' if beat else 'unavailable'},
      'strong_accents':dsp.get('strong_accents'),'sections':{'items':sections,'source':'SongFormer' if song else None,'status':'available' if song else 'unavailable'},
      'energy_curve':{'source':'Librosa','time_seconds':dsp.get('time_axis'),'rms':dsp.get('rms'),'relative_energy':dsp.get('energy'),'windows':dsp.get('windows')},
      'frequency_analysis':{'source':'Librosa','band_share':dsp.get('frequency_band_share'),'spectral_centroid_hz':dsp.get('spectral_centroid_hz'),'spectral_flux':dsp.get('spectral_flux'),'chroma':dsp.get('chroma'),'mel_spectrogram_db':dsp.get('mel_spectrogram_db')},
      'musical_description_pl':item(mf.get('musical_description_pl'),'Music Flamingo'),'musical_description_en':item(mf.get('musical_description_en') or mf.get('raw_en'),'Music Flamingo'),
      'visual_recommendations':{'aesthetic_pl':item(mf.get('visual_aesthetic_pl'),'Music Flamingo'),'aesthetic_en':item(mf.get('visual_aesthetic_en'),'Music Flamingo'),'color_palette_pl':item(mf.get('color_palette_pl'),'Music Flamingo'),'color_palette_en':item(mf.get('color_palette_en'),'Music Flamingo'),'editing_pace_pl':item(mf.get('editing_pace_pl'),'Music Flamingo'),'editing_pace_en':item(mf.get('editing_pace_en'),'Music Flamingo'),'camera_movement_pl':item(mf.get('camera_movement_pl'),'Music Flamingo'),'camera_movement_en':item(mf.get('camera_movement_en'),'Music Flamingo')},
      'model_metadata':{'Librosa':{'status':'available'},'Beat This!':{'status':'available' if beat else 'unavailable'},'SongFormer':{'status':'available' if song else 'unavailable'},'Music Flamingo 2601':{'status':'available' if music else 'unavailable','license':'NVIDIA OneWay Noncommercial'}},
      'music_flamingo':music, 'benchmark':bench or {},'warnings':warnings or [],'manual_corrections':{'sections':[]},'dsp':{'source':'Librosa','onset_strength':dsp.get('onset_strength'),'silence_regions':dsp.get('silence_regions'),'fade_out_detected':dsp.get('fade_out_detected')},'cut_candidates':{'items':cuts,'description':'Candidats na punkty cięcia; nie są montażem ani oceną ich poprawności.'}}
def export(result,folder):
    p=Path(folder);p.mkdir(parents=True,exist_ok=True);public={k:v for k,v in result.items() if not k.startswith('_')}
    (p/'analysis.json').write_text(json.dumps(public,ensure_ascii=False,indent=2),encoding='utf-8')
    (p/'benchmark.json').write_text(json.dumps(public.get('benchmark',{}),ensure_ascii=False,indent=2),encoding='utf-8')
    with (p/'beats.csv').open('w',newline='',encoding='utf-8-sig') as f:
        w=csv.writer(f);w.writerow(['time_seconds','kind','source'])
        for kind in ('beats','downbeats'):
            for t in public.get(kind,{}).get('items') or []:w.writerow([f'{t:.3f}',kind,'Beat This!'])
    with (p/'sections.csv').open('w',newline='',encoding='utf-8-sig') as f:
        w=csv.writer(f);w.writerow(['index','start_seconds','end_seconds','duration_seconds','type','source','confidence'])
        for x in public.get('sections',{}).get('items') or []:w.writerow([x.get('index'),x.get('start'),x.get('end'),x.get('duration'),x.get('label'),x.get('source'),x.get('confidence')])
    a=public.get('audio',{});bpm=public.get('tempo',{}).get('bpm',{}).get('value');key=public.get('musical_key',{}).get('value');desc=public.get('musical_description_pl',{}).get('value') or public.get('musical_description_en',{}).get('value') or 'Brak wyniku Music Flamingo.'
    lines=[f"# Analiza muzyki: {a.get('name','')}",f"\nDługość: {a.get('duration_seconds',0):.2f} s",f"\nTempo: {bpm}",f"\nTonacja (szacunek DSP): {key}","\n\n## Opis muzyczny",desc,"\n\n## Ostrzeżenia"]+['- '+x for x in public.get('warnings',[])]
    (p/'analysis.md').write_text('\n'.join(lines),encoding='utf-8')
