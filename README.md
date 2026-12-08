# VClipMk 1.0.0

Lokalna aplikacja desktopowa do analizy muzyki i produkcji teledysków. P1 (analiza muzyki): DSP (Librosa), Beat This!, SongFormer (WSL2), NVIDIA Music Flamingo 2601, weryfikacja rytmu, kandydaci cięć, Qwen3.5 9B. P2 (0.2.0): synchronizacja tekstu piosenki (Demucs, faster-whisper + WhisperX, stable-ts). P3 (0.3.0): AI Director — interpretacja utworu, koncepcje, Visual Bible, scenariusz, storyboard, lista ujęć, plan klipów i prompty. P4 (0.4.0): lokalne generowanie obrazów (ComfyUI) — referencje postaci, lokalizacji i rekwizytów oraz klatki kluczowe. P5 (0.5.0): lokalne generowanie wideo (ComfyUI: LTX-2.5 22B Distilled INT8/NVFP4, Wan 2.2 TI2V 5B FP16/FP8/FastWan, opcjonalny Wan 2.2 I2V A14B FP8/LightX2V), generacja proceduralna FFmpeg, kontrola jakości wideo i podgląd Storyboardu wideo. P6 (0.6.0): kompletny silnik automatycznego montażu teledysku (`src/editing/`) i zakładka GUI „Montaż” — wymierna oś czasu z oryginalnym audio jako zegarem nadrzędnym, montaż rytmiczny (5 trybów + suwak intensywności), inteligentny wybór fragmentów klipów (VideoQC + optical flow + rozróżnianie intencji scenariusza), przejścia bez skracania osi czasu, normalizacja i korekcja kolorów, napisy i `text_overlay` (polskie znaki UTF-8 / ASS), eksport MP4 (H.264/H.265/AV1 NVENC + CPU fallback) oraz MKV z kopią oryginalnego audio bez rekompresji. P7 (1.0.0): produkcja końcowa — skalowanie AI (NVIDIA RTX Video Super Resolution, Real-ESRGAN) do 1080p/1440p/4K, interpolacja klatek (RTX Video Frame Generation, RIFE, FILM) bez przechodzenia przez cięcia, pełna automatyzacja (tryby A/B/C), projekty i kolejka zadań, menedżer modeli, instalator i kontrola systemu. P7.1 (1.0.0): prosty interfejs z czterema etapami (Scenariusz → Storyboard → Ujęcia → Montaż), przełącznik trybu zaawansowanego i odzyskiwanie przerwanych zadań po awarii, zamknięciu lub uśpieniu komputera.

## Przechowywanie danych — tylko J:\VClipMk (P3.0)

Wszystkie dane VClipMk są wyłącznie w `J:\VClipMk\`: modele (`models\`), cache Hugging Face / Torch / CUDA / pip / NLTK / matplotlib (`cache\`), środowiska (`.venv310`, `environments\`), pliki tymczasowe (`temp\`), logi (`logs\`), raporty (`reports\`), zbiory testowe (`datasets\`) i wyniki (`projects\<nazwa>_<sha8>\`). Komponenty VClipMk nie zapisują na C:; jedyne wyjątki to mechanizmy systemu (tymczasowy `swap.vhdx` maszyny WSL2 w `%TEMP%`, Prefetch, cache shaderów sterownika) — opis w raporcie P3.0.

- `src/paths.py` ustawia zmienne zapisu (HF, Torch, Ollama, pip, Conda, TEMP/TMP/TMPDIR, XDG, CUDA, Triton, TorchInductor, pycache, matplotlib, numba, NLTK…) tylko dla procesów VClipMk i ich procesów potomnych, nigdy globalnie. Procesy WSL2 dostają odpowiedniki `/mnt/j/VClipMk/…`.
- Strażnik zapisu (Python audit hook) przerywa każdy zapis poza `J:\VClipMk` błędem `ProjectWriteViolation` i loguje go w `logs\write_guard.log`. `VClipMk.bat` i skrypty instalacyjne sprawdzają lokalizację, zanim cokolwiek uruchomią lub zainstalują. `pip` działa tylko w venv (`PIP_REQUIRE_VIRTUALENV=1`).
- Dedykowany serwer Ollama dostaje `OLLAMA_MODELS` i własny katalog domowy w `cache\ollama_home`, więc nie zapisuje w `%USERPROFILE%\.ollama`.
- Weryfikacja: `scripts\monitor_c_writes.py` rejestruje każdą zmianę na C: podczas uruchomienia polecenia i porównuje ją z oknem bazowym. Wynik: `reports/RAPORT_P3_0_DRIVE_C_CLEANUP.md`.
- Zasady dla agentów: `AGENTS.md`, `.github/copilot-instructions.md`.

## Instalacja w wybranym katalogu (P7)

Domyślna lokalizacja to `J:\VClipMk`, ale aplikację można zainstalować w dowolnym katalogu **poza dyskiem systemowym**:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install_vclipmk.ps1 -Target D:\VClipMk [-Source <folder lub URL git>] [-DryRun] [-SkipSetup]
```

Bez `-Target` instalator pokazuje okno wyboru folderu. Odmawia instalacji na dysku systemowym (C:), kopiuje tylko kod (bez modeli, cache, środowisk i projektów), zapisuje `config\install_root.txt` i uruchamia `setup.ps1`. `src/paths.py`, `scripts/project_env.ps1`, `VClipMk.bat` i skrypty WSL odczytują katalog główny z tego pliku, więc strażnik zapisu chroni nową lokalizację tak samo jak `J:\VClipMk`.

`VClipMk.bat` przed startem GUI uruchamia `python -m src.launcher_check` (GPU, sterownik ≥ 570, VRAM, RAM, wolne miejsce z rezerwą 100 GB, środowiska, nvidia-vfx, domyślne modele, licencje, FFmpeg, NVENC). Wynik: `logs\system_check.txt` / `.json`; błąd krytyczny przerywa uruchomienie z czytelnym komunikatem.

## Uruchomienie

1. Uruchom `setup.ps1` w PowerShell. Projekt tworzy `.venv310` w `J:\VClipMk` z istniejącego Python 3.10.11 (`C:\Python`, używany tylko do odczytu). Pip cache i pliki tymczasowe trafiają do `J:\VClipMk`. Wymaga FFmpeg w PATH.
2. Uruchom `VClipMk.bat`.

