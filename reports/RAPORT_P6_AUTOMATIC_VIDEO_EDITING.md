# VClipMk 0.6.0 — P6: Automatic Music Video Editing

Data: 2026-12-07 · Sprzęt: NVIDIA GeForce RTX 5070 Ti 16 GB (Blackwell, SM 12.0), 64 GB RAM, sterownik 610.88, Windows 11, FFmpeg 8.1.1 (NVENC H.264/HEVC/AV1 + libx264/libx265/libaom-av1 + libass).
Status: **P6 zrealizowane** (pierwszy kompletny teledysk MP4/MKV wyrenderowany i zweryfikowany; ograniczenia opisane w §11). Etap P7 (skalowanie AI do 4K, interpolacja klatek) nie został rozpoczęty.

Dowody nieprywatne: `reports/p6_evidence/` (testy dokładności syntetycznej, benchmark enkoderów, zanonimizowane metryki ACE-Step, przykładowy `final_editing_plan.json` i zrzuty GUI z utworu CC BY **Rxbyn — „Bad Side”**, regresje P1–P5, weryfikacja anulowania GPU P5 i benchmark INT8 DiffVAE, podsumowanie monitora C:). Prywatne teledyski ACE-Step leżą wyłącznie w `projects/acestep_postpunk_95eb493b_p4economy/`, a plansze pełnego przeglądu wizualnego wyłącznie w `reports/p6_evidence/private/` (wykluczone z Git w `.gitignore`).

Ścieżki profilu użytkownika zapisano jako `%USERPROFILE%` / `%LOCALAPPDATA%`.

---

## 1. Architektura silnika montażowego (`src/editing/`)

Nowy, odseparowany moduł `src/editing/` (13 plików) oraz zakładka GUI `src/gui/editing_tab.py` wykorzystują istniejące wyniki P1–P5 (`analysis.json`, `lyrics_alignment.json`, `storyboard.json`, `editing_plan.json`, `visual_bible.json`, `image_assets.json`, `video_assets.json`, `generation_queue.json` i oryginalny plik audio) bez ponownego generowania materiałów i bez instalowania nowych modeli AI:

