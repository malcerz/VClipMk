import json, csv, ast, re
from pathlib import Path
from datetime import datetime, timezone

from src import __version__
from src.project import production

SCHEMA = '1.2.0'
TRACK_NAMES = {"genre": "genre", "mood": "mood", "instruments": "instruments", "vocals": "vocals",
               "production": "production_style", "dynamics": "dynamics", "summary": "musical_description"}


def _music_fields(music):
    if not music:
        return {}
    if "answers" in music:
        return {TRACK_NAMES[key] + "_en": value for key, value in music["answers"].items() if key in TRACK_NAMES}
    raw = music.get('answer_raw_en', '')
    start = raw.find('{')
    if start < 0:
        return {'raw_en': raw}
    try:
        obj, _ = json.JSONDecoder().raw_decode(raw[start:])
        return obj if isinstance(obj, dict) else {'raw_en': raw}
    except Exception:
        try:
            obj = ast.literal_eval(raw[start:])
            return obj if isinstance(obj, dict) else {'raw_en': raw}
        except Exception:
            return {'raw_en': raw}


def _public_mf_segment(r):
    if not r:
        return {"status": "not_analyzed", "answers_en": {}}
    out = {"status": r.get("status"), "answers_en": r.get("answers", {}),
           "inference_audio_range": r.get("inference_audio_range"), "requested_window": r.get("requested_window"),
           "precision": r.get("precision"), "prompt_version": r.get("prompt_version"),
           "seconds": r.get("seconds"), "cache_hit": r.get("cache_hit"),
           "attempts_per_field": {k: len(v) for k, v in (r.get("attempts") or {}).items()},
           "auto_retries_used": sum(1 for v in (r.get("attempts") or {}).values() for a in v if a.get("auto_retry"))}
    if r.get("reason"):
        out["reason"] = r["reason"]
    return out


def model_claims_check(answers, measured_bpm, measured_meter=None):
    """Compare tempo/meter numbers stated in Music Flamingo text with the
    measurements. Model text is never corrected; disagreements are flagged so
    the GUI/report can show that the number is a model claim, not a measurement."""
    out = []
    for field, text in (answers or {}).items():
        found = re.findall(r"(\d+(?:[.,]\d+)?)\s*BPM|BPM\s*[:=]?\s*(\d+(?:[.,]\d+)?)", text or "", re.I)
        for m in (a or b for a, b in found):
            n = float(m.replace(",", "."))
            agrees = bool(measured_bpm) and any(abs(n - measured_bpm * f) <= 0.03 * measured_bpm * f for f in (0.5, 1, 2))
            out.append({"field": field, "claim": f"{m} BPM", "measured": measured_bpm, "agrees": agrees,
                        "measured_source": "Beat This! (mediana odstępów)"})
        for m in re.findall(r"(?<![\d./])([2-7])/(4|8)(?![\d/])", text or ""):
            claim = f"{m[0]}/{m[1]}"
            out.append({"field": field, "claim": claim, "measured": measured_meter,
                        "agrees": (int(m[0]) == measured_meter) if measured_meter else None,
                        "measured_source": "Beat This! downbeaty (uderzeń na takt)"})
    return out


def segments_detailed(stats, segment_mf, translations, creative):
    items = []
    for s in stats or []:
        sid = s["id"]
        cr = ((creative or {}).get("segments") or {}).get(sid)
        mf = _public_mf_segment((segment_mf or {}).get(sid)) if segment_mf is not None else {"status": "not_requested", "answers_en": {}}
        mf["claims_vs_measurement"] = model_claims_check(mf.get("answers_en"), s.get("local_bpm"), s.get("meter"))
        items.append({**s,
                      "music_flamingo": mf,
                      "translation_pl": ((translations or {}).get("segments") or {}).get(sid, {}),
                      "creative_suggestion_ref": sid if cr else None})
    return items