Wybierz plik MP3/WAV/FLAC/M4A/OGG, tryb analizy, kliknij Analizuj. Eksporty trafiają do folderu projektu `J:\VClipMk\projects\<nazwa>_<sha8>\` (`analysis.json`, `analysis.md`, `benchmark.json`, `beats.csv`, `sections.csv`, `cut_candidates.csv`).

Synchronizacja tekstu (zakładka „Tekst piosenki”) wymaga osobnego środowiska: `powershell -ExecutionPolicy Bypass -File scripts\setup_lyrics_env.ps1` (tworzy `environments\lyrics`: torch 2.8 cu128, WhisperX 3.8.6, faster-whisper 1.2.1, stable-ts 2.19.1, Demucs 4.1; środowisko P1 `.venv310` pozostaje bez zmian). Modele pobierają się przy pierwszym użyciu do `cache\` i `models\whisper` projektu.

SongFormer wymaga WSL2 z Ubuntu. Jednorazowo uruchom w PowerShell: `wsl -d Ubuntu -- bash /mnt/j/VClipMk/scripts/setup_songformer_wsl.sh`. Pobranie wag nastąpi przy pierwszej inferencji.

### Qwen3.5 9B (Ollama)

VClipMk uruchamia **własny** serwer `ollama serve` na porcie `11435` (zmienna `VCLIPMK_OLLAMA_PORT`) z `OLLAMA_MODELS=J:\VClipMk\models\ollama`, więc globalna instalacja Ollama i jej modele nie są zmieniane. Ścieżkę do `ollama.exe` można wskazać zmienną `VCLIPMK_OLLAMA`. Model `qwen3.5:9b-q4_K_M` pobiera się w zakładce Modele. Serwer jest zatrzymywany po zakończeniu analizy, co zwalnia VRAM.

## Tryby i opcje

- Szybka: Beat This! i Librosa.
- Pełna: wszystkie silniki, szczegółowa analiza segmentów i Qwen; sekwencyjnie na GPU.
- Własna: wybór silników, przełączniki „Szczegółowa analiza segmentów” i „Qwen3.5 (PL + wizualne)”.
- Precyzja Music Flamingo: NF4 (domyślnie), INT8, BF16, CPU.
- Odsłuch: Oryginalna muzyka, Muzyka + beaty, Muzyka + początki taktów, Muzyka + silne akcenty, Sam metronom. Kliknięcia są wmiksowane w zsynchronizowaną ścieżkę PCM (nie przez timery GUI).
- Przełącznik PL/EN dla opisów; GUI nie pokazuje surowego JSON.

## Tekst piosenki (P2)

- Import: wklejenie ze schowka, pliki TXT/LRC/SRT, edycja ręczna. Polskie znaki, interpunkcja i podziały linii są zachowane. Znaczniki sekcji (`[Zwrotka]`, `[Refren]`, `Ref.:`, `[Solo]`, `x2`) tworzą zwrotki; pusty znacznik refrenu powtarza refren, a każde wystąpienie linii ma własne ID. Język wykrywany automatycznie z możliwością ręcznej zmiany.
- Tekst oryginalny jest źródłem nadrzędnym — transkrypcja Whisper służy tylko do umiejscowienia go w czasie i nigdy go nie zastępuje.
- Modele: **Automatyczny** (metoda A + weryfikacja metodą B w oknach A), **Faster Whisper + WhisperX** (A: transkrypcja Whisper Large V3 → wyrównanie wav2vec2 → dopasowanie DP do tekstu → ponowne wyrównanie znanego tekstu w oknach), **Stable-ts** (B: wymuszone wyrównanie całego tekstu), **Porównanie obu**. Źródło: miks / wyizolowany wokal (Demucs htdemucs) / automatyczne (wyższy odsetek dopasowanych słów).
- Statusy linii: zsynchronizowana / niepewna / niedopasowana / ręczna. Słowa bez wiarygodnego dopasowania nie dostają czasu; brakujące zwrotki nie są interpolowane. `heuristic_confidence` jest heurystyką, nie prawdopodobieństwem.
- Wykrywane: brakujące i dodatkowe słowa, niezapisane powtórzenia refrenu, partie instrumentalne (energia wokalu po separacji), halucynacje w ciszy, krzyk/mowa (heurystyki), przeciągnięte sylaby, rozbieżność metod, fragmenty z niepewną detekcją rytmu (P1).
- Powiązania z P1 (`analysis.json`): segmenty, najbliższy beat/downbeat (bez przyciągania czasów do beatów), ostrzeżenia rytmu.
- GUI: fala oryginału i wokalu, beaty, segmenty SongFormer, linie na osi czasu (przeciąganie początku/końca), tabela, odtwarzanie i zapętlanie linii, start/koniec z pozycji odtwarzacza, przesunięcie globalne, historia poprawek z cofaniem, „Ponów zaznaczony fragment” (tylko okno jednej linii). Odsłuch: oryginał, sam wokal, same instrumenty, muzyka z metronomem — przełączanie zachowuje pozycję; tryb karaoke z podświetleniem linii i słowa.
- Wyniki: `projects/<nazwa>_<sha8>/lyrics/lyrics_alignment.{json,lrc,srt,csv}`; czasy w sekundach od początku oryginalnego audio. Oryginalny plik audio nie jest modyfikowany.
- Cache `cache/lyrics/<sha>/`: separacja (model), transkrypcja (źródło, precyzja, język), wyrównanie (hash tekstu). Zmiana tekstu nie powtarza separacji ani transkrypcji; korekta linii nie przelicza utworu.

## Reżyser (P3)

Zakładka „Reżyser” zamienia analizę muzyki (P1, `analysis.json`), synchronizację tekstu (P2, `lyrics_alignment.json`), tekst i wskazówki użytkownika w plan teledysku. Obrazy i wideo nie są generowane — powstaje tylko plan i prompty.

- Model: Qwen3.5 9B (`qwen3.5:9b-q4_K_M`) na dedykowanym serwerze Ollama projektu (port 11435); model nie jest pobierany automatycznie. Backend LLM jest wymienny (`src/director/llm.py`).
- Etapy (każdy z odpowiedzią w JSON Schema i walidacją): 1. Interpretacja treści, 2. Trzy koncepcje, 3. Visual Bible (postacie, lokacje, rekwizyty, styl), 4. Scenariusz scen, *Montaż* (deterministyczny), 5. Plan ujęć, 6. Prompty klipów, 7. Kontrola spójności. Poprawki dotyczą tylko błędnych fragmentów (jednej koncepcji, jednej sceny, jednego klipu).
- Czasy pochodzą wyłącznie z P1/P2: linie zsynchronizowane i ręczne są kotwicami, niepewne — przybliżeniem, niedopasowane — tylko znaczeniem (bez wymyślonych czasów). LLM nie podaje czasów. Przesunięcie globalne z P2 jest stosowane raz, a SHA audio jest sprawdzane.
- Montaż: programowanie dynamiczne na kandydatach cięć (beaty, początki taktów, akcenty, granice segmentów, linie tekstu) z profilem tempa sceny (spokojny 3–8 s, standardowy 2–5 s, dynamiczny 1–3 s); cięcia wyrównane do klatek, bez luk i nakładek. Budżety: test (10 klipów, fragment 30 s), ekonomiczny (30), standardowy (50), wysoki (80), własny. Ponowne użycie klipów (np. refreny) w limicie profilu; konflikty budżetu są raportowane z sugestiami.
- Prompty: osobny prompt obrazu (kadr statyczny) i wideo (ruch), negatywny, kamera, światło, stan akcji na początku i końcu, odwołania do Visual Bible. Format neutralny oraz adaptery Wan 2.2 TI2V / I2V i LTX-Video (oznaczone jako niezweryfikowane).
- GUI: 7 podzakładek (Interpretacja, Koncepcja, Postacie i świat, Scenariusz, Storyboard, Prompty, Produkcja), oś czasu z falą, beatami, segmentami, liniami, scenami i ujęciami (klik = odtwarzanie, przeciąganie cięcia), blokady i zatwierdzenia, edycja i ponowne wygenerowanie pojedynczej sceny, postaci lub klipu, oznaczanie elementów wymagających aktualizacji. Postęp etapu, tokeny, tok/s, czas, VRAM; anulowanie i wznowienie (cache wywołań LLM).
- Wyniki: `projects/<nazwa>_<sha8>/director/versions/v###/` — `interpretation.json`, `concepts.json`, `visual_bible.json`, `screenplay.json`, `screenplay.md`, `storyboard.json`, `generation_queue.json`, `editing_plan.json`, `prompts.csv`; każdy plik ma nagłówek (projekt, wersja, wejścia z SHA, model, ustawienia, status). Stare wersje nie są usuwane. Stan roboczy: `director/work/`.
- Podczas pracy Reżysera system nie usypia się; serwer Ollama jest zatrzymywany po zakończeniu, co zwalnia VRAM.
- Poprawki 0.4.0: `camera_movement` musi zgadzać się z ruchem kamery z promptu wideo; obecność postaci rozróżnia osobę w kadrze, cień, odbicie, zdjęcie, rysunek i sylwetkę (cechy wyglądu i referencja twarzy tylko dla osoby w kadrze); czarny ekran, jednolity kolor i plansza tytułowa są materiałem proceduralnym. „Maks. liczba klipów” jest limitem, nie celem (opcja „Wykorzystaj cały limit klipów”). Produkcja → „Intensywność montażu” (bardzo spokojna … bardzo dynamiczna, niezależna od muzyki); tempo sceny wynika z intencji LLM, energii, akcentów i gęstości tekstu, a nie tylko z BPM; spokojny utwór dostaje spokojny montaż. „Akceptuj scenariusz” blokuje nadpisanie zaakceptowanej wersji. Montaże 0.3.0 pozostają aktualne (nowe ustawienia liczą się tylko po zmianie), więc poprawki nie wymagają ponownej pełnej analizy.

