import numpy as np
try:
    import librosa
except Exception:
    librosa=None

def analyze(audio, cancel=None):
    if librosa is None: raise RuntimeError("Brak librosa w środowisku aplikacji.")
    y=audio.samples; sr=audio.sr; hop=512; nfft=2048
    rms=librosa.feature.rms(y=y,frame_length=nfft,hop_length=hop,center=True)[0]
    onset=librosa.onset.onset_strength(y=y,sr=sr,hop_length=hop)
    centroid=librosa.feature.spectral_centroid(y=y,sr=sr,n_fft=nfft,hop_length=hop)[0]
    flux=np.maximum(np.diff(librosa.feature.melspectrogram(y=y,sr=sr,n_fft=nfft,hop_length=hop),axis=1),0).mean(axis=0)
    chroma=librosa.feature.chroma_stft(y=y,sr=sr,n_fft=nfft,hop_length=hop).mean(axis=1)
    bpm, beat_frames=librosa.beat.beat_track(y=y,sr=sr,hop_length=hop,units="frames")
    beat_times=librosa.frames_to_time(beat_frames,sr=sr,hop_length=hop)
    bpm=float(np.ravel(bpm)[0]) if np.size(bpm) else None
    times=librosa.frames_to_time(np.arange(len(rms)),sr=sr,hop_length=hop)
    spec=librosa.feature.melspectrogram(y=y,sr=sr,n_fft=nfft,hop_length=hop,power=2)
    freqs=librosa.mel_frequencies(n_mels=spec.shape[0],fmin=0,fmax=sr/2)
    bands=[]
    for lo,hi,name in [(0,250,"low"),(250,4000,"mid"),(4000,sr/2,"high")]:
        m=(freqs>=lo)&(freqs<hi); bands.append(float(spec[m].sum()/(spec.sum()+1e-12)))
    # Krumhansl-Schmuckler profile, explicitly heuristic.
    maj=np.array([6.35,2.23,3.48,2.33,4.38,4.09,2.52,5.19,2.39,3.66,2.29,2.88]); minr=np.array([6.33,2.68,3.52,5.38,2.60,3.53,2.54,4.75,3.98,2.69,3.34,3.17])
    names=['C','C#','D','D#','E','F','F#','G','G#','A','A#','B']; corr=[]
    c=(chroma-chroma.mean())/(chroma.std()+1e-9)
    for i in range(12): corr += [(float(np.corrcoef(c,np.roll(maj,i))[0,1]),names[i]+" major"),(float(np.corrcoef(c,np.roll(minr,i))[0,1]),names[i]+" minor")]
    valid=[pair for pair in corr if np.isfinite(pair[0])]; key=sorted(valid,reverse=True)[0][1] if valid else None
    peaks=librosa.onset.onset_detect(onset_envelope=onset,sr=sr,hop_length=hop,backtrack=False,units="time")
    windows=[]
    step=max(1,int(round(5*sr/hop)))
    for start in range(0,len(rms),step):
        end=min(len(rms),start+step); windows.append({"time":round(float(times[start]),3),"rms":float(np.mean(rms[start:end])),"energy":float(np.mean(rms[start:end]**2)),"onset_strength":float(np.mean(onset[start:min(end,len(onset))])) if start<len(onset) else 0,"spectral_centroid_hz":float(np.mean(centroid[start:end]))})
    # Silence regions: RMS threshold relative to track peak.
    silent=rms < max(float(rms.max())*0.025,1e-5); runs=[]; begin=None
    for i,v in enumerate(np.r_[silent,False]):
        if v and begin is None: begin=i
        elif not v and begin is not None:
            if times[min(i-1,len(times)-1)]-times[begin]>=0.5:runs.append({"start":round(float(times[begin]),3),"end":round(float(times[min(i,len(times)-1)]),3)})
            begin=None
    fade=bool(len(rms)>2 and np.mean(rms[-max(1,int(sr/hop*5)):])<np.mean(rms[-max(2,int(sr/hop*20)):-max(1,int(sr/hop*5))])*0.75)
    accents=sorted([{"time":round(float(t),3),"strength":float(onset[min(int(t*sr/hop),len(onset)-1)]),"source":"Librosa"} for t in peaks],key=lambda a:a["strength"],reverse=True)[:300]
    return {"source":"Librosa","bpm_alternative":bpm,"key_estimate":key,"chroma":chroma.tolist(),"rms":rms.tolist(),"energy":(rms**2).tolist(),"onset_strength":onset.tolist(),"spectral_centroid_hz":centroid.tolist(),"spectral_flux":flux.tolist(),"time_axis":times.tolist(),"mel_spectrogram_db":librosa.power_to_db(spec,ref=np.max).tolist(),"frequency_band_share":{"low":bands[0],"mid":bands[1],"high":bands[2]},"windows":windows,"strong_accents":accents,"silence_regions":runs,"fade_out_detected":fade,"cut_candidates":[{"time":a["time"],"kind":"onset_peak","relative_strength":a["strength"],"source":"Librosa"} for a in accents],"warnings":["Tonacja jest heurystycznym szacunkiem DSP.","Piki onset nie są oceną poprawności montażu."]}
