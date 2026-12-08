# VClipMk 1.0.6 — Synchronizacja występów z wokalem, Bank klipów zespołu i ACE-Step Music Understanding

Data: 2026-12-08 · wersja `1.0.6` · gałąź `main`.

**Status: PASS** — wszystkie testy jednostkowe, regresji, weryfikacja na kopii projektu użytkownika, generacja 1 instrumentalnego klipu 480p, test Banku klipów, porównanie ACE-Step 1.5 vs Music Flamingo oraz kontrola zapisów na `C:` zakończone wynikiem pozytywnym.

Testy na projekcie użytkownika wykonano wyłącznie na **kopii** w `temp/1_0_6_verify/copy_71s/` (71 s, 9:16, 480p). Nazwa utworu i prywatny tekst są pominięte. Odcisk SHA-256 oryginału przed i po testach jest identyczny (`e17777e6a20f19df`).

## 1. Zrealizowane zmiany

### 1.1 Mapa aktywności wokalnej (`vocal_timeline.json`)
- Nowy moduł `src/lyrics/vocal_timeline.py` generuje obowiązkową mapę aktywności wokalnej z `lyrics_alignment.json`, `lyrics_alignment.srt`, ręcznych korekt, izolowanego wokalu Demucs (`cache/lyrics/<sha>/sep-*/vocals.wav`), `instrumental_regions`, `unidentified_fragments` oraz sekcji SongFormer.
- Rozróżniane stany: `instrumental`, `singing`, `spoken`, `whispered`, `uncertain`, `silence`. Brak napisów nie jest traktowany jako dowód braku wokalu (uwzględniane są `unidentified_fragments` oraz energia Demucs).
- `global_offset_seconds` stosowany jest **dokładnie raz** (`offset_applied_once: true`), nigdy podwójnie na SRT.
- W prostym interfejsie (`ProductionView`) dodano podgląd mapy wokalu (`VocalTimelinePanel`) z ręczną korektą dowolnego przedziału czasowego.

### 1.2 Rozdzielenie typów występów i naprawa promptów (CLIP_005, CLIP_010)
- Każdy klip zespołu w `src/director/performance.py`, `adapters.py`, `videogen/plan.py` i `runner.py` posiada metadane: `vocal_mode` (`no_vocals`/`singing`/`spoken`/`whispered`/`unknown`), `vocalist_mouth_visible`, `performance_venue`, `audio_binding` (`audio_sha256`, `offset_s`, `start_s`, `end_s`, `duration_s`, `source`, `lipsync_claimed: false`) oraz `sync_confidence`.
- Usunięto automatyczne dodawanie `"singing at the microphone"` w `member_text()`. Dla fragmentów instrumentalnych i ujęć całego zespołu w trybie `no_vocals` prompty jawnie określają brak śpiewu i zamknięte usta (`"The band performs an instrumental introduction. The vocalist remains silent, lips closed, waiting for the vocal entry. No singing, no speaking, no lip movement."`).
- Naprawiono przyczynę błędu `CLIP_010` (`performance_concert` / `LOC_81` z promptem studia): `stages.performance_prompts()` grupuje teraz partie wyłącznie po `shot_kind` (koncert i studio nigdy nie trafiają do jednego wywołania LLM).
- W `src/director/bandcheck.py` dodano walidację zgodności miejsca występu (koncert vs studio w `location_id`, `image_prompt_en`, `video_prompt_en`, `description_pl`), zakaz przenoszenia pogody/elementów fabularnych (np. deszcz, jezioro) do wnętrza studia/sceny oraz kontrolę sprzeczności wokalnych w promptach `no_vocals`.