## Obrazy (P4)

Zakładka „Obrazy” zamienia wyeksportowany scenariusz P3 (`director/versions/v###`) w obrazy: referencje postaci, lokalizacji i rekwizytów oraz klatki kluczowe każdego unikalnego klipu (CLIP_ID). Wideo nie jest generowane.

- Silnik: ComfyUI v0.47.3 jako lokalny backend API (`127.0.0.1:8189`, tylko na czas generowania) w osobnym środowisku `environments\comfyui` (Python 3.13 z uv, torch cu130 dla RTX 50 / SM 120). Instalacja: `powershell -ExecutionPolicy Bypass -File scripts\setup_comfyui.ps1` — repozytorium w `engines\ComfyUI`, modele w `models\comfyui`, wejście/wyjście/temp/user i katalog domowy w `cache\comfyui`, strażnik zapisu wstrzyknięty do procesu ComfyUI. Środowiska P1–P3 nie są zmieniane. Bez węzłów niestandardowych i usług chmurowych.
- Modele (zakładka Obrazy → Modele: instalacja, test, benchmark, usuwanie): Z-Image Turbo (BF16, INT8, NVFP4; tekst→obraz), FLUX.2 Klein 4B (BF16 distilled, FP8; tekst→obraz i edycja z wieloma referencjami), opcjonalnie Qwen-Image-Edit-2511 (FP8 mixed z odciążaniem VRAM + LoRA Lightning 4 kroki). Pliki z Hugging Face, weryfikacja SHA-256, wspólny koder tekstu Qwen3-4B przechowywany raz. Grafy według oficjalnych szablonów ComfyUI (`src/imagegen/workflows.py`).
- Referencje: najpierw portret nadrzędny (tekst→obraz), potem widoki pochodne z modelu z referencjami (3/4, pełna sylwetka; w wyższych profilach profil, ubiór, drugi kąt lokalizacji). Elementy nieużyte w żadnym klipie i postacie widoczne wyłącznie jako cień nie dostają referencji. Użytkownik wybiera wariant, edytuje prompt, generuje ponownie, wczytuje własny obraz, akceptuje i blokuje.
- Klatki kluczowe: jedna (opcjonalnie start + koniec) na unikalny CLIP_ID, rozdzielczość robocza ≈1 MP w proporcjach projektu (wielokrotność 16), osobna kopia dla przyszłego generatora wideo (skalowanie + kadrowanie centralne, bez rozciągania). Czarny ekran, jednolity kolor i plansza tytułowa — proceduralnie, bez modelu AI. Napis w cudzysłowie żądany w prompcie klatki nie jest rysowany przez model (generatory zniekształcają tekst): plan usuwa go z promptu, a treść zapisuje jako `text_overlay` do proceduralnego nałożenia w montażu. Gdy Visual Bible ma jedną postać, a prompt opisuje osobę bez `character_ids`, klatka dostaje referencję tej postaci (przy kilku postaciach — ostrzeżenie). Klip z postacią → Klein z referencjami (portret przy zbliżeniu, sylwetka przy planie szerokim lub widoku z tyłu); bez postaci → tekst→obraz.
- Domyślne (benchmark P4, RTX 5070 Ti 16 GB): tekst→obraz **Z-Image Turbo INT8** (≈2,8 s/obraz 1280×720; BF16 z koderem tekstu nie mieści się w 16 GB i jest 2,5× wolniejszy), edycja z referencjami **FLUX.2 Klein 4B FP8** (≈2,7 s z 1 referencją; obraz praktycznie identyczny z BF16). Qwen-Image-Edit-2511 — opcjonalnie dla najwyższej zgodności postaci (≈9,5 s z 1 referencją, ≈55–59 GB RAM systemowej podczas pracy).
- Kontrola (CPU, `src/imagegen/qc.py`): DINOv2-small, SigLIP base, YuNet + SFace (Apache-2.0/MIT); twarz porównywana tylko, gdy powinna być widoczna (tył, cień, sylwetka — nie), zmiana kąta kamery nie jest błędem. Wynik służy do rankingu wariantów i ostrzeżeń, nie jest dowodem tożsamości.
- Tryby: Ręczny (klatki czekają na akceptację referencji) i Automatyczny. Zablokowane obrazy nigdy nie są nadpisywane automatycznie; zaakceptowane — tylko na wyraźne żądanie.
- Kolejka: wszystkie brakujące, zaznaczone, ponów nieudane, pauza, anulowanie, wznowienie (kolejka trwała w `assets/image_queue.json`), priorytet, podgląd na żywo, czas, średnia, ETA, VRAM, RAM, moc GPU. Generator obrazów i Qwen (P3) nie są jednocześnie w VRAM; serwer ComfyUI jest zatrzymywany po zakończeniu kolejki.
- Storyboard graficzny: miniatura, SHOT_ID, CLIP_ID, czasy, status, opis, postacie i lokalizacja; klik w miniaturę — pełny podgląd, klik w ujęcie — pozycja odtwarzacza; pokaz storyboardu zsynchronizowany z muzyką (czasy ujęć z P3).
- Wyniki: `projects/<nazwa>_<sha8>/assets/{characters,locations,props,keyframes,alternatives,thumbnails}` i `assets/image_assets.json` (model, wersje plików, workflow i jego hash, prompt, seed, rozdzielczość, referencje z SHA, czasy, energia, QC, status, akceptacja, blokada, powiązania z klipami i ujęciami). Zmiana referencji oznacza jako nieaktualne tylko zależne obrazy; zaakceptowane wyniki i wcześniejsze wersje nie są usuwane.

