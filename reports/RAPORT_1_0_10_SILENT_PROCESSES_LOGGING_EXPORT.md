# Raport VClipMk 1.0.10 — eliminacja okien konsoli, pełne logowanie i naprawa eksportu

Data: 2026-12-10  
Zakres: eliminacja okien konsoli we wszystkich etapach P1–P7, centralny system logowania i zakładka Log, naprawa błędu `NvVFXError (code -7)`, inteligentne skalowanie per klip oraz klasyfikacja komunikatów błędów.

## 1. Eliminacja okien konsoli

- Utworzono centralny moduł `src/process_utils.py`:
  - Na Windows każde wywołanie `silent_popen`, `silent_run`, `silent_check_output` wymusza `CREATE_NO_WINDOW` oraz `STARTUPINFO(dwFlags=STARTF_USESHOWWINDOW, wShowWindow=SW_HIDE)`.
  - `configure_qprocess` dla `QProcess` uruchamia `pythonw.exe` (podsystem GUI — brak alokacji konsoli) z zachowaniem pełnych potoków `stdin/stdout/stderr` oraz przekierowaniem logów.
  - `stream_pipe` drenuje potoki `stdout`/`stderr` w wątkach w tle (brak zakleszczeń buforów, logowanie na żywo).
- Zmigrowano wszystkie wywołania `subprocess.*` i `QProcess` w całym `src/` (FFmpeg/FFprobe, workery GPU P4/P5/P7, `FrameReader`/`FrameWriter` wewnątrz `src/postprocess/worker.py`, ComfyUI, Ollama, ACE-Step, SongFormer/WSL, generowanie miniaturek, podgląd, eksport, `launcher_check`). Audyt statyczny potwierdził **0** surowych wywołań `subprocess.Popen/run/check_output`, `os.system` ani `shell=True` poza `src/process_utils.py`.
- Przygotowano ciche uruchamianie aplikacji:
  - `VClipMk.pyw` (wykonuje `paths.bootstrap()` i `launcher_check` bez konsoli w procesie `pythonw.exe`, w razie błędu krytycznego wyświetla okno dialogowe).
  - `VClipMk.vbs` (uruchomienie bez mignięcia CMD).
  - Zaktualizowano `VClipMk.bat` do natychmiastowego startu `pythonw.exe VClipMk.pyw`.

## 2. Centralny system logowania i zakładka Log

- Utworzono `src/logging_hub.py`:
  - Zapis na dysku z rotacją (`RotatingFileHandler`, 5 MB × 5 plików) wyłącznie w `J:\VClipMk\logs\vclipmk.log` (chronione przez `paths.ensure_inside`).
  - Ograniczony bufor w pamięci (5000 wpisów) i redakcja sekretów/tokenów (`Bearer`, `hf_`, `sk-`, `api_key`, `token`, `password`).
  - Przechwytywanie `stdout`/`stderr` procesu GUI oraz potoków procesów potomnych na żywo.