### 1.3 Synchronizacja śpiewu w P5 i P6
- Klipy wokalne (`singing`/`spoken`/`whispered`) są na stałe powiązane z konkretną pozycją utworu (`audio_binding`) i **nie mogą być ponownie wykorzystywane** w innych miejscach utworu (zarówno w P3 `allocate_performance`, jak i w P6 `editing/planner.py` oraz `editing/selector.py`).
- P5 LTX-2.5 A2V przekazuje właściwy fragment oryginalnego audio lub izolowanego wokalu Demucs z `lipsync_claimed: false` (brak fałszywej deklaracji dokładnego lip-sync).
- W P6 dodano kontrolę zgodności na poziomie klatek (`vocal_timeline.check_frame_compliance`) przy każdej zmianie trybu/intensywności montażu.

### 1.4 Globalny Bank klipów zespołu (`J:\VClipMk\ClipBank\`)
- Nowy moduł `src/clipbank/store.py` (indeks SQLite `clipbank.sqlite`, definicje zespołów, referencje muzyków/scen/studiów, miniatury, metadane JSON, SHA-256, historia użyć) oraz `src/clipbank/integrate.py`.
- Ścisłe rozdzielenie `clips/16x9/` i `clips/9x16/` bez automatycznego kadrowania.
- Domyślnie do banku trafiają wyłącznie klipy `no_vocals` zaakceptowane przez użytkownika; klipy wokalne są odrzucane.
- Linkowanie do projektów przez twarde dowiązania NTFS (`hardlink`, bez duplikowania dużych plików); klipy z banku nie zużywają budżetu nowych generacji AI, ale wliczają się w planowany czas ekranowy zespołu.
- Usunięcie klipu używanego przez zapisane projekty jest blokowane wyjątkiem `ClipInUseError` z ostrzeżeniem w GUI.
- Dodano zakładkę **„Bank klipów”** (`src/gui/clipbank_tab.py`) w oknie głównym oraz kontrolki wyboru banku/zespołu/udziału (0–100 %) w prostym interfejsie (`ProductionView`).