## Wideo (P5)

Zakładka „Wideo” generuje dokładnie jeden klip wideo na unikalny `CLIP_ID` na podstawie Visual Bible, `generation_queue.json`, `storyboard.json`, `editing_plan.json` i zaakceptowanych klatek początkowych P4 (`image_assets.json`). Wykorzystuje współdzielony serwer ComfyUI v0.47.3 (`environments\comfyui`) bez custom nodes.

- Modele (`src/videogen/models.py`, 100% na `J:\VClipMk\models\comfyui`, z rezerwą 100 GB wolnego miejsca):
  - **LTX-2.5 22B Distilled** (`ltx25_int8` INT8 ConvRot + ConvVAE/DiffVAE oraz `ltx25_nvfp4` NVFP4 Blackwell): I2V, T2V, single-stage i two-stage z upscalerem x2, FLF2V (klatka początkowa + końcowa) oraz eksperymentalne Audio-to-Video.
  - **Wan 2.2 TI2V 5B** (`wan22_ti2v_5b_fp16`, `wan22_ti2v_5b_fp8`, `wan22_ti2v_5b_fast` z LoRA FastWan): I2V i T2V.
  - **Wan 2.2 I2V A14B** (opcjonalny: `wan22_i2v_14b_fp8`, `wan22_i2v_14b_lightx2v` high+low noise): I2V i FLF2V.
- Rekomendowane domyślne (RTX 5070 Ti 16 GB, szczegóły w `reports/RAPORT_P5_VIDEO_GENERATION.md`):
  - **Domyślny (Standard / Podgląd):** **`ltx25_int8`** (two-stage x2, `--reserve-vram 3.0`, 720p 5 s @ 24 FPS w ≈46 s, 7,3 kJ; 480p 2 s w 25 s; najlepsza spójność twarzy i kamery w teście 10 scen).
  - **Jakościowy:** **`ltx25_int8_diffvae`** (two-stage x2 + DiffVAE BF16, ≈57 s / 720p 5 s).
- Optymalizacja proceduralna (`src/videogen/procedural.py`): czarne ekrany, plansze i statyczne/proste najazdy 2D bez ruchu postaci są renderowane przez FFmpeg bez GPU (z możliwością ręcznego wymuszenia AI `force_ai`).
- Kontrola jakości (`src/videogen/qc.py`, CPU): DINOv2-small, SigLIP base, YuNet + SFace oraz OpenCV Farneback optical flow (wykrywanie zamrożenia, duplikatów, migotania, dryfu twarzy i koloru, plansze 0/25/50/75/100%). Statusy: `pending`, `generating`, `generated`, `qc_warning`, `rejected`, `approved`, `locked`, `failed`, `needs_update`. Ręczna akceptacja jest oddzielona od QC, a klip bez zaakceptowanej klatki P4 nie jest oznaczany jako gotowy do produkcji.
- Kolejka i odporność (`src/videogen/runner.py`): zapis atomowy `assets/video_queue.json`, wznowienie po awarii/restarcie, blokada uśpienia Windows, 5-stopniowe odzyskiwanie po OOM (`reserve_3gb` → `lowvram` + Tiled VAE bez cichego obniżania jakości), ścisła wyłączność VRAM między Qwen, obrazami i wideo.
- Wyniki: `projects/<nazwa>_<sha8>/assets/videos/{,alternatives,thumbnails,preview,procedural}/` oraz `assets/video_assets.json` (SHA-256, metadane `ffprobe`, wymierny FPS, timebase, kontrola pokrycia długości z `editing_plan.json`).
- GUI: 4 podzakładki — **Modele**, **Klipy** (odtwarzanie z pętlą, krok klatka po klatce, porównanie z referencją i wersjami, edycja promptu/seeda/generatora, akceptacja i blokada), **Kolejka** (profile, telemetria GPU/VRAM/RAM/temp/W/Wh, podgląd live, ETA) i **Storyboard wideo** (podgląd zsynchronizowany z oryginalną muzyką przed P6).

