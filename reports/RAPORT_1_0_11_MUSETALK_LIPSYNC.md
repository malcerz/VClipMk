# Raport VClipMk 1.0.11 — synchronizacja śpiewu Lip-Sync (MuseTalk 1.5)

Data: 2026-12-10  
Sprzęt: NVIDIA GeForce RTX 5070 Ti 16 GB (Blackwell SM120), Windows 11  
Zakres: integracja MuseTalk 1.5 (etap P5.5) w odseparowanym środowisku na `J:\VClipMk\`, separacja wokalu z cache P2 (Demucs), rozszerzenie `vocal_timeline.json`, Reżysera, Banku klipów, montażu i GUI, kontrola jakości (QC) oraz praktyczne testy na 3 krótkich klipach.

## 1. Architektura i izolacja na `J:\VClipMk\`

- **Środowisko**: `J:\VClipMk\environments\musetalk\` (CPython 3.13.18, `torch 2.14.1+cu130` kompatybilny z SM120, `diffusers`, `transformers`, `hf_xet`, `librosa`, `soundfile`, `opencv-python-headless`, `facenet-pytorch`). Instalator: `scripts/setup_musetalk.ps1`.
- **Kod silnika**: `J:\VClipMk\engines\MuseTalk\` (`TMElyralab/MuseTalk`).
- **Wagi**: `J:\VClipMk\models\musetalk\` (`musetalkV15/unet.pth` + `musetalk.json`, `sd-vae/`, `whisper/`, `face-parse-bisent/`).
- **Moduł integracji**: `src/lipsync/` (`__init__.py`, `audio.py`, `qc.py`, `worker.py`, `runner.py`, `sync_guard.py`).
- Istniejące środowiska (`.venv310`, `environments\comfyui`, `environments\lyrics`, `environments\songformer`) pozostały nietknięte. Brak zapisów danych projektowych na `C:`.
- Wszystkie procesy potomne i FFmpeg w workerze korzystają z `src/process_utils.py` (`CREATE_NO_WINDOW`, `STARTUPINFO/SW_HIDE`) i `src/logging_hub.py` (zero okien konsoli, pełny zapis do `J:\VClipMk\logs\vclipmk.log`).

## 2. Licencje modelu i zależności

| Komponent | Licencja / warunki |
|---|---|
| Kod MuseTalk (`TMElyralab/MuseTalk`) | MIT License |
| Wagi MuseTalk 1.5 (`unet.pth`) | Dozwolone użycie komercyjne; przy wdrożeniu komercyjnym wymagana weryfikacja warunków zbioru treningowego HDTF |
| `stabilityai/sd-vae-ft-mse` | MIT / CreativeML Open RAIL-M |
| `openai/whisper-tiny` | MIT License |
| `face-parse-bisent` (BiSeNet / ResNet-18) | MIT License |
| `facenet-pytorch` (MTCNN + InceptionResnetV1) | MIT License |

## 3. Wdrożone funkcje

- **Separacja wokalu (`src/lipsync/audio.py`)**: ponowne użycie istniejącego `vocals.wav` z cache Demucs (`J:\VClipMk\cache\lyrics\<sha256>\sep-*\vocals.wav`), weryfikacja zgodności długości z oryginalnym MP3 (`delta_s = 0.0 s` na wszystkich 3 testowanych projektach), precyzyjne wycinanie fragmentu bez obcinania ciszy i bez zmiany tempa.
- **Rozszerzone planowanie (`src/lyrics/vocal_timeline.py`, `src/director/performance.py`)**:
  - Role wokalne: `instrumental`, `singing_male`, `singing_female`, `spoken`, `whispered`, `uncertain`, `silence` (estymacja F0 z wokalu Demucs + sygnały z analizy).
  - Śpiewające ujęcia planowane wyłącznie w potwierdzonych oknach wokalnych (nigdy w instrumentalnym intro/przerwach/outro).
  - Reguły promptów bazowych LTX dla wokalistów (zbliżenie/półzbliżenie, widoczna twarz, mikrofon niezasłaniający ust, długość 3–6 s, wokaliści bez instrumentów).
- **Śledzenie twarzy i worker GPU (`src/lipsync/worker.py`, `runner.py`)**:
  - Model ładowany **raz na kolejkę** w FP16 (`batch_size=8` przy 16 GB VRAM), zwalnianie VRAM po zakończeniu kolejki.
  - Cache detekcji twarzy w `J:\VClipMk\cache\lipsync\`.
  - Weryfikacja tożsamości (`MTCNN + InceptionResnetV1`) — w scenach wielotwarzowych nie animuje pozostałych muzyków.
  - Osobny zapis bez nadpisywania bazy: `original.mp4`, `lipsync.mp4`, `vocal_fragment.wav`, `lipsync_metadata.json`.
  - Obsługa natywnego `24 FPS` oraz konwersji `25 FPS → 24 FPS` z zachowaniem dokładnej długości czasowej.
- **Bank klipów (`src/clipbank/store.py`)**: opcjonalne kategorie bazowe wokalistów (`vocalist_male_mic`, `vocalist_female_mic`, `vocalist_male_studio`, `vocalist_female_concert`, `vocal_mode="lipsync_base"`). Oryginały w banku nie są modyfikowane; wyniki Lip-Sync należą wyłącznie do konkretnego utworu.
- **Strażnik synchronizacji montażu (`src/lipsync/sync_guard.py`)**: kontroluje zgodność SHA-256 utworu, prędkości (`1.0×`) i zakresu czasowego audio-video.
- **GUI (`src/gui/production_view.py`, `src/gui/director_tab.py`)**:
  - W sekcji „Występ zespołu”: przełącznik Lip-Sync (domyślnie wyłączony — brak wymuszania w produkcji automatycznej), silnik (`MuseTalk 1.5` / `LTX Audio-to-Video (eksperymentalny)`), wokal (`Automatyczny` / `Męski` / `Żeński`), udział ujęć wokalnych (`0–100%`, domyślnie `40%`), izolowany wokal (domyślnie włączony) oraz podgląd zaplanowanego czasu śpiewu i liczby operacji Lip-Sync.
  - W etapie „3. Ujęcia” (bez dodawania 5. etapu): oznaczenia `BANK — Google Flow`, `AI — LTX`, `LIP-SYNC — MuseTalk / oczekuje / błąd`, odtwarzanie z dźwiękiem, porównanie przed/po (`CompareDialog`), regulacja przesunięcia w ms, ponowienie samego Lip-Sync oraz odrzucenie Lip-Sync bez regeneracji bazowego klipu LTX.

## 4. Wyniki testów praktycznych (RTX 5070 Ti 16 GB, FP16, `batch_size=8`)

Wszystkie 5 wariantów uruchomiono w jednej kolejce workera (jedno ładowanie modelu, bez modyfikacji oryginalnych projektów).

- **Czas ładowania modelu**: `9.718 s`
- **Szczytowe zużycie VRAM**: `4.946 GiB` (z 16 GiB)
- **Zgodność długości wokalu Demucs z MP3**: `0.000 s` (3/3 projekty)

| Test | Proporcje / Rozdz. | Audio / FPS | Czas inf. [s] | FPS inf. | Różnica A-V [ms] | Detekcja twarzy | Podob. po Lip-Sync | Uwagi QC |
|---|---|---|---:|---:|---:|---:|---:|---|
| 1a. Wokal męski (baza 16:9) | 16:9 · 1280×704 | Izolowany wokal · 24 FPS | 2.38 | 47.55 | 0.02 | 93.4 % | 0.724 | Ruch ust w przerwach — ręczna ocena |
| 1b. Wokal męski (porównanie miks) | 16:9 · 1280×704 | Pełny miks · 24 FPS | 2.14 | 52.77 | 0.02 | 93.4 % | — (cache) | Brak ostrzeżeń |
| 1c. Wokal męski (porównanie 25 FPS) | 16:9 · 1280×704 | Izolowany wokal · 25→24 FPS | 2.24 | 52.76 | 0.02 | 93.7 % | 0.721 | Identyczna długość, 0 dryfu |
| 2. Wokal żeński (operowy, 9:16) | 9:16 · 720×1280 | Izolowany wokal · 24 FPS | 3.46 | 54.87 | 0.02 | 100.0 % | 0.631 | Oflagowane do ręcznej oceny tożsamości |
| 3. Trudniejszy fragment (krzyk, 9:16) | 9:16 · 448×832 | Izolowany wokal · 24 FPS | 2.05 | 51.82 | 0.02 | 87.6 % | 0.471 | 15 kl. wielotwarzowych, ręczna ocena |

### Ścieżki do filmów porównawczych (do ręcznej oceny użytkownika, wyłącznie lokalnie na `J:`)

- `J:\VClipMk\temp\lipsync_review_1_0_11\01_male_16x9_isolated_24fps\` (`original.mp4`, `lipsync.mp4`, `vocal_fragment.wav`, `lipsync_metadata.json`)
- `J:\VClipMk\temp\lipsync_review_1_0_11\01b_male_16x9_fullmix_24fps\`
- `J:\VClipMk\temp\lipsync_review_1_0_11\01c_male_16x9_isolated_25fps\`
- `J:\VClipMk\temp\lipsync_review_1_0_11\02_female_9x16_isolated_24fps\`
- `J:\VClipMk\temp\lipsync_review_1_0_11\03_hard_shout_9x16_isolated_24fps\`

## 5. Rzeczywiste ograniczenia MuseTalk 1.5 i rekomendacje

1. **Śpiew ekspresyjny / krzyk / operowe wibrato**: MuseTalk 1.5 jest trenowany głównie na mowie — przy bardzo szerokim otwarciu ust, krzyku lub gwałtownych ruchach głowy spada podobieństwo dolnej połowy twarzy (co QC rzetelnie flaguje do ręcznej oceny).
2. **Rozdzielczość twarzy 256×256**: obszar ust jest syntetyzowany w 256×256 i skalowany z powrotem do klatki, więc przy bardzo dużych zbliżeniach 720p/1080p dolna część twarzy może być lekko miększa niż reszta kadru.
3. **Sceny wielotwarzowe bez referencji wokalisty**: wymagają zdjęcia referencyjnego wokalisty (np. z `ClipBank`), aby jednoznacznie odróżnić wokalistę od pozostałych muzyków.
4. **Status funkcji**: Lip-Sync pozostaje **domyślnie wyłączony** (opcjonalny, nie wymuszany w produkcji automatycznej) do czasu ręcznej oceny filmów porównawczych przez użytkownika.
5. **Testy regresyjne**: `python -m unittest tests/test_1_0_10_silent_logging_export.py tests/test_1_0_11_musetalk_lipsync.py -v` — **12/12 PASS**.