### 1.5 ACE-Step 1.5 — szybka analiza muzyki
- Przeanalizowano istniejącą instalację `J:\Ace-Steps\` bez jej modyfikacji i bez ponownego pobierania modeli: `AceStepHandler.convert_src_audio_to_codes` (tokenizer 5 Hz z rzeczywistego audio) + `LLMHandler` (`acestep-5Hz-lm-1.7B`) + `understand_music`.
- Integracja przez odseparowany proces roboczy `src/analyzers/acestep_understanding/{worker,analyzer}.py` uruchamiany w `J:\Ace-Steps\python_embeded\python.exe` z przekierowaniem wszystkich cache/temp na `J:\VClipMk\`.
- Dodano wybór analizatora w GUI i pipeline: `ACE-Step — szybka analiza`, `Music Flamingo — szczegółowa analiza`, `Automatyczny`.
- Wyniki trafiają do `analysis.json` (`acestep_understanding`) z jawnym oznaczeniem źródła; pomiary BPM, beatów, długości i synchronizacji tekstu pozostają wyłącznie z Beat This!, Librosa, SongFormer i Demucs.

## 2. Wyniki testów

| Test | Wynik |
|---|---|
| `scripts/test_1_0_6_units.py` | **8/8 PASS** (mapa 71 s, offset 1×, korekta ręczna, intro bez śpiewu, błędy CLIP_010 / deszcz / wokal, P6 intensywność, ClipBank 16:9 vs 9:16 + hardlink + `ClipInUseError`, weryfikacja JSON ACE-Step) |
| Regresja: `1.0.5` / `1.0.4` / `1.0.3` | **57/57** · **48/48** · **83/83 PASS** (łącznie 196/196 PASS) |
| Kopia projektu użytkownika 71 s (`verify_1_0_6.json`) | Intro `0–19,08 s`: `instrumental` (`allow_singing_lips=false`); przerwy `49,4–51,7 s`, `58,9–61,3 s`: `instrumental`; nierozpoznany fragment `54,1–56,7 s`: `uncertain`; końcowy szept `61,5–63,0 s`: `whispered`; cisza `68,9–71,0 s`: `silence` |
| Montaż P6 po zmianie intensywności (kopia 71 s) | `calm 0.2` (16 ujęć), `standard 0.5` (21 ujęć), `dynamic 0.9` (60 ujęć): **0 błędów zgodności wokalnej** |
| Generacja 1 klipu 480p (9:16, `ltx25_nvfp4`, 49 kl.) | **PASS** (`77,1 s` z uruchomieniem ComfyUI, `480×832`, SHA-256 `f1738259c7bcd4b7…`, miniatura OK) |
| Testowy ClipBank + projekt 2 | Dodany do `clips/9x16/…`, dopasowany w `project_2` przez `hardlink` (`ai_budget_saved=1`), zapytanie `16:9` zwróciło 0 wyników (ścisła separacja orientacji) |
| GUI smoke (`VocalTimelinePanel`, `ClipBankTab`) | **PASS** (Qt `offscreen`, załadowana mapa wokalu i wiersze banku) |
| Monitor zapisów na `C:` (`monitor_c_writes.py`) | **0 naruszeń strażnika** (`guard: 0 lines`); wszystkie zdarzenia na `C:` pochodziły wyłącznie z procesów tła systemu (Tailscale, Antigravity) |
| Oryginalny projekt użytkownika | **Nietknięty** (`fp_before == fp_after == e17777e6a20f19df`) |

### Porównanie ACE-Step 1.5 vs Music Flamingo (utwór CC BY: `Lower_Loveday_-_Is_It_Right`, 180,06 s)

| Metryka | ACE-Step 1.5 (`acestep-5Hz-lm-1.7B` + `v15-turbo`) | Music Flamingo 2601 (NF4, istniejący wynik) |
|---|---|---|
| Źródło analizy | Rzeczywiste audio (`901` kodów 5 Hz = `180,2 s`) | Rzeczywiste audio (cały utwór + 12 segmentów) |
| Czas ładowania modeli | `58,24 s` (DiT+VAE `21,26 s` + LM `36,98 s`) | `12,19 s` |
| Czas inferencji | `34,98 s` (tokenizacja `6,37 s` + LM `28,62 s`) | `21,69 s` (utwór) + `174,25 s` (12 segmentów) |
| Łączny czas procesu | `104,77 s` (szczyt VRAM `7,74 GiB`) | `~33,9 s` (tylko utwór) / **`208,1 s`** (pełna analiza z segmentami) |
| Kompletność pól | 7/7 pól, spójny opis `619` znaków (gatunek, gitary, perkusja, bas, wokal, struktura, solówka) | 7/7 pól (krótsze podsumowanie utworu `111` zn. + szczegółowe opisy 12 segmentów) |
| Zgodność BPM z Beat This! (`136,36`) | Deklaracja `136 BPM` (nie zastępuje pomiaru) | Opis słowny (nie zastępuje pomiaru) |

**Wniosek:** ACE-Step 1.5 jest ok. **2× szybszy** niż pełna szczegółowa analiza Music Flamingo z segmentami (`104,8 s` vs `208,1 s`) i generuje bogaty opis całego utworu bezpośrednio z audio, natomiast Music Flamingo pozostaje lepszym wyborem dla szczegółowych opisów per segment.

## 3. Pliki

- **Nowe:** `src/lyrics/vocal_timeline.py`, `src/clipbank/{__init__,store,integrate}.py`, `src/analyzers/acestep_understanding/{__init__,analyzer,worker}.py`, `src/gui/clipbank_tab.py`, `scripts/test_1_0_6_units.py`, `scripts/run_1_0_6_verify.py`, `reports/1_0_6_evidence/verify_1_0_6.json`, `reports/RAPORT_1_0_6_VOCAL_SYNC_CLIP_BANK_ACESTEP.md`.
- **Zmienione:** `src/__init__.py`, `src/paths.py`, `src/pipeline.py`, `src/project/result.py`, `src/workers/analysis.py`, `src/director/{context,performance,bandcheck,stages,adapters,engine}.py`, `src/videogen/{plan,runner}.py`, `src/editing/{validation,planner,selector}.py`, `src/production/orchestrator.py`, `src/gui/{app,production_view}.py`, `README.md`.