## Montaż (P6)

Zakładka „Montaż” (`src/gui/editing_tab.py`) oraz silnik montażowy (`src/editing/`) składają kompletny teledysk MP4/MKV z istniejących wyników P1–P5 bez ponownego generowania obrazów ani klipów wideo i bez instalowania nowych modeli AI.

- **Oś czasu i dokładność (`src/editing/timeline.py`):** oryginalny plik muzyczny jest zegarem nadrzędnym; wszystkie granice ujęć, konwersje FPS (np. Wan A14B 16 FPS → 24 FPS bez zmiany prędkości akcji, LTX 24 FPS, klipy proceduralne) i długości liczone są na całkowitych numerach klatek i wymiernych `Fraction` timebase. Zgodność długości obrazu i audio z tolerancją ≤ 1 klatki bez obcinania końcówki utworu.
- **Montaż rytmiczny (`src/editing/planner.py`):** oparty na deterministycznym planie P3 (nigdy nie zastępuje scenariusza LLM). Pięć trybów (**Zgodnie ze scenariuszem**, **Spokojny**, **Standardowy**, **Dynamiczny**, **Własny**) + suwak intensywności. Zachowuje zablokowane ujęcia, nie tnie na każde uderzenie i nie przyspiesza spokojnej narracji z powodu BPM. Gdy istniejące klipy są za krótkie lub zbyt nieliczne, zgłasza konflikt z propozycjami rozwiązania zamiast wymuszać regenerację.
- **Inteligentny wybór fragmentów (`src/editing/selector.py`):** łączy wyniki VideoQC, optical flow oraz analizę klatka po klatce (luminancja, chromatyczność CIE Lab ΔC, zamrożone klatki, nagłe cięcia) z intencją scenariusza i promptu (rozróżnia zamierzone wygaszenie do czerni od awaryjnego blackoutu). Gdy wada leży poza używanym zakresem, nie wymaga regeneracji klipu.
- **Przejścia (`src/editing/transitions.py`):** domyślnie bezpośrednie cięcia; dodatkowo `crossfade`, `fade_in`, `fade_out`, `dip_to_black`, `dip_to_white` oraz proste przejścia kierunkowe. Walidacja klatek zapasu gwarantuje, że przejścia **nie skracają osi czasu ani nie przesuwają synchronizacji z muzyką** (0 klatek skrócenia). Brak losowych przejść i stroboskopu.
- **Normalizacja i korekcja (`src/editing/normalize.py`, `color.py`):** domyślny eksport 1280×720, 24 FPS, SDR (BT.709, `tv`, `yuv420p`), bez rozciągania obrazu (tryby: `crop`, `letterbox`, `match_frame`). Opcjonalna, nieniszcząca korekcja kolorów i subtelna harmonizacja wewnątrz sceny z zachowaniem palety Visual Bible.
- **Napisy i `text_overlay` (`src/editing/subtitles.py`):** pełna obsługa polskich znaków UTF-8 (ASS / `libass` z cache fontconfig przekierowanym wyłącznie na `J:\VClipMk\cache\fontconfig`), obsługa `text_overlay` z P3/P4/P5, opcjonalny tekst piosenki z P2, tytuł, napisy początkowe i końcowe, wybór fontu/pozycji/rozmiaru/koloru/przezroczystości/obrysu/animacji oraz główny wyłącznik wszystkich napisów.
- **Audio (`src/editing/audio.py`):** wyłącznie oryginalny utwór (dźwięk z modeli wideo jest usuwany), bez normalizacji i zmian dynamiki bez zgody użytkownika. MKV: kopia strumienia audio bez rekompresji (`-c:a copy`). MP4: kopia strumienia dla kodeków zgodnych albo AAC 320 kbps z jawną informacją o rekompresji.
- **Eksport i tryb automatyczny (`src/editing/renderer.py`, `auto.py`):** pojedynczy przebieg FFmpeg (`-filter_complex_script` w `temp/`, strumieniowo bez ładowania wszystkich klipów do RAM), NVENC RTX 5070 Ti (`h264_nvenc`, `hevc_nvenc`, `av1_nvenc` — ≈470–530 FPS w 720p) + CPU fallback (`libx264`, `libx265`, `libaom-av1`), blokada uśpienia systemu, bezpieczne anulowanie (usuwa niepełny plik tymczasowy), 9-etapowy tryb „Utwórz teledysk automatycznie” z blokadą finalnego eksportu dla brakujących/niezaakceptowanych klipów i jawną opcją eksportu roboczego.
- **GUI i podgląd (`src/gui/editing_tab.py`, `src/editing/preview.py`):** 7-ścieżkowa oś czasu (Sceny, Klipy wideo, Przejścia, Napisy, Waveform audio, Beaty/Downbeaty, Wersy piosenki), odtwarzanie z oryginalnym audio jako zegarem, krok klatka po klatce, przeciąganie cięć z przyciąganiem do beatów, selektywny cache proxy na J: tylko dla zmienionych ujęć z efektami, cofanie/ponawianie oraz przycisk bezpośredniego przejścia do regeneracji klipu w zakładce „Wideo” (P5).

## Produkcja końcowa, skalowanie AI i interfejs prosty (P7, P7.1)

**Interfejs prosty (domyślny).** Po uruchomieniu widać jeden ekran „Utwórz teledysk” z paskiem czterech etapów: **Scenariusz → Storyboard → Ujęcia → Montaż**. Każdy etap ma status (nie rozpoczęto, generowanie, do akceptacji, zaakceptowano, wymaga aktualizacji, błąd), a przyciski akceptacji uruchamiają kolejny etap („Akceptuj i generuj storyboard”, „Akceptuj i generuj ujęcia”, „Akceptuj i przejdź do montażu”, „Eksportuj teledysk”). Wideo nie powstaje przed akceptacją storyboardu. Powrót do wcześniejszego etapu przelicza tylko zależne materiały, które się zmieniły; zablokowane i zaakceptowane obrazy/klipy pozostają. Przełącznik **Tryb prosty / zaawansowany** (prawy górny róg) pokazuje wszystkie zakładki P1–P7 na tych samych danych projektu. Pauza, anulowanie i „Dokończ” po przerwaniu nigdy nie powtarzają ukończonych generacji. Budżet „Testowy” pozwala wskazać fragment utworu (od–do) i maksymalną liczbę unikalnych klipów — tani test całego procesu przed pełną produkcją.