| Moduł | Rola |
|---|---|
| `src/editing/timeline.py` | Wymierna arytmetyka czasu (`fractions.Fraction`) i całkowite indeksy klatek, `probe_media()` (ffprobe z dokładną liczbą klatek, PTS, `r_frame_rate`/`avg_frame_rate`, `time_base` oraz rozróżnieniem pozycji ostatniej klatki od pełnej długości strumienia), konwersja FPS (16→24 FPS bez zmiany prędkości akcji), `ffmpeg_env()` (przekierowanie `TEMP/TMP` oraz `FONTCONFIG_FILE`/`FONTCONFIG_PATH` na `J:\VClipMk\cache\fontconfig`), weryfikacja ciągłości osi czasu. |
| `src/editing/validation.py` | Wczytywanie kompletu artefaktów P1–P5 (`ProjectBundle`), zbieranie `text_overlay` ze wszystkich źródeł P3/P4/P5, walidacja audio, brakujących/uszkodzonych klipów, wystarczalności długości i statusów akceptacji (`blocking_errors` vs `draft_only_issues`). |
| `src/editing/selector.py` | Inteligentny wybór fragmentów klipów: łączy wyniki P5 VideoQC (DINOv2, SFace) z analizą klatka po klatce (luminancja, chromatyczność CIE Lab ΔC, zamrożone ciągi, nagłe cięcia, Farneback optical flow) oraz intencją scenariusza i promptu (`intentional_fade_to_black`, `intentional_static`, `intentional_color_shift`). Unika powtarzania identycznych fragmentów i odróżnia wady poza używanym zakresem (`defect_outside_used_range`) od wad aktywnych — nigdy nie wymusza automatycznej regeneracji klipu. |
| `src/editing/planner.py` | Deterministyczny montaż rytmiczny na bazie planu P3 (nigdy nie zastępuje scenariusza LLM). 5 trybów (`script` domyślny, `calm`, `standard`, `dynamic`, `custom`) + suwak intensywności (`0..1`). Wykorzystuje beaty, downbeaty, strong_accents, cut_candidates, sekcje, energy_curve, `rhythm_unreliable_regions` i zsynchronizowane wersy P2. Zachowuje zablokowane i ręcznie edytowane ujęcia, nie tnie na każde uderzenie i nie przyspiesza spokojnej narracji z powodu BPM. Raportuje konflikty z konkretnymi propozycjami rozwiązań. |
| `src/editing/transitions.py` | Przejścia: `cut` (domyślne), `crossfade`, `fade_in`, `fade_out`, `dip_to_black`, `dip_to_white`, `smooth_left/right`, `wipe_left/right` (bez stroboskopu i losowości). Walidacja dodatkowych klatek zapasu (`handle_a_frames + handle_b_frames == T`) zapewnia **dokładnie 0 klatek skrócenia osi czasu i 0 ms dryfu audio**. |
| `src/editing/normalize.py` | Normalizacja strumieni (LTX 1280×704@24, Wan A14B 1280×720@16, proceduralne 1280×720@24 i inne) do domyślnych 1280×720, 24 FPS, SDR (`bt709`, zakres `tv`, `yuv420p`, `SAR 1:1`) bez rozciągania obrazu. Tryby dopasowania: `crop`, `letterbox`, `match_frame`. |
| `src/editing/color.py` | Opcjonalna, nieniszcząca korekcja kolorów (`eq`, `colorbalance`) oraz konserwatywna harmonizacja ekspozycji wyłącznie **wewnątrz sceny** (±0,05 jasności), zachowująca celowe różnice palet Visual Bible między scenami. |
| `src/editing/subtitles.py` | Silnik napisów i `text_overlay` z pełną obsługą polskich znaków UTF-8 (generowanie ASS dla `libass` + identyczna lista zdarzeń dla podglądu Qt): `text_overlay` z P3/P4/P5, opcjonalny tekst piosenki P2, tytuł, napisy początkowe i końcowe, font, pozycja, rozmiar, kolor, przezroczystość, obrys, animacje (`none`, `fade`, `slide_up`), główny wyłącznik wszystkich napisów. |
| `src/editing/audio.py` | Oryginalny plik muzyczny jako jedyna domyślna ścieżka audio (usuwa dźwięk z modeli wideo), bez normalizacji i zmian dynamiki bez zgody użytkownika. MKV: `-c:a copy` bez rekompresji dla wszystkich kodeków; MP4: stream copy dla AAC/MP3/ALAC albo AAC 320 kbps z jawnym komunikatem o rekompresji; weryfikacja synchronizacji początku/końca, opóźnienia enkodera i braku obcięcia końcówki. |
| `src/editing/renderer.py` | Jednoprzebiegowy renderer FFmpeg (`-filter_complex_script` w `J:\VClipMk\temp\`, grupowanie przejść `xfade` + `concat` zapewniające niski RSS bez ładowania wszystkich klipów do RAM), NVENC RTX 5070 Ti (`h264_nvenc`, `hevc_nvenc`, `av1_nvenc`) + CPU fallback (`libx264`, `libx265`, `libaom-av1`), telemetria CPU/GPU/VRAM/RAM/W/J, `keep_awake()`, zapis atomowy i usuwanie niepełnych plików po anulowaniu. |
| `src/editing/preview.py` | Podgląd z oryginalnym audio jako zegarem nadrzędnym oraz selektywny cache proxy na J: (`projects/<proj>/editing/preview_cache/`) generowany wyłącznie dla zmienionych ujęć z przejściami/efektami. |
| `src/editing/store.py` | Zapis atomowy `projects/<proj>/editing/final_editing_plan.json` oraz stos cofania/ponawiania (Undo/Redo). |
| `src/editing/auto.py` | 9-etapowy potok „Utwórz teledysk automatycznie” (§13) z blokadą finalnego eksportu dla brakujących/niezaakceptowanych klipów i jawną opcją eksportu roboczego. |
| `src/gui/editing_tab.py` | Zakładka **„Montaż”** w `MainWindow`: 7-ścieżkowa interaktywna oś czasu, odtwarzacz podglądu, inspektor ujęcia i kolorów, edytor napisów, panel eksportu i przycisk bezpośredniego przejścia do regeneracji klipu w P5. |

---

## 2. Przykładowy `final_editing_plan.json` (CC BY — Rxbyn „Bad Side”)

Pełny, zanonimizowany przykład (utwór CC BY 3.0): `reports/p6_evidence/example_final_editing_plan_cc_by.json`. Fragment struktury:

```json
{
  "format": "vclipmk.editing.final_plan",
  "format_version": 1,
  "project_id": "Rxbyn_-_Bad_Side_24090af9",
  "director_version": "v001",
  "audio": {
    "path": "datasets/cc_by/Rxbyn_-_Bad_Side.mp3",
    "duration_seconds": 216.555238,
    "codec": "mp3",
    "sample_rate": 44100,
    "channels": 2,
    "mode": "aac_compatible",
    "normalize": false
  },
  "video": {
    "width": 1280,
    "height": 720,
    "fps_rational": "24/1",
    "fps": 24.0,
    "timebase": "1/24",
    "pix_fmt": "yuv420p",
    "color_space": "bt709",
    "color_range": "tv",
    "fit_mode": "crop"
  },
  "editing": {
    "mode": "script",
    "mode_label_pl": "Zgodnie ze scenariuszem",
    "intensity": 0.5,
    "range_frames": [0, 720],
    "range_seconds": [0.0, 30.0]
  },
  "shots": [
    {
      "id": "SHOT_001",
      "scene_id": "SC01",
      "start_frame": 0,
      "end_frame": 77,
      "duration_frames": 77,
      "timecode_in": "00:00:00:00",
      "timecode_out": "00:00:03:05",
      "clip_id": "CLIP_001",
      "source_in_frame": 0,
      "source_out_frame": 77,
      "source_fps": "24/1",
      "speed": 1.0,
      "transition_in": {"type": "cut", "duration_frames": 0},
      "locked": false
    }
  ]
}
```

---

## 3. Wyniki testu rzeczywistego teledysku ACE-Step (§14)

Projekt: `projects/acestep_postpunk_95eb493b_p4economy` (wykorzystano w 100% istniejący scenariusz P3 `v002`, obrazy P4 i 19 klipów P5 — 15 AI LTX 1280×704@24 FPS + 4 proceduralne 1280×720@24 FPS; **0 klipów regenerowanych**).

> **Uwaga dotycząca długości audio:** rzeczywisty plik muzyczny projektu (`acestep_postpunk.flac`, 48 kHz stereo FLAC) ma długość dokładnie **84,000000 s** (2016 klatek @ 24 FPS), zweryfikowaną przez `ffprobe` i `analysis.json` (w treści zadania podano orientacyjnie ~103 s). Wszystkie eksporty zachowują dokładne 84,000 s obrazu i 84,000 s dźwięku.

- **Bramka akceptacji (§13):** próba finalnego eksportu bez `allow_draft=True` została **zablokowana** (wykryto 19/19 klipów z `accepted=False` w `video_assets.json`). Wszystkie poniższe pliki wyeksportowano w jawnym trybie eksportu roboczego (`allow_draft=True`).
- **Etap 1 — fragment 30 s (`ACE_STEP_P6_EXCERPT_30S.mp4`):** 720 kl. @ 24 FPS, 30,000 s wideo / 30,000 s audio (AAC 320k), render **1,674 s** (**430,11 FPS**), 20,13 MB, `sync_pass = true`.

### 3.1. Porównanie trzech intensywności montażu na tych samych 19 klipach

| Wariant | Plik w katalogu projektu | Tryb / intens. | Ujęcia | Śr. dł. ujęcia [s] | Zakres ujęć [s] | Cięcia muzyczne | Konflikty zgłoszone | Czas renderu [s] | Śr. FPS | Rozmiar [MB] | Sync A/V (Δ) |
|---|---|---|---:|---:|---|---:|---:|---:|---:|---:|---|
| **STANDARD** | `ACE_STEP_P6_STANDARD.mp4` | `script` / 0,50 | **24** | 3,500 | 3,04–4,42 | 95,7 % | 0 | **4,023** | **501,1** | 48,87 | **PASS (0,000 s)** |
| **DYNAMIC** | `ACE_STEP_P6_DYNAMIC.mp4` | `dynamic` / 0,75 | **71** | 1,183 | 1,00–2,29 | 100,0 % | **4**¹ | **6,761** | **298,2** | 50,72 | **PASS (0,000 s)** |
| **CALM** | `ACE_STEP_P6_CALM.mp4` | `calm` / 0,25 | **19** | 4,421 | 4,00–5,00 | 94,4 % | **4**² | **3,658** | **551,1** | 46,21 | **PASS (0,000 s)** |
| **MKV bezstratne audio** | `ACE_STEP_P6_STANDARD_LOSSLESS_AUDIO.mkv` | `script` / 0,50 | **24** | 3,500 | 3,04–4,42 | 95,7 % | 0 | **3,801** | **530,4** | 52,95 | **PASS (0,000 s, FLAC copy)** |

¹ **Konflikty `DYNAMIC` (4 sceny `SC01–SC04`):** `insufficient_unique_clips_for_dynamic` — tryb dynamiczny tworzy 15–21 ujęć na scenę przy 4–6 unikalnych klipach (np. SC01: 15 ujęć z 4 klipów). Silnik zgłosił konflikt z propozycjami i wykorzystał niepokrywające się fragmenty istniejących klipów bez ich regeneracji.
² **Konflikty `CALM` (4 sceny `SC01–SC04`):** `clip_shorter_than_mode_max` — tryb spokojny (intensywność 0,25) oczekuje ujęć do 10,0 s, podczas gdy istniejące klipy mają maks. 5,04 s (121 kl.@24 FPS). Silnik zgłosił konflikt, zaproponował rozwiązania (ograniczenie do 5,04 s, dodanie crossfade, delikatne zwolnienie 0,85× lub dogenerowanie dłuższych klipów w P5) i bezpiecznie dopasował ujęcia do 4,0–5,0 s bez błędów osi czasu.

### 3.2. Weryfikacja `CLIP_002`, `CLIP_004`, `CLIP_008` i `CLIP_017` + rzeczywisty przegląd całego filmu

Wygenerowano plansze kontrolne dla **wszystkich 24 ujęć** filmu `ACE_STEP_P6_STANDARD.mp4` (klatka start/środek/koniec każdego ujęcia = 72 kadry + 5-klatkowe paski fokusowe dla `CLIP_002`, `CLIP_004`, `CLIP_008`, `CLIP_017`, zapisane wyłącznie lokalnie w `reports/p6_evidence/private/acestep_review/`) i obejrzano każdą planszę:

- **Błąd znaleziony i naprawiony podczas przeglądu wizualnego:** w pierwszym przebiegu `selector.py` liczył anomalię koloru pełnym ΔE (z kanałem luminancji L) względem mediany całego klipu. W klipach ściemniających się (`CLIP_004`, `CLIP_017`) jasny początek klipu (kl. 0–38) odbiegał luminancją od ciemnej mediany, przez co selektor omyłkowo odrzucał jasny początek i przesuwał okno na ciemną końcówkę (`39..118` i `48..121`). Po zmianie detekcji anomalii kolorystycznej na **chromatyczność CIE Lab ΔC `(a, b)`** i wzmocnieniu kary za nadmiarową statyczną czerń końcową (> 10 kl.) wyniki po ponownym renderze i weryfikacji wizualnej są bezbłędne:
  - **`CLIP_002` (`SHOT_002`, 93/121 kl.):** selektor rozpoznał zamierzoną zmianę światła z promptu (`intentional_color_shift=true`), wybrał zakres **`kl. 28..121`**, pomijając najostrzejszy początkowy pik żółci i płynnie pokazując przejście od ciepłej żółci ku chłodnemu fioletowi.
  - **`CLIP_004` (`SHOT_004`, 79/121 kl.):** selektor wybrał czysty zakres **`kl. 0..79`** (`window_penalty=0.0`, `defect_outside_used_range=true`). Końcowy blackout klipu (`kl. 112..120`) znajduje się poza użytym zakresem — brak czarnej dziury w ujęciu i **brak konieczności regeneracji klipu**.
  - **`CLIP_008` (`SHOT_009`, 87/121 kl.):** czysty zakres **`kl. 0..87`** (`window_penalty=0.0`); istniejące `text_overlay` **„wszystkie oddechy i słowa”** wyrenderowane ostro na środku strony notesu z polskim znakiem `ł` oraz płynnym pojawieniem i zniknięciem (`fade`).
  - **`CLIP_017` (`SHOT_021`, 73/121 kl.):** prompt (*„black ink expands… merging with the darkness until nothing but the black hole remains”*) poprawnie sklasyfikowany jako **`intentional_fade_to_black=true`**; selektor wybrał **`kl. 0..73`** (`window_penalty=0.0`), pokazując pełną dramaturgię rozlewania czarnego tuszu pochłaniającego litery aż do czerni przy 96%, bez marnowania ujęcia na 40 statycznych czarnych klatek z ogona (`kl. 81..120`).
- **Cały film (24 ujęcia, 0:00–1:24):** spójna estetyka akwarelowego szkicownika i Cold Wave w całym materiale; brak czarnych pasów na krawędziach (kadrowanie 1280×704 → 1280×720 bez rozciągania), płynne cięcia na granicach fraz, poprawny finał z proceduralnym czarnym ekranem (`CLIP_018/019`) i domykającym ujęciem ołówka (`SHOT_024`).

---

## 4. Benchmark eksportu (RTX 5070 Ti, pełny teledysk 84,0 s · 2016 kl. @ 24 FPS · 1280×720) (§15)

Dane pełne: `reports/p6_evidence/benchmark/p6_export_benchmark.json`.

| Konfiguracja | Enkoder / backend | Przejścia | Audio | Przygot. [s] | Render [s] | Śr. FPS | Rozmiar [MB] | FFmpeg RSS [MiB] | VRAM szczyt [MiB] | RAM sys. [GiB] | Moc śr./szczyt [W] | Energia [J] | Zgodność A/V (Δ) |
|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|---:|---|
| H.264 NVENC (cięcia) | `h264_nvenc` / GPU | Nie | AAC 320k | 0,005 | **4,05** | **498,3** | 47,76 | 636,6 | 1503,6 | 27,22 | 35,0 / 57,0 | 201,2 | **PASS (0,000 s)** |
| H.264 NVENC (przejścia) | `h264_nvenc` / GPU | Tak (7× xfade + fades) | AAC 320k | 0,005 | **4,19** | **480,7** | 48,84 | 845,1 | 1475,8 | 27,36 | 37,5 / 54,7 | 200,0 | **PASS (0,000 s)** |
| H.265 NVENC (cięcia) | `hevc_nvenc` / GPU | Nie | AAC 320k | 0,004 | **3,96** | **509,1** | 41,47 | 634,7 | 1462,9 | 27,09 | 36,1 / 53,7 | 180,4 | **PASS (0,000 s)** |
| H.265 NVENC (przejścia) | `hevc_nvenc` / GPU | Tak | AAC 320k | 0,005 | **4,27** | **472,1** | 42,56 | 840,5 | 1462,8 | 27,22 | 36,5 / 53,3 | 193,8 | **PASS (0,000 s)** |
| **AV1 NVENC (cięcia)** | `av1_nvenc` / GPU | Nie | AAC 320k | 0,005 | **3,88** | **519,9** | 53,96 | 683,2 | 1491,1 | 27,11 | 37,5 / 52,8 | **175,7** | **PASS (0,000 s)** |
| AV1 NVENC (przejścia) | `av1_nvenc` / GPU | Tak | AAC 320k | 0,006 | **4,27** | **472,4** | 54,78 | 852,7 | 1491,1 | 27,30 | 49,1 / 52,1 | 212,7 | **PASS (0,000 s)** |
| H.264 CPU fallback | `libx264` / CPU | Nie | AAC 320k | 0,007 | 9,05 | 222,8 | 41,15 | 833,5 | 1213,3¹ | 27,29 | 20,5 / 51,1 | 159,2 | **PASS (0,000 s)** |
| H.265 CPU fallback | `libx265` / CPU | Nie | AAC 320k | 0,005 | 25,51 | 79,0 | **30,10** | 1133,3 | 1213,6¹ | 27,39 | 11,6 / 13,1 | 327,5 | **PASS (0,000 s)** |
| **MKV + FLAC bez rekompr.** | `h264_nvenc` / GPU | Nie | **FLAC copy** | 0,004 | **3,80** | **530,4** | 52,95 | 646,8 | 1465,7 | 26,85 | 33,9 / 54,3 | 176,2 | **PASS (0,000 s)** |

¹ Bazowe zajęcie VRAM pulpitu wynosiło ~1213 MiB; NVENC dokłada zaledwie ~250–290 MiB VRAM. Szczytowy RSS procesu FFmpeg to **635–853 MiB** dla wszystkich wariantów NVENC (potwierdzenie przetwarzania strumieniowego — klipy nie są wczytywane w całości do RAM). Czas przygotowania grafu filtrów: **4–7 ms**.

---

## 5. Testy dokładności i pomiary synchronizacji (§16)

`scripts/test_p6_accuracy.py` (projekt syntetyczny 12,000 s / 288 kl. @ 24 FPS, mieszane źródła 1280×704@24 FPS + Wan-like 1280×720@16 FPS + 1280×720@24 FPS, znaczniki audio 1 kHz dokładnie w `0,500 s`, `6,000 s`, `11,500 s`): **15/15 PASS** (`reports/p6_evidence/accuracy/p6_accuracy_tests.json`).

| Test | Zmierzony wynik z pliku wynikowego | Status |
|---|---|---|
| Dokładność liczby klatek i brak luk | 288 / 288 klatek (`ffprobe` + pełny dekod RGB), 0 luk | **PASS** |
| Dokładność punktów cięcia (granice 48, 96, 144, 192, 240) | **0 błędnych klatek** (`48: RED→GREEN`, `96: GREEN→BLUE`, `144: BLUE→YELLOW`, `192: YELLOW→RED`, `240: RED→GREEN`) | **PASS** |
| Synchronizacja audio MKV (FLAC stream copy) — start / środek / koniec | `0,500042 s` (+0,042 ms) / `6,000042 s` (+0,042 ms) / `11,500042 s` (+0,042 ms) → **dryf 0,000 ms**, bez rekompresji | **PASS** |
| Synchronizacja audio MP4 (AAC 320k) — start / środek / koniec | `0,500042 s` (+0,042 ms) / `6,000042 s` (+0,042 ms) / `11,500042 s` (+0,042 ms) → **dryf 0,000 ms**, `encoder_delay = 0,0 ms`, `Δ(V−A) = 0,000 s` | **PASS** |
| Konwersja **16 → 24 FPS** bez zmiany prędkości akcji | Przesunięcie znacznika ruchu na 2,0 s: **388,0 px** (16→24 FPS) vs **401,0 px** (24 FPS), środek w 447,5 px (oczekiwane 447,5 px) | **PASS** |
| Długość po dodaniu przejść (`fade_in`, `crossfade`, `dip_to_black`, `dip_to_white`, `fade_out`) | Dokładnie **288 klatek (12,000 s)**, **0 klatek skrócenia**, dryf audio **0,000 ms**; wizualnie: `fade_in f0 = 0,0`, `dip_black f96 = 21,9`, `dip_white f144 = 227,8`, `fade_out f287 = 6,1` | **PASS** |
| Dopasowanie obrazu bez rozciągania (`letterbox` 1280×704 → 1280×720) | Dokładne czarne pasy góra/dół (`lum = 0,0`), brak rozciągania | **PASS** |
| Napisy polskie UTF-8 (`zażółć gęślą jaźń`) + `text_overlay` + wyłącznik | Aktywna klatka: `max_diff = 210,0`, 495 zmienionych pikseli, znaki polskie potwierdzone wzrokowo; nieaktywna klatka: `MAE = 0,0`; przy `enabled=False`: 0 zdarzeń | **PASS** |
| Zgodność podglądu (proxy) z finalnym eksportem | 48/48 klatek, `MAE = 1,23 / 255` | **PASS** |
| Anulowanie eksportu | Status `cancelled`, brak pliku wynikowego i 0 plików `.tmp.mp4` | **PASS** |
| Zachowanie zablokowanych ujęć przy przeliczeniu montażu | Zablokowane ujęcie (`48..96, CLIP_002, src 16`) nienaruszone w trybie dynamicznym, 0 błędów osi | **PASS** |
| Obsługa brakującego i uszkodzonego klipu | Oba przypadki blokują eksport finalny (`missing_clip`, `corrupted_clip`), bez cichego zastępowania czernią | **PASS** |
| Zapis atomowy `final_editing_plan.json` + Undo/Redo | Pełne cofanie i ponawianie zmian + odczyt po zapisie | **PASS** |

---

## 6. GUI — zakładka „Montaż” (utwór CC BY: Rxbyn — „Bad Side”) (§10, §11)

`scripts/run_editing_gui_checks.py` (offscreen Qt z `QT_QPA_FONTDIR=C:\Windows\Fonts`, utwór CC BY 3.0): **11/11 PASS** (`reports/p6_evidence/gui/gui_editing_checks.json`).

Zweryfikowano: 7-ścieżkową oś czasu (11 ujęć, 1201 próbek fali audio, 391 beatów, 67 wersów), inspektor ujęcia (`SHOT_ID`, `CLIP_ID`, czas, zakres źródła, QC, akceptacja), krok klatka po klatce (`kl. 0 → 1 → 0`), przesuwanie granicy cięcia + cofanie i ponawianie (`77 → 89 → 77 → 89`), ochronę zablokowanego ujęcia podczas przeliczania w trybie Dynamicznym (11 → 23 ujęcia), napisy z polskimi znakami i główny wyłącznik (`8 → 0`), przejścia/prędkość/kolor, rzeczywiste odtwarzanie z oryginalnym audio jako zegarem (`4,62 s` z automatycznym selektywnym proxy w `editing/preview_cache/` na J:), bezpośrednie przejście do regeneracji klipu w zakładce „Wideo” (P5 — zaznaczone dokładnie `CLIP_002`), rzeczywisty eksport fragmentu z GUI (`h264_nvenc`, 3,47 MB w 0,667 s @ 287,9 FPS, Sync A/V OK) oraz czyste zamknięcie okna.

Zrzuty ekranu (utwór CC BY):

![Zakładka Montaż — wielościeżkowa oś czasu i inspektor ujęcia](p6_evidence/gui/gui_editing_timeline.png)
![Zakładka Montaż — edytor napisów z polskimi znakami](p6_evidence/gui/gui_editing_subtitles.png)
![Zakładka Montaż — panel eksportu MP4/MKV i NVENC](p6_evidence/gui/gui_editing_export.png)
![Zakładka Montaż — tryb dynamiczny z zachowaniem zablokowanego ujęcia](p6_evidence/gui/gui_editing_dynamic_replan.png)

---

## 7. Regresja P1–P5 oraz weryfikacje szczególne (§17)

### 7.1. Macierz regresji

| Test | Wynik | Dowód |
|---|---|---|
| P1 testy techniczne (`scripts/run_technical_checks.py`) | **PASS** (12 zakładek GUI w teście smoke) | `reports/TECHNICAL_CHECKS.json` |
| P2 testy jednostkowe (`.venv310` i `environments\lyrics`) | **37/37 PASS** i **37/37 PASS** | przebieg regresji P6 |
| P3 testy jednostkowe Reżysera z argumentami CC BY Rxbyn | **60/60 PASS** | `p6_evidence/regression/p3_director_60.json` |
| P4 testy jednostkowe (`environments\comfyui` i `.venv310`) | **94/94 PASS** i **92/92 PASS** | `p6_evidence/regression/p4_units_*.json` |
| P5 testy jednostkowe (`environments\comfyui` i `.venv310`) | **8/8 PASS** i **8/8 PASS** | `p6_evidence/regression/p5_units_*.json` |
| Niezmienność środowisk i ComfyUI | **PASS** — `.venv310` (78 pak.), `environments\lyrics` (122 pak.), `environments\comfyui` (93 pak.) i `engines\ComfyUI` (`e99239b`) w 100% identyczne przed/po | `p6_evidence/regression/freeze_*_{start,end}.txt` |

### 7.2. Wyjaśnienie różnicy: 60 testów P3 w raportach P3/P4 vs 34 testy w P5

W `scripts/test_director_units.py` (`main(argv)`, linie 481–487):
- uruchomienie **bez argumentów** wykonuje wyłącznie funkcję `synthetic()` → **34 testy**;
- uruchomienie **z 3 argumentami** (`<audio> <analysis.json> <lyrics_alignment.json>`) wykonuje dodatkowo `inputs()` i pełny `pipeline()` na rzeczywistych danych wejściowych → **34 + 26 = 60 testów**.

W raporcie P5 skrypt uruchomiono bez argumentów (stąd `34/34`), natomiast w P3, P4 i bieżącej regresji P6 uruchomiono pełny zestaw z plikiem CC BY Rxbyn, uzyskując **60/60 PASS**. Żadne testy P3 nie zostały usunięte ani zepsute.

### 7.3. Weryfikacja rzeczywistego zatrzymania GPU przy anulowaniu P5

`scripts/verify_p5_cancel_and_diffvae.py` (dane: `p6_evidence/regression/p5_cancel_and_diffvae_verify.json`) zmierzył jednocześnie czas powrotu klienta (`ComfyClient.run`) oraz rzeczywiste opróżnienie `/queue` (`queue_running == 0`) i spadek obciążenia GPU w NVML (`gpu_util <= 5%`):

| Etap przerwany | Powrót `ComfyClient.run` (HTTP `/interrupt`) | Stan GPU w chwili powrotu | Rzeczywiste opróżnienie `/queue` | Rzeczywiste zatrzymanie GPU (`gpu_util=0%`) | Zabicie procesu + zwolnienie VRAM (`stop()`) |
|---|---:|---|---:|---:|---|
| **Denoising** (`wan22_ti2v_5b_fp8`, krok 2) | **0,016 s** | `running=1`, `gpu_util=100%`, `230 W` | **1,033 s** | **1,420 s** (`running=0, gpu_util=0%`) | `0,026 s`, PID martwy, VRAM `14,24 → 1,17 GiB` |
| **VAE decode** (`VAEDecodeTiled`) | **0,015 s** | `running=1`, `gpu_util=100%`, `300 W` | **0,280 s** | **0,280 s** (`running=0, gpu_util=0%`) | jw. |

**Wniosek:** pomiar `0,02 s` z raportu P5 był wyłącznie czasem wysłania żądania `POST /interrupt`, kiedy GPU wciąż kończyło bieżący krok. Rzeczywista praca GPU **faktycznie kończy się poprawnie** po **0,28 s** (VAE decode) do **1,42 s** (denoising), a `ComfyServer.stop()` natychmiast kończy proces serwera i zwalnia cały VRAM do bazowych 1,17 GiB.

### 7.4. Potwierdzony benchmark `ltx25_int8_diffvae` (rekomendowana konfiguracja jakościowa)

W raporcie P5 czas wariantu `ltx25_int8_diffvae` (~57 s) był estymacją z wariantu NVFP4 DiffVAE. W P6 wykonano pełny rzeczywisty benchmark (`1280×704`, 121 kl.@24 FPS, two-stage x2, `--reserve-vram 3.0`, 1 przebieg zimny + 2 ciepłe):

| Przebieg | Czas całkowity [s] | Etapy [s]: load / TE / denoise / DiffVAE / enc | Gen FPS | s/s | VRAM szczyt [GiB] | RSS [GiB] | RAM [GiB] | Moc śr. [W] | Energia [J] |
|---|---:|---|---:|---:|---:|---:|---:|---:|---:|
| Zimny (`seed=101`) | 73,03 | 5,83 / 10,72 / 36,60 / 17,51 / 2,07 | 1,66 | 14,48 | 15,40 | 17,61 | 45,22 | 143,8 | 10 463 |
| Ciepły 1 (`seed=202`) | 55,12 | 0,09 / 8,53 / 26,55 / 17,45 / 2,20 | 2,20 | 10,93 | 15,59 | 17,50 | 46,24 | 177,0 | 9 737 |
| Ciepły 2 (`seed=303`) | 54,60 | 0,08 / 8,42 / 26,25 / 17,50 / 2,03 | 2,22 | 10,83 | 15,47 | 17,48 | 46,24 | 179,2 | 9 728 |
| **Średnia ciepła** | **54,86** | **0,09 / 8,47 / 26,40 / 17,48 / 2,11** | **2,21** | **10,88** | **15,59** | **17,61** | **46,24** | **166,7** | **9 733** |

Wynik potwierdza rekomendację jakościową P5 z jeszcze lepszym czasem niż szacowano (**54,86 s** wobec szacowanych ~57 s i 59,7 s dla NVFP4 DiffVAE).

---

## 8. Monitorowanie zapisów na C: oraz wolne miejsce na dyskach (§0)

Wszystkie główne przebiegi P6 (probe FFmpeg/NVENC/libass, testy dokładności, eksporty ACE-Step + benchmark enkoderów, weryfikacja anulowania GPU P5 + DiffVAE, testy GUI offscreen) uruchomiono pod monitorem `scripts/monitor_c_writes.py` (**5 przebiegów**, 0 przepełnień bufora, podsumowanie: `reports/p6_evidence/monitor_c_summary.json`):

| Przebieg | Czas [s] | Zdarzenia C: | noise | suspect | unclassified | `write_guard.log` | Uwagi |
|---|---:|---:|---:|---:|---:|---:|---|
| `p6_ffmpeg_probe` (NVENC + libass PL) | 4,3 | 24 | 9 | **0** | 15 | **0** | wyłącznie IDE `.gemini\antigravity`; `fontconfig` zapisany na `J:\VClipMk\cache\fontconfig` |
| `p6_accuracy` (15/15 syntetyczne) | 12,9 | 118 | 97 | **0** | 21 | **0** | wyłącznie IDE + Tailscale |
| `p6_acestep_bench` (13 renderów FFmpeg) | 242,7 | 1116 | 1059 | **0** | 57 | **0** | wyłącznie IDE + Tailscale; **0 zapisów FFmpeg na C:** |
| `p6_p5_cancel_diffvae` (ComfyUI + NVML) | 229,5 | 1175 | 1012 | **0** | 163 | **0** | wyłącznie IDE, GoogleUpdater, Tailscale |
| `p6_gui_checks` (Qt + podgląd + eksport) | 28,0 | 266 | 217 | 8¹ | 41 | **0** | ¹ 8× `%LOCALAPPDATA%\NVIDIA` (DXCache sterownika Qt, znany z P3.0–P5) |

- **Strażnik zapisu Pythona (`logs/write_guard.log`): 0 naruszeń** w dniu realizacji P6.
- **Katalogi `fontconfig` na C: (`%LOCALAPPDATA%\fontconfig`, `%USERPROFILE%\.cache\fontconfig`):** nie istnieją — 100% cache czcionek FFmpeg/`libass` trafia do `J:\VClipMk\cache\fontconfig`.
- **0 plików projektowych VClipMk utworzonych na C:** — nie było żadnych plików VClipMk do przenoszenia ani usuwania z C:.

### Wolne miejsce na dyskach C: i J:

| Moment | C: wolne [B] | C: wolne [GiB] | J: wolne [B] | J: wolne [GiB] |
|---|---:|---:|---:|---:|
| Przed P6 (2026-12-07 14:01, `disk_before.json`) | 14 298 169 344 | 13,32 | 404 104 720 384 | 376,35 |
| Po P6 (2026-12-07 14:35, `disk_after.json`) | 14 275 182 592 | 13,29¹ | 403 859 345 408 | **376,12** |

¹ Spadek o 23 MB na C: pochodzi wyłącznie z tła systemu/IDE/GoogleUpdater (0 B zapisanych przez VClipMk/FFmpeg). Na **J:** przybyło ~245 MB danych (5 wyrenderowanych teledysków ACE-Step MP4/MKV, plansze przeglądu, raporty i dowody), pozostawiając **376,12 GiB** wolnego miejsca (>3,7× wymagana rezerwa 100 GiB).

---

## 9. Zmienione i nowe pliki

- **Nowy moduł silnika montażowego:** `src/editing/{__init__,timeline,validation,selector,planner,transitions,normalize,color,subtitles,audio,preview,renderer,store,auto}.py`
- **GUI:** `src/gui/editing_tab.py` (nowy), `src/gui/app.py` (zakładka „Montaż” + zamykanie), `src/gui/video_tab.py` (`select_clip` do bezpośredniego skoku z P6 do regeneracji klipu P5)
- **Skrypty testowe i benchmarkowe:** `scripts/test_p6_accuracy.py`, `scripts/run_p6_acestep_and_benchmark.py`, `scripts/run_editing_gui_checks.py`, `scripts/verify_p5_cancel_and_diffvae.py`
- **Konfiguracja i dokumentacja:** `src/__init__.py` (`0.6.0`), `README.md`, `.gitignore` (`*.mkv`, `reports/p6_evidence/private/`, `monitor/`), `reports/RAPORT_P6_AUTOMATIC_VIDEO_EDITING.md`, `reports/p6_evidence/*` (wyłącznie dane nieprywatne i CC BY)

---

## 10. Ograniczenia i niewykonane testy

- **Subiektywna ocena artystyczna i odsłuch przez człowieka** pełnych filmów ACE-Step (`STANDARD`, `DYNAMIC`, `CALM`): **NOT TESTED** — zweryfikowano instrumentalnie synchronizację A/V, wszystkie 24 ujęcia na planszach klatek oraz metryki cięć, natomiast finalną ocenę estetyczną i akceptację klipów wykonuje użytkownik.
- **Klip akceptacji w ACE-Step:** wszystkie 19 klipów projektu `acestep_postpunk_95eb493b_p4economy` ma obecnie `accepted=False` z etapu P5, dlatego teledyski wyeksportowano w jawnym trybie eksportu roboczego (`allow_draft=True`) po uprzednim potwierdzeniu, że eksport finalny jest blokowany.
- **Podgląd napisów w GUI:** zakładka „Montaż” wyświetla napisy zsynchronizowane z zegarem audio w pasku pod oknem wideo (`QVideoWidget` na Windows nie obsługuje bezpośrednio przezroczystego nakładania widgetów na natywną powierzchnię D3D bez niestandardowego `QGraphicsVideoItem`), natomiast finalny eksport wypala napisy z pełną typografią, obrysem i animacją `libass`.
- **Interaktywna obsługa GUI myszą na ekranie:** testy GUI uruchomiono w trybie offscreen z prawdziwymi fontami Windows, prawdziwym odtwarzaczem i prawdziwym eksportem NVENC; ręczne przeciąganie na monitorze fizycznym nie było testowane.
- **`libaom-av1` CPU fallback:** dostępność zweryfikowana (`detect_encoders() == True`), natomiast ze względu na bardzo długi czas kodowania programowego AV1 nie uruchamiano pełnego 84-sekundowego benchmarku `libaom-av1` (CPU fallback zmierzono dla `libx264` i `libx265`, a AV1 zmierzono sprzętowo przez `av1_nvenc`).
- **Etap P7** (skalowanie AI do 4K, interpolacja klatek, końcowa optymalizacja produkcyjna): zgodnie z poleceniem **nie rozpoczęto**.
