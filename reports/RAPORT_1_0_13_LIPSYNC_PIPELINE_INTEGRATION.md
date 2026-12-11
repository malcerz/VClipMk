# Raport VClipMk 1.0.13 – rzeczywista integracja Lip-Sync (MuseTalk 1.5) z procesem produkcji

Data: 2026-12-11  
Środowisko docelowe: Windows 11, GPU RTX 5070 Ti 16 GB VRAM, katalog izolacji `J:\VClipMk\`

## 1. Przyczyna problemu w wersji 1.0.12

W wersji 1.0.12 etap P5.5 (MuseTalk 1.5) był gotowy jako niezależny worker, ale nie był spięty z właściwym procesem produkcji:

1. `Orchestrator.BAND_KEYS` pomijało wszystkie pięć parametrów `lipsync_*`, więc ustawienia GUI nie trafiały do Reżysera, budżetu ani unieważniania cache montażu.
2. `src/director/performance.py` w `allocate_performance()` nie tworzył rzeczywistych klipów wokalnych (`lipsync_required=True`) powiązanych z `vocal_timeline.json`, a podsumowanie `plan_lipsync_summary()` było jedynie statystyką.
3. `src/clipbank/integrate.py` pozwalał klipom instrumentalnym typu A (`no_vocals`) zastępować wszystkie sloty zespołu przy limicie banku 100%, zamiast wykluczać je dla ujęć wokalnych Lip-Sync.
4. `src/production/orchestrator.py` nie wywoływał `src.lipsync.runner` po P5 w `run_shots()` i `run_auto()`, a ręczne uruchomienie w GUI nie rejestrowało wyniku w `VideoAssetStore`.
5. `FaceTracker.reference_embedding()` w `src/lipsync/worker.py` zwracał embedding całego obrazu nawet wtedy, gdy referencja nie miała wykrywalnej twarzy, co powodowało odrzucanie klatek rzeczywistego klipu jako niedopasowanych.
6. `src/videogen/plan.py` wymuszał `audio_sync` (eksperymentalne A2V LTX) także wtedy, gdy wybrano silnik `musetalk`.

## 2. Zakres wprowadzonych zmian

- **Propagacja ustawień i unieważnianie cache** (`src/production/orchestrator.py`, `src/production/state.py`, `src/director/adapters.py`, `src/gui/director_tab.py`):
  - Dodano `lipsync_enabled`, `lipsync_engine`, `lipsync_vocal_gender`, `lipsync_vocal_share`, `lipsync_use_isolated_vocals` do `BAND_KEYS`, domyślnych wejść projektu, adaptera `neutral` (`generation_queue.json`) oraz synchronizacji trybu zaawansowanego z `production.json`.
  - Włączenie lub zmiana parametrów Lip-Sync unieważnia `montage` (cofając akceptację scenariusza do przeliczenia występu) bez powtarzania P1/P2 i bez unieważniania fabuły.
- **Rzeczywiste planowanie śpiewu i separacja ról** (`src/director/performance.py`, `src/clipbank/integrate.py`, `src/director/engine.py`, `src/director/validate.py`):
  - `allocate_performance()` najpierw identyfikuje potwierdzone okna aktywnego wokalu (`allow_singing_lips=True`, nigdy instrumentalne intro/przerwy/outro), rezerwuje ujęcia śpiewające z `lipsync_required=True`, `lipsync_engine`, `vocalist_id`, `vocal_mode`, `audio_binding`, `required_frame_range`, `song_id`, `production_status="lipsync_pending"` (w proporcji do `lipsync_vocal_share`), a dopiero potem dobiera ujęcia instrumentalne.
  - Ścisła separacja banku klipów na typ A (`no_vocals`), typ B (`lipsync_base`) i typ C (`lipsync.mp4` przypisane do konkretnego projektu i zakresu audio): typ A nigdy nie zastępuje ujęcia wymagającego Lip-Sync nawet przy 100% udziale banku.
  - Gdy brakuje bazy typu B, generowana jest baza LTX na podstawie referencji wokalisty zespołu (a jej brak jest raportowany przed storyboardem jako konflikt).
  - Poprawiono obsługę `from_references` w `validate.bible()` oraz uzupełnianie brakującej lokalizacji sceny/studia w `band_bible()`.
- **Wykonanie P5.5, rejestr wersji i montaż P6/P7** (`src/production/orchestrator.py`, `src/videogen/assets.py`, `src/editing/selector.py`, `src/lipsync/sync_guard.py`, `src/lipsync/worker.py`, `src/videogen/plan.py`):
  - Dodano `Orchestrator.run_lipsync()` po P5 (sekwencyjnie, jedno ładowanie MuseTalk FP16 na kolejkę), `check_pending_lipsync()`, `replace_lipsync_with_cutaway()` oraz `recalculate_lipsync()` („Przelicz ujęcia Lip-Sync”).
  - `VideoAssetStore.register_lipsync_version()`, `revert_lipsync()`, `set_lipsync_error()` i `waive_lipsync()` zapisują wyniki P5.5 jako pełnoprawne wersje w `video_assets.json` (bez nadpisywania wersji bazowej LTX/bank).
  - `accept_shots()` oraz `run_edit()` blokują eksport, jeśli wymagane ujęcie Lip-Sync nie ma wykonanej synchronizacji (bez cichego fallbacku).
  - `selector.select_segments_for_shots()` wymusza `speed=1.0` oraz wyrównuje `source_in_frame` względem `(shot.start - audio_start_s) * src_fps`, zachowując dokładną synchronizację przy zmianie cięć w montażu.
  - `run_edit()` loguje do `logs\vclipmk.log` (`export.lipsync`) rzeczywiste pliki `lipsync.mp4` kierowane do renderera.
- **Poprawki stabilności z logów produkcyjnych (`§8A` i `§8B`) i GUI**:
  - `src/director/stages.py` (`shot_plan`): automatyczne rekurencyjne dzielenie wadliwej partii JSON po błędzie `LLMError` (`Unterminated string`) i zwięzłe ponowienie pojedynczego klipu bez utraty poprawnych partii.
  - `src/editing/renderer.py` + `src/gui/production_view.py` / `editing_tab.py`: zwalnianie uchwytów `QMediaPlayer` we wszystkich oknach przed eksportem, wielokrotna próba `os.replace(tmp_out, out_p)` przy blokadzie pliku (`WinError 5`), a przy trwałej blokadzie zachowanie poprzedniego eksportu i zapis nowego renderu pod bezpieczną nazwą z sygnaturą czasu.
  - `src/gui/production_view.py` + `src/gui/video_tab.py`: przedakceptacyjne podsumowanie Lip-Sync w Scenariuszu (status, silnik, czas aktywnego wokalu, zadany i zaplanowany udział, liczba klipów Lip-Sync / baz banku / baz LTX oraz ostrzeżenie przy zerowym planie mimo kwalifikującego wokalu), akcja „Przelicz ujęcia Lip-Sync”, licznik P5.5 w „3. Ujęcia” oraz rejestrowane przyciski „Ponów Lip-Sync / Odrzuć Lip-Sync / Zastąp przebitką”.

## 3. Wyniki testów

### Testy jednostkowe

Polecenie: `. .\scripts\project_env.ps1; J:\VClipMk\.venv310\Scripts\python.exe -m unittest discover -s tests -p "test_1_0_*.py" -v`

- `test_1_0_10_silent_logging_export.py` — 6/6 OK
- `test_1_0_11_musetalk_lipsync.py` — 6/6 OK
- `test_1_0_12_hotfix_vocal_timeline.py` — 5/5 OK
- `test_1_0_13_lipsync_pipeline.py` — 6/6 OK (propagacja ustawień i unieważnianie cache, planowanie śpiewu poza sekcjami instrumentalnymi, blokada typu A banku przy 100% limicie, rejestr wersji Lip-Sync i blokada `speed=1.0` w selektorze, podział partii JSON `5_shot_plan`, obsługa `WinError 5` przy eksporcie).
- Razem: **23/23 OK** + test dymny Qt offscreen (`ProductionView`, `VideoTab`, `EditingTab`).

### Testy rzeczywistego pipeline'u na wyizolowanej kopii

Na kopii projektu i wyizolowanej kopii `ClipBank` (oryginały pozostały nienaruszone; brak zapisów w `logs\write_guard.log`):

1. **Plan całego utworu (183,0 s, 9:16, 480p, `band_share=100%`, `MalcerzPostWave`, `clip_bank_max_share=100%`)**:
   - **Lip-Sync ON (`lipsync_vocal_share=40%`)**: aktywny wokal zespołu `85,25 s`, cel śpiewu `34,08 s`, zaplanowano `31,92 s` w **9 klipach Lip-Sync** (`PERF_003..PERF_024`, później zmapowanych na `CLIP_034..CLIP_042`); **21/21** ujęć instrumentalnych z banku Google Flow; **0** ujęć śpiewających we fragmentach instrumentalnych.
   - **Lip-Sync OFF**: **0** klipów Lip-Sync, **30/30** ujęć instrumentalnych z banku.
   - **Lip-Sync ON + `lipsync_vocal_share=0%`**: **0** klipów Lip-Sync, **30/30** ujęć instrumentalnych z banku.
2. **Pełny przebieg `run_auto` na krótkim fragmencie (22,0 s: 4,0–26,0 s, 480p24 9:16 H.265 NVENC, bez skalowania AI)**:
   - Czas całkowity `274,9 s`: P3 scenariusz + P4 FLUX (`LOC_82` i `CLIP_037:start` z portretem wokalistki) + P5 LTX-2.5 INT8 (`CLIP_037_v001.mp4`, `71,25 s`, bez wymuszonego A2V) + **P5.5 MuseTalk 1.5 FP16** (`CLIP_037_v002.mp4`, wykryto **88/121** klatek twarzy, inferencja `1,751 s` przy `50,27 kl./s`, szczyt VRAM `4,946 GiB`, `av_delta_ms = 0,02 ms`) + P6/P7 montaż i eksport (`17,719 s`, `7 699 995 B`, `sync_pass=True`).
   - Oś czasu montażu wykorzystała bezpośrednio `CLIP_037_v002.mp4` (`speed=1.0`, `source_in_frame=0..92`, `lipsync_required=True`) wyłącznie w oknie wokalnym `14,75–18,58 s`, podczas gdy intro `4,0–7,33 s`, łącznik `11,04–14,75 s` i koniec `18,58–26,0 s` wykorzystały instrumentalne klipy Google Flow z banku (`CLIP_034`, `CLIP_035`, `CLIP_036`, `CLIP_038`, `CLIP_039`).
3. **Przeliczenie Lip-Sync dla istniejącego projektu (`recalculate_lipsync`)**:
   - Zachowano 11 scen fabularnych oraz cache P1/P2 i dodano 9 ujęć Lip-Sync (`v004`).
4. **Materiały testowe zapisane lokalnie dla oceny użytkownika** (poza repozytorium Git):
   - `J:\VClipMk\temp\lipsync_e2e_review_1_0_13\excerpt_480p24_9x16_ROBOCZY.mp4`
   - `J:\VClipMk\temp\lipsync_e2e_review_1_0_13\CLIP_037_original.mp4`
   - `J:\VClipMk\temp\lipsync_e2e_review_1_0_13\CLIP_037_lipsync.mp4`
   - `J:\VClipMk\temp\lipsync_e2e_review_1_0_13\clip037_orig_vs_lipsync.jpg`
   - `J:\VClipMk\temp\lipsync_e2e_review_1_0_13\final_timeline_strip.jpg`