**Storyboard w dwóch krokach.** Najpierw powstają warianty referencji (postacie, miejsca, rekwizyty). Wybierz wersje i kliknij „Akceptuj wszystkie poprawne”, potem „Generuj brakujące” — dopiero wtedy powstają klatki kluczowe (przy pozach postaci krok może się powtórzyć). Pasek stanu mówi, ile referencji czeka.

**Przerwane zadania.** Przy każdym starcie aplikacja sprawdza wszystkie projekty: zadanie zapisane jako trwające, którego proces już nie działa (awaria, zamknięcie, restart, uśpienie; weryfikacja PID **i** czasu utworzenia procesu, więc ponownie użyty PID nie zmyli kontroli), staje się „przerwane” z podanym powodem i przyciskiem „Dokończ”. Osierocony proces roboczy jest zatrzymywany. Dziennik: `logs\task_recovery.log`. Aplikacja blokuje uśpienie bezczynne w trakcie zadań; jawne „Uśpij” z menu Start nadal usypia komputer — po wybudzeniu użyj „Dokończ”.

**Tryby produkcji:** A — w pełni automatyczny („⚡ Wszystko automatycznie”, akceptacje zapisane jako automatyczne), B — półautomatyczny (zatrzymuje się na każdej bramce), C — ręczny. Projekty: nowy, otwórz, ostatnie, duplikuj (bez kopiowania materiałów), autozapis, wznowienie, zajętość dysku, eksport projektu; trwała kolejka zadań z ETA (`projects/<p>/production/production.json`). Import JSON z ACE-Step: tekst, sekcje i wskazówki stylu trafiają do Reżysera; długość zmierzona z pliku audio ma pierwszeństwo, `audio_codes` są ignorowane, a plik audio wybiera użytkownik.

**Postprodukcja (`src/postprocess/`).** Kolejność: wybór fragmentów → interpolacja → skalowanie → przejścia → kolor → napisy → NVENC → mux → weryfikacja (opcjonalnie skalowanie przed interpolacją). Proces roboczy działa w `environments\comfyui` (`nvidia-vfx`, spandrel), segment po segmencie, z bezstratnym cache pośrednim HEVC 4:4:4 — zmiana napisów, kolorów lub kodeka nie przelicza skalowania ani interpolacji. Interpolacja nigdy nie przechodzi przez cięcia; obsługuje ułamkowe kroki czasowe (16→24, 24→30/48/60), a klipy proceduralne są renderowane natywnie w docelowym FPS. Anulowanie, wznowienie i zwolnienie VRAM po każdym etapie.

- **Skalowanie:** NVIDIA RTX Video Super Resolution (tryby LOW…ULTRA, HIGHBITRATE_*), Real-ESRGAN x4plus / x2plus / animevideov3 (kafelkowo) oraz FFmpeg Lanczos. Bez rozciągania obrazu (LTX 1280×704 → przycięcie do 16:9). Na RTX 5070 Ti VSR HIGH osiąga ≈19 kl./s w 1080p i ≈14 kl./s w 2160p przy ≈4–5,5 GB VRAM i ≈50 W; Real-ESRGAN x4plus ≈0,7 kl./s przy ≈10,5 GB i ≈235 W.
- **Interpolacja:** NVIDIA RTX Video Frame Generation, RIFE 4.26, FILM i bazowa konwersja FFmpeg.
- **Profile (§13):** Szybki (wideo generowane w ~480p, eksport 720p, Lanczos, H.264), Standard (1080p24, VSR HIGH, H.265), Wysoka jakość (1080p24, VSR HIGH, opcjonalnie VFG), Maksymalny (2160p24, VSR HIGH) i Własny; domyślnie 24 kl./s. Zmiany zapisuje `config\production_profiles.json`.
- **Podgląd (§12):** napisy rysowane na obrazie w zakładce „Montaż”, porównania „przed / po skalowaniu” i „24 vs 60 kl./s” z synchronicznym odtwarzaniem i zoomem 100%, eksport P7 bez ponownego uruchamiania P1–P5 (zakładka „Produkcja P7”).

**Menedżer modeli (§11).** Zakładka „Menedżer modeli” pokazuje każdy model (rozmiar, licencja, funkcje, wyniki benchmarku). Usuwanie pokazuje odzyskane miejsce i tracone funkcje, nigdy nie usuwa automatycznie współdzielonych enkoderów/VAE ani modeli domyślnych i wymaga potwierdzenia.

Szczegóły i wyniki: `reports/RAPORT_P7_FINAL_PRODUCTION.md`, `reports/RAPORT_P7_1_SIMPLE_INTERFACE.md`.

## Architektura

- Modele GPU (Beat This!, Music Flamingo) działają w osobnych procesach (`src/workers/model_jobs.py`); po zakończeniu NVML sprawdza, czy proces zwolnił VRAM. Anulowanie przerywa trwającą inferencję (plik anulowania, potem zabicie drzewa procesów).
- SongFormer działa w WSL2; anulowanie zabija proces Linux po PID i weryfikuje jego zakończenie.
- Music Flamingo ładowany jest raz na przebieg; segmenty krótsze niż 10 s dostają kontekst czasowy, a użyty zakres audio jest zapisywany. Do modelu nie trafia artysta ani tytuł.
- Qwen działa dopiero po zakończeniu Music Flamingo i zwolnieniu GPU. Nie zmienia BPM, beatów ani granic; sugestie twórcze są zapisywane osobno (`creative_suggestions`) od wyników analizy.
- Podczas analizy system nie przechodzi w uśpienie z bezczynności (`SetThreadExecutionState`; ustawienia systemu bez zmian).
- Cache: `cache/analysis/<sha>/`, osobno dla każdego silnika i każdego segmentu, więc ponowna analiza jednego segmentu nie powtarza całego utworu.
- Modele P2 (Demucs, faster-whisper, WhisperX, stable-ts) działają sekwencyjnie w procesach roboczych środowiska `environments/lyrics` (`src/workers/lyrics_jobs.py`) z tym samym protokołem, anulowaniem i kontrolą zwolnienia VRAM co P1; podczas synchronizacji system nie usypia się.
- `analysis.json` (schemat 1.2.0) zawiera `production_constraints`: długość klipu generowanego 4–6 s oddzielnie od długości ujęć w montażu (spokojny 3–8 s, standardowy 2–5 s, dynamiczny 1–3 s), cięcia < 1 s tylko jako akcenty, beaty jako kandydaci (nie wymagania), brak automatycznej rekomendacji stroboskopu; oryginalne sugestie Qwen pozostają bez zmian, a konflikty są oznaczane.