def build(audio, dsp, beat=None, song=None, music=None, bench=None, warnings=None, stats=None, segment_mf=None,
          rhythm=None, cuts=None, translations=None, creative=None, facts=None, sections_override=None, engines=None,
          acestep=None):
    def item(value, source):
        return {'value': value, 'source': source} if value is not None else {'value': None, 'source': source, 'status': 'unavailable'}
    primary_desc = music if (music and music.get("answers")) else (acestep if (acestep and acestep.get("answers")) else music)
    desc_src = 'Music Flamingo' if (music and music.get("answers")) else ('ACE-Step 1.5 (5Hz LM)' if (acestep and acestep.get("answers")) else 'Music Flamingo')
    mf = _music_fields(primary_desc)
    tr = (translations or {}).get("track") or {}
    for key, name in TRACK_NAMES.items():
        if tr.get(key):
            mf[name + "_pl"] = tr[key]
    ct = (creative or {}).get("track") or {}
    beats = beat.get('beats') if beat else None
    down = beat.get('downbeats') if beat else None
    sections = song.get('sections') if song else None
    qsrc = 'Qwen3.5 9B (sugestia kreatywna)'
    trsrc = f'Qwen3.5 9B (tłumaczenie wyniku {desc_src})'
    if cuts is None:
        legacy = list(dsp.get('cut_candidates') or [])
        cuts = {'items': legacy, 'description': 'Kandydaci na punkty cięcia (format 1.0).'}
    engines = engines or set()
    meta = {'Librosa': {'status': 'success'},
            'Beat This!': {'status': 'success' if beat else ('failed' if 'Beat This!' in engines else 'skipped')},
            'SongFormer': {'status': 'success' if song else ('failed' if 'SongFormer' in engines else 'skipped')},
            'ACE-Step 1.5 (5Hz LM)': {'status': (acestep or {}).get('status', 'failed') if acestep else ('failed' if 'ACE-Step' in engines else 'skipped'),
                                      'model': (acestep or {}).get('model'), 'codes_source': (acestep or {}).get('codes_source')},
            'Music Flamingo 2601': {'status': (music or {}).get('status', 'failed') if music else ('failed' if 'Music Flamingo' in engines else 'skipped'),
                                    'license': 'NVIDIA OneWay Noncommercial'},
            'Qwen3.5 9B': {'status': (creative or {}).get('status', 'failed') if creative else ('failed' if 'Qwen' in engines else 'skipped'),
                           'license': 'Apache-2.0 (Qwen3.5)', 'runtime': 'Ollama, Q4_K_M'}}
    return {
        'schema_version': SCHEMA, 'application_version': __version__, 'created_at': datetime.now(timezone.utc).isoformat(),
        'audio': {'path': str(audio.path), 'name': audio.path.name, 'duration_seconds': audio.duration,
                  'sample_rate_original': audio.sample_rate_original, 'analysis_sample_rate': audio.sr,
                  'channels': audio.channels, 'sha256': audio.sha256},
        'genre': {'pl': item(mf.get('genre_pl'), trsrc), 'en': item(mf.get('genre_en'), desc_src),
                  'subgenres_pl': item(mf.get('subgenres_pl'), desc_src), 'subgenres_en': item(mf.get('subgenres_en'), desc_src)},
        'mood': {'pl': item(mf.get('mood_pl'), trsrc), 'en': item(mf.get('mood_en'), desc_src),
                 'emotional_changes_pl': item(mf.get('emotional_changes_pl'), desc_src), 'emotional_changes_en': item(mf.get('emotional_changes_en'), desc_src)},
        'instrumentation': {'pl': item(mf.get('instruments_pl'), trsrc), 'en': item(mf.get('instruments_en'), desc_src),
                            'production_style_pl': item(mf.get('production_style_pl'), trsrc), 'production_style_en': item(mf.get('production_style_en'), desc_src)},
        'vocals': {'pl': item(mf.get('vocals_pl'), trsrc), 'en': item(mf.get('vocals_en'), desc_src)},
        'dynamics_description': {'pl': item(mf.get('dynamics_pl'), trsrc), 'en': item(mf.get('dynamics_en'), desc_src)},
        'tempo': {'bpm': item(beat.get('bpm') if beat else dsp.get('bpm_alternative'), 'Beat This! (mediana odstępów)' if beat else 'Librosa'),
                  'local_bpm': beat.get('local_bpm') if beat else None, 'bpm_alternative': item(dsp.get('bpm_alternative'), 'Librosa')},
        'meter': item(beat.get('meter_estimate') if beat else None, 'Beat This!'),
        'musical_key': item(dsp.get('key_estimate'), 'Librosa'),
        'beats': {'items': beats, 'source': 'Beat This!' if beat else None, 'status': 'available' if beat else 'unavailable'},
        'downbeats': {'items': down, 'source': 'Beat This!' if beat else None, 'status': 'available' if beat else 'unavailable'},
        'strong_accents': dsp.get('strong_accents'),
        'sections': {'items': sections, 'source': 'SongFormer' if song else None, 'status': 'available' if song else 'unavailable'},
        'segments_detailed': {'items': segments_detailed(stats, segment_mf, translations, creative),
                              'basis': 'manual_corrections' if sections_override else 'SongFormer',
                              'description': 'Wartości liczbowe zmierzone (Librosa/Beat This!); opisy z Music Flamingo dla rzeczywistego fragmentu audio (inference_audio_range).'},
        'rhythm_verification': rhythm or {'status': 'unavailable'},
        'analysis_facts': facts or {},
        'energy_curve': {'source': 'Librosa', 'time_seconds': dsp.get('time_axis'), 'rms': dsp.get('rms'),
                         'relative_energy': dsp.get('energy'), 'windows': dsp.get('windows')},
        'frequency_analysis': {'source': 'Librosa', 'band_share': dsp.get('frequency_band_share'),
                               'spectral_centroid_hz': dsp.get('spectral_centroid_hz'), 'spectral_flux': dsp.get('spectral_flux'),
                               'chroma': dsp.get('chroma'), 'mel_spectrogram_db': dsp.get('mel_spectrogram_db')},
        'musical_description_pl': item(mf.get('musical_description_pl'), trsrc),
        'musical_description_en': item(mf.get('musical_description_en') or mf.get('raw_en'), desc_src),
        'visual_recommendations': {
            'aesthetic_pl': item(ct.get('aesthetic_pl'), qsrc), 'aesthetic_en': item(ct.get('aesthetic_en'), qsrc),
            'color_palette': item(ct.get('palette'), qsrc),
            'editing_pace_pl': item(ct.get('editing_pace_pl'), qsrc), 'editing_pace_en': item(ct.get('editing_pace_en'), qsrc),
            'shot_length_seconds': item(ct.get('shot_length_seconds'), qsrc),
            'lighting_pl': item(ct.get('lighting_pl'), qsrc), 'lighting_en': item(ct.get('lighting_en'), qsrc),
            'camera_movement_pl': item(ct.get('camera_movement_pl'), qsrc), 'camera_movement_en': item(ct.get('camera_movement_en'), qsrc),
            'note': 'Kopia skrócona z creative_suggestions.track; nie jest wynikiem analizy audio.'},
        'translations_pl': translations or {'status': 'unavailable'},
        'creative_suggestions': creative or {'status': 'unavailable'},
        'model_metadata': meta,
        'acestep_understanding': ({**acestep, 'claims_vs_measurement': model_claims_check(
            acestep.get('answers'), beat.get('bpm') if beat else None,
            beat.get('meter_estimate') if beat and isinstance(beat.get('meter_estimate'), int) else None)}
            if isinstance(acestep, dict) else acestep),
        'music_flamingo': ({**music, 'claims_vs_measurement': model_claims_check(
            music.get('answers'), beat.get('bpm') if beat else None,
            beat.get('meter_estimate') if beat and isinstance(beat.get('meter_estimate'), int) else None)}
            if isinstance(music, dict) else music), 'benchmark': bench or {}, 'warnings': warnings or [],
        'manual_corrections': {'sections': sections_override or []},
        'dsp': {'source': 'Librosa', 'onset_strength': dsp.get('onset_strength'), 'silence_regions': dsp.get('silence_regions'),
                'fade_out_detected': dsp.get('fade_out_detected')},
        'cut_candidates': cuts,
        'production_constraints': production.build(creative, facts, segments_detailed(stats, segment_mf, translations, creative)),
    }