- Utworzono `src/gui/log_panel.py` (`LogPanel` + modeless `LogDialog`):
  - Znaczniki czasu z dokładnością do milisekund, nazwa modułu, poziomy `DEBUG` / `INFO` / `WARNING` / `ERROR`, kolorowanie ostrzeżeń i błędów.
  - Filtrowanie według poziomu, modułu i wyszukiwanego tekstu.
  - Auto-przewijanie (z możliwością wyłączenia), kopiowanie całego logu, zapis do pliku w `J:\VClipMk\logs\`, przycisk otwierający katalog logów, limit 4000 linii w widoku GUI i paczkowane odświeżanie co 80 ms.
- Podpięto `LogPanel` do zakładki **Log** (`src/gui/app.py`) oraz dodano **„Więcej ▾ → Otwórz Log…”** w prostym interfejsie (`src/gui/production_view.py`).

## 3. Przyczyna błędu `NvVFXError (code -7)` i inteligentne skalowanie

- **Ustalona przyczyna**: empiryczny test `nvvfx` 0.2.0.0 (`VideoSuperRes`) potwierdził, że NVIDIA RTX VSR obsługuje wyłącznie powiększanie (`output >= input`). Przekazanie klipu 720p (np. `720×1280` lub `1280×720`) z celem 480p (`480×856` / `856×480`) powodowało natychmiastowe `NvVFXError: NvVFX_Run failed: An invalid parameter value has been supplied for this effect+selector (code -7)`. Dodatkowo wyliczany crop mógł przyjmować nieparzyste wymiary (np. `1280×719`).
- **Naprawa (`src/postprocess/geometry.py`, `worker.py`, `engine.py`, `retime.py`)**:
  - Wymuszenie parzystych wymiarów przycinania z zachowaniem proporcji `16:9` i `9:16`.
  - Decyzja skalowania per klip (`decide_clip_scaling`):
    - `720p → 480p`: zwykły downscaling bez AI (`downscale`).
    - `480p → 480p` / `720p → 720p`: dopasowanie geometrii bez AI (`geometry_only` / `none`).
    - `480p → 1080p`, `720p → 1080p`, `720p → 4K`: RTX VSR (jeśli włączony i parametry są zgodne z SDK).
  - Gdy żaden klip w eksporcie nie wymaga AI ani zmiany FPS, worker GPU jest pomijany (bezpośredni render FFmpeg Lanczos).
  - Walidacja parametrów przed `NvVFX_Run` (`validate_vsr_params`, kontrola dtype/CUDA/wymiarów); w razie błędu VSR brak cichego fallbacku — zwracany jest jawny błąd `[VSR_PARAM_ERROR]` i propozycja eksportu bez skalowania AI.

## 4. Klasyfikacja komunikatów błędów

- Utworzono `src/error_classifier.py` rozróżniający kategorie: `vram`, `vsr_params`, `missing_model`, `worker_start`, `decode`, `encode`, `corrupt_file`, `disk_space`, `ollama`, `clipbank`, `acceptance`.
- Usunięto błędne dopasowanie podciągu `"comfy"` (które zamieniało każdy traceback ze ścieżką `environments\comfyui\...` na komunikat „Serwer generatora nie wystartował”).
- W prostym interfejsie (`src/gui/production_view.py`) baner problemu pokazuje krótki opis + wskazówkę oraz przyciski **„Otwórz Log”** i (przy błędzie VSR) **„Eksportuj bez skalowania AI”**; pełny traceback trafia do Logu.

## 5. Wyniki weryfikacji

- Testy jednostkowe (`python -m unittest tests/test_1_0_10_silent_logging_export.py -v`): **6/6 PASS**.
- Eksport istniejącego projektu (fragment 6 s, `480p24`, `H.265 NVENC`, RTX VSR włączony, wszystkie zaakceptowane materiały nienaruszone): **PASS** (`480×854@24/1`, `hevc_nvenc`, `scaling_counts={'downscale': 2}`, worker GPU pominięty).
- Eksport mieszanego fragmentu `480p (480×832) + 720p (720×1280)` z włączonym RTX VSR:
  - `480p24 H.265 NVENC`: **PASS** (`480×854`, `scaling_counts={'downscale': 1, 'geometry_only': 1}`, worker pominięty).
  - `1080p24 H.265 NVENC`: **PASS** (`1080×1920`, `scaling_counts={'ai_upscale': 2}`, RTX VSR 0.2.0.0: 176 kl. w 6.06 s, 29.04 kl./s, szczyt VRAM 0.115 GiB).
- Rzeczywiste GUI Windows (`pythonw.exe VClipMk.pyw`, inspekcja Win32 `EnumWindows` całego drzewa procesów): **PASS** — okno główne widoczne, **0 okien konsoli**, kompletny log w `J:\VClipMk\logs\vclipmk.log`.
- Izolacja zapisu na `J:\VClipMk\`: zachowana, zero zapisów danych projektowych na `C:`.