Cache, modele, środowiska i pliki tymczasowe są wyłącznie w katalogu projektu na J: (patrz „Przechowywanie danych”). NVIDIA Music Flamingo jest licencjonowany wyłącznie do użytku niekomercyjnego. Przed zastosowaniem komercyjnym sprawdź licencje każdego modelu i danych.

## Skrypty

- `scripts/run_pipeline.py <audio> --out <folder> [--detailed] [--qwen] [--cold] [--segments S03 S05]` – analiza bez GUI.
- `scripts/run_p1_2_validation.py <audio> --out <folder>` – anulowanie w trakcie inferencji (Music Flamingo, SongFormer/WSL2, Qwen) i precyzje NF4/INT8/BF16.
- `scripts/run_gui_checks.py <audio> --out <folder>` – test GUI offscreen ze zrzutami ekranu.
- `scripts/test_metronome_sync.py <audio> <analysis.json> --out <folder> [--no-playback]` – dokładność położenia kliknięć w PCM i pomiar odtwarzania przez WASAPI loopback.
- `scripts/run_lyrics.py <audio> <tekst.txt> --mode auto|A|B|compare --source auto|mix|vocals [--analysis analysis.json]` – synchronizacja tekstu bez GUI.
- `scripts/benchmark_lyrics_jamendo.py` – benchmark P2 na JamendoLyrics (adnotacje MIT, utwory CC; pobierz do `datasets/jamendolyrics`).
- `scripts/test_lyrics_units.py` – testy jednostkowe P2 (bez GPU); `scripts/run_lyrics_gui_checks.py` – test zakładki „Tekst piosenki” offscreen.
- `scripts/run_director.py <audio> --analysis analysis.json [--alignment lyrics_alignment.json | --no-lyrics] --profile test|economy|standard|high [--export]` – Reżyser bez GUI; `scripts/test_director_units.py` – testy jednostkowe P3 (atrapa LLM, bez GPU); `scripts/run_director_gui_checks.py <audio> --out <folder> [--screenshots]` – test zakładki „Reżyser” offscreen.
- `scripts/setup_comfyui.ps1` – instalacja ComfyUI (P4); `python -m src.imagegen.models <plik…>` – pobranie modeli; `environments\comfyui\Scripts\python.exe -m src.imagegen.runner --project <folder projektu> [--mode auto|manual] [--slots …] [--retry-failed]` – generowanie bez GUI.
- `scripts/benchmark_images.py --out <folder>` – benchmark generatorów (zimny start, ≥5 obrazów na rozdzielczość, VRAM/RAM/moc/energia, zwalnianie VRAM); `scripts/precision_compare.py` – porównanie precyzji; `scripts/consistency_test.py` – test spójności dwóch fikcyjnych postaci; `scripts/test_p4_units.py` – testy jednostkowe P4; `scripts/run_images_gui_checks.py` – test zakładki „Obrazy” offscreen.
- `environments\comfyui\Scripts\python.exe -m src.videogen.models [id…]` – pobieranie modeli wideo (P5) z kontrolą rezerwy 100 GB na J:; `environments\comfyui\Scripts\python.exe -m src.videogen.runner --project <folder projektu> [--profile preview|standard|quality|custom] [--clips …] [--only-accepted-frames]` – generowanie wideo bez GUI.
- `scripts/benchmark_videos.py --suite kernels|ab|modes|attention|offload|c --out <folder>` – benchmark wideo RTX 5070 Ti i weryfikacja natywnych kerneli Blackwell; `scripts/motion_quality_test.py` – 10-scenowy test jakości ruchu i plansze 0–100%; `scripts/run_acestep_video_test.py` – test teledysku ACE-Step i eksperyment A2V; `scripts/test_p5_units.py`, `scripts/test_p5_regressions.py`, `scripts/run_video_gui_checks.py` – testy jednostkowe, wyłączność VRAM, anulowanie/wznowienie i GUI „Wideo”.
- `scripts/test_p6_accuracy.py` – syntetyczne testy dokładności montażu P6 (klatki, cięcia, sync audio start/środek/koniec, 16→24 FPS, przejścia bez skracania osi, napisy PL UTF-8, anulowanie, blokady, brakujące/uszkodzone klipy); `scripts/run_p6_acestep_and_benchmark.py` – eksporty ACE-Step (30 s + STANDARD/DYNAMIC/CALM + MKV) i benchmark enkoderów NVENC/CPU; `scripts/run_editing_gui_checks.py` – test zakładki „Montaż” offscreen ze zrzutami CC BY; `scripts/verify_p5_cancel_and_diffvae.py` – weryfikacja rzeczywistego zatrzymania GPU przy anulowaniu P5 oraz benchmark `ltx25_int8_diffvae`.
- `scripts/benchmark_postprocess.py upscale|interp|order|codec|pipeline` – benchmark P7 (VSR / Real-ESRGAN / Lanczos, VFG / RIFE / FILM / FFmpeg, kolejność operacji, H.264/H.265/AV1, pełny potok); `scripts/test_p7_accuracy.py` – testy dokładności P7 (liczba klatek, PTS, brak interpolacji przez cięcia, cache, anulowanie); `scripts/run_p7_acestep_exports.py excerpt|full` – eksporty ACE-Step 1080p24/1080p60/4K24/4K60; `scripts/run_p7_pipeline_test.py instrumental` – utwór instrumentalny (fragment, ≤ 7 klipów, 480p) z anulowaniem i wznowieniem; `scripts/run_p71_e2e_gui.py` – test końcowy całej aplikacji wyłącznie przez interfejs prosty (świeży projekt, analiza z cache, fragment 20–30 s, ≤ 5 klipów 480p, akceptacje, regeneracje, eksport, synchronizacja; limit liczy tylko czas aktywny, watchdog braku postępu zapisuje stosy wątków); `scripts/test_p71_recovery.py` – odzyskiwanie osieroconych zadań (bez GPU); `scripts/setup_postprocess.ps1` – instalacja modeli postprodukcji.
- `scripts/install_vclipmk.ps1 -Target <katalog>` – instalacja w wybranym katalogu poza C:; `python -m src.launcher_check` – kontrola systemu przed startem.
- `scripts/run_technical_checks.py` – CUDA, bitsandbytes, FFmpeg/Librosa, eksporty, GUI, syntetyczne metronomy (`reports/TECHNICAL_CHECKS.json`).
- `scripts/monitor_c_writes.py run --label X --out temp\monitor -- <polecenie>` / `idle --seconds N` – rejestr zmian na C: (weryfikacja P3.0); `scripts/p3_0_component_checks.py` – scenariusze: start aplikacji, Qwen, pobieranie modelu, pliki tymczasowe, strażnik.
- `python -m src.pathcheck --check` – kontrola lokalizacji i zmiennych zapisu.