def export(result, folder):
    p = Path(folder)
    p.mkdir(parents=True, exist_ok=True)
    public = {k: v for k, v in result.items() if not k.startswith('_')}
    (p / 'analysis.json').write_text(json.dumps(public, ensure_ascii=False, indent=2), encoding='utf-8')
    (p / 'benchmark.json').write_text(json.dumps(public.get('benchmark', {}), ensure_ascii=False, indent=2), encoding='utf-8')
    with (p / 'beats.csv').open('w', newline='', encoding='utf-8-sig') as f:
        w = csv.writer(f)
        w.writerow(['time_seconds', 'kind', 'source'])
        for kind in ('beats', 'downbeats'):
            for t in public.get(kind, {}).get('items') or []:
                w.writerow([f'{t:.3f}', kind, 'Beat This!'])
    with (p / 'sections.csv').open('w', newline='', encoding='utf-8-sig') as f:
        w = csv.writer(f)
        w.writerow(['id', 'start_seconds', 'end_seconds', 'duration_seconds', 'type', 'local_bpm', 'meter', 'beats', 'bars',
                    'energy_mean_relative', 'energy_max_relative', 'dynamics_db', 'intensity_trend', 'mf_status'])
        for x in public.get('segments_detailed', {}).get('items') or []:
            w.writerow([x['id'], x['start'], x['end'], x['duration'], x['type'], x['local_bpm'], x['meter'], x['beat_count'],
                        x['bar_count'], x['energy_mean_relative'], x['energy_max_relative'], x['dynamics_range_db'],
                        x['intensity_trend'], x['music_flamingo'].get('status')])
    with (p / 'cut_candidates.csv').open('w', newline='', encoding='utf-8-sig') as f:
        w = csv.writer(f)
        w.writerow(['time_seconds', 'kind', 'relative_strength', 'source', 'segment_id'])
        for c in public.get('cut_candidates', {}).get('items') or []:
            w.writerow([c['time'], c['kind'], c.get('relative_strength'), c['source'], c.get('segment_id')])
    a = public.get('audio', {})
    bpm = public.get('tempo', {}).get('bpm', {}).get('value')
    key = public.get('musical_key', {}).get('value')
    desc_pl = public.get('musical_description_pl', {}).get('value')
    desc_en = public.get('musical_description_en', {}).get('value')
    lines = [f"# Analiza muzyki: {a.get('name', '')}", f"\nDługość: {a.get('duration_seconds', 0):.2f} s",
             f"\nTempo (Beat This!, mediana odstępów): {bpm:.1f} BPM" if bpm else "\nTempo: brak",
             f"\nTonacja (szacunek DSP): {key}", "\n\n## Opis muzyczny (Music Flamingo)", desc_en or 'Brak wyniku.']
    if desc_pl:
        lines += ["\n_Tłumaczenie (Qwen):_ " + desc_pl]
    lines.append("\n\n## Segmenty")
    for x in public.get('segments_detailed', {}).get('items') or []:
        lines.append(f"\n### {x['id']} · {x['type']} · {x['start']:.2f}–{x['end']:.2f} s")
        lines.append(f"BPM lokalne: {x['local_bpm']}, beaty: {x['beat_count']}, takty: {x['bar_count']}, energia śr./maks.: "
                     f"{x['energy_mean_relative']}/{x['energy_max_relative']}, dynamika: {x['dynamics_range_db']} dB, trend: {x['intensity_trend']}")
        en = x['music_flamingo'].get('answers_en') or {}
        if en.get('description'):
            lines.append("\n" + en['description'])
        if x.get('translation_pl', {}).get('description'):
            lines.append("\n_PL:_ " + x['translation_pl']['description'])
    cr = public.get('creative_suggestions') or {}
    if cr.get('track'):
        t = cr['track']
        lines += ["\n\n## Sugestie wizualne (Qwen — propozycja kreatywna, nie wynik analizy)",
                  f"\nEstetyka: {t.get('aesthetic_pl')}", f"\nPaleta: " + ", ".join(c.get('hex', '') for c in t.get('palette', [])),
                  f"\nTempo montażu: {t.get('editing_pace_pl')}", f"\nOświetlenie: {t.get('lighting_pl')}",
                  f"\nKamera: {t.get('camera_movement_pl')}"]
    lines += ["\n\n## Ostrzeżenia"] + ['- ' + x for x in public.get('warnings', [])]
    (p / 'analysis.md').write_text('\n'.join(lines), encoding='utf-8')