## Ograniczenia

Teksty Music Flamingo (8B) bywają nieprecyzyjne (np. tonacja, metrum, etykiety gatunków); są oznaczane jako opis modelu, nie pomiar. Ocena subiektywna wymaga odsłuchu przez człowieka. Szczegóły: `reports/RAPORT_P1_2_MUSIC_ANALYZER_FINAL.md`, `reports/RAPORT_P2_LYRICS_ALIGNMENT.md`, `reports/RAPORT_P3_AI_DIRECTOR_STORYBOARD.md`. Scenariusz i prompty Qwen3.5 9B wymagają przeglądu przez człowieka; adaptery Wan/LTX nie zostały sprawdzone na generatorach.

Obrazy (P4, szczegóły: `reports/RAPORT_P4_IMAGE_GENERATION.md`): automatyczna kontrola nie sprawdza koloru włosów ani detali ubioru i nie potwierdza tożsamości — warianty referencji wymagają przeglądu przez człowieka przed akceptacją. Qwen-Image-Edit-2511 przy 3 referencjach wymaga ≈55–59 GB RAM systemowej. FLUX.2 Klein z 3 referencjami pomijał rekwizyt w teście 5/5 — rekwizyt kluczowy dla ujęcia warto opisać w prompcie lub użyć Qwen.

Wideo (P5, szczegóły: `reports/RAPORT_P5_VIDEO_GENERATION.md`): VideoQC nie zastępuje oceny artystycznej człowieka i może oflagować zamierzone wygaszenie do czerni jako dryf/zamrożenie. Tryb Audio-to-Video (LTX-2.5) ma charakter eksperymentalny i bez izolowanej ścieżki wokalu nie gwarantuje ramkowo dokładnego lip-syncu; dźwięk wygenerowany przez model nigdy nie zastępuje oryginalnego utworu. Wan 2.2 A14B w pełnych 20 krokach 720p (~35 min/klip) jest niepraktyczny na 16 GB VRAM (w praktyce używać wariantu LightX2V 4 kroki lub domyślnego LTX-2.5 INT8).

Montaż (P6, szczegóły: `reports/RAPORT_P6_AUTOMATIC_VIDEO_EDITING.md`): podgląd Qt w zakładce „Montaż” wyświetla napisy w dedykowanym pasku zsynchronizowanym z zegarem audio (renderowanie na obrazie z dokładnym fontem/obrysem/animacją `libass` następuje w eksporcie FFmpeg); złożone przejścia między ujęciami w podglądzie korzystają z selektywnego cache proxy na J:. W P7 napisy są rysowane bezpośrednio na obrazie podglądu (kontur, rozmiar względem wysokości eksportu).

Interfejs prosty (P7.1, szczegóły: `reports/RAPORT_P7_1_SIMPLE_INTERFACE.md`): test końcowy objął fragment 10 s i 3 klipy AI w 480p profilem „Szybki” (bez skalowania AI w eksporcie); pełny utwór nie był w P7.1 ponownie produkowany. Sterownik NVIDIA zapisuje własny, współdzielony cache shaderów D3D (`%LOCALAPPDATA%\NVIDIA\DXCache`) podczas odtwarzania wideo w Qt — tej lokalizacji nie da się przekierować dla jednego procesu.

---

## English summary

VClipMk is a local desktop application (Windows, NVIDIA RTX) that turns a song into a music video: music analysis (P1), lyrics alignment (P2), AI Director screenplay and storyboard (P3), local image generation with ComfyUI (P4), local video generation (P5), automatic beat-aware editing (P6), and final production with AI upscaling, frame interpolation and full automation (P7, P7.1).

- **Version 1.0.0.** Interrupted tasks (crash, close, reboot, sleep) are detected at every start by PID **and** process creation time and offered for resume; orphaned workers are stopped.
- **Simple mode (default):** one "Create music video" screen with four stages — Screenplay → Storyboard → Shots → Edit — each with a status and an accept-and-continue button. No video is generated before the storyboard is accepted. Going back recomputes only what changed; locked and accepted material is kept. Pause, cancel and resume never repeat finished generations. The **Simple / Advanced** switch (top right) shows all P1–P7 tabs on the same project data. Modes: A fully automatic, B semi-automatic (stops at each gate), C manual.
- **Final production:** select → interpolate → upscale → transitions → colour → subtitles → NVENC → mux → verify, in chunks with a lossless cache (subtitle/colour/codec changes never redo upscaling). Upscalers: NVIDIA RTX Video Super Resolution, Real-ESRGAN (x4plus, x2plus, animevideov3), FFmpeg Lanczos. Interpolators: NVIDIA RTX Video Frame Generation, RIFE 4.26, FILM, FFmpeg. Interpolation never crosses cuts; procedural clips are rendered natively at the target frame rate. Profiles: Fast, Standard (1080p24 VSR HIGH, H.265), High quality, Maximum (2160p24) and Custom; 24 fps is the default.
- **Model manager:** sizes, licences, features and benchmark results for every model; safe deletion that shows the space freed and features lost, never auto-deletes shared encoders/VAEs or defaults, and always asks for confirmation.
- **Data isolation:** every file (models, caches, environments, temp, logs, projects) stays inside the install folder. The default is `J:\VClipMk`; `scripts\install_vclipmk.ps1 -Target <folder>` installs anywhere except the system drive. A Python write guard blocks writes outside the folder; `scripts\monitor_c_writes.py` audits native writes. The only user-approved exception is the NVIDIA driver's shared NGX model store for RTX Video Super Resolution (`C:\ProgramData\NVIDIA\NGX\models`, ≈23 MB).
- **Start:** run `setup.ps1`, then `VClipMk.bat`, which runs a system check (`python -m src.launcher_check`) before the GUI.
- **Licences:** NVIDIA Music Flamingo is licensed for non-commercial use only; check every model's licence (shown in the model manager) before commercial use.

Reports: `reports/RAPORT_P7_FINAL_PRODUCTION.md`, `reports/RAPORT_P7_1_SIMPLE_INTERFACE.md` (Polish).
