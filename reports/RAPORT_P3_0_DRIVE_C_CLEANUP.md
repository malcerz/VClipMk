# RAPORT P3.0 — Oczyszczenie dysku C: i izolacja projektu na J:

Data: 2026-12-06 · VClipMk 0.2.1 · status: **PASS** (z odnotowanymi, nieuniknionymi zapisami systemowymi — sekcja 8)

Ścieżki użytkownika zapisano jako `%USERPROFILE%` / `%APPDATA%` / `%LOCALAPPDATA%`; w WSL katalog domowy jako `~`.

## 1. Wolne miejsce na C:

| Moment | Wolne na C: |
|---|---|
| Przed porządkami (2026-12-06 15:39) | 11 558 277 120 B (11,56 GB) |
| Po usunięciu plików VClipMk z C: | 11 573 649 408 B (11,57 GB) |
| Po całej weryfikacji (16:21) | 11 495 829 504 B (11,50 GB) |

- **Odzyskane na C: przez usunięcie plików VClipMk: 15,2 MB** (sekcja 2).
- Spadek o 62 MB w czasie ~40 min weryfikacji nie pochodzi od VClipMk. Monitor zarejestrował w tym czasie wyłącznie zapisy innych programów i systemu: Claude, Google, pakiety Windows, Prefetch, MSI Center, GoogleUpdater. Tymczasowy `swap.vhdx` WSL2 został usunięty po zatrzymaniu maszyny wirtualnej.
- Dlaczego zysk na C: jest mały:
  - P1.2 i P2 już wcześniej trzymały modele na J:.
  - Największy zbędny duplikat (Music Flamingo, 16,5 GB) był na J:.
  - Największy cache w WSL (pip, 1,2 GB) był w dysku dystrybucji na H:.

## 2. Usunięte pliki i katalogi (za zgodą użytkownika)

| Lokalizacja | Zawartość | Rozmiar | Uzasadnienie |
|---|---|---|---|
| `%APPDATA%\nltk_data` (C:) | tokenizer `punkt_tab`, 79 plików | 15 204 406 B | utworzony przez WhisperX/P2 przed przekierowaniem; nowa kopia w `J:\VClipMk\cache\nltk_data` |
| `%USERPROFILE%\.cache\torch` (C:) | pusty katalog po P1/P2 | 0 B | pozostałość po Torch Hub; cache jest w `J:\VClipMk\cache\torch` |
| WSL `~/.cache/pip` | 277 plików | 1 201 785 622 B | cache pip SongFormer sprzed przekierowania |
| WSL `~/.nv/ComputeCache` | 4 pliki | 133 387 B | cache CUDA JIT SongFormer; teraz `cache/wsl/cuda` |
| WSL `~/.cache/huggingface` | 10 plików | 30 234 B | moduły HF SongFormer; teraz `cache/huggingface/modules` |
| WSL `~/.cache/torch/kernels` | 1 plik | 20 136 B | teraz `cache/wsl/torch_kernels` |
| WSL `~/.cache/matplotlib` | 1 plik | 32 467 B | teraz `cache/wsl/matplotlib` |
| `J:\VClipMk\cache\huggingface\blobs` + `models--nvidia--music-flamingo-2601-hf` | duplikat Music Flamingo, 36 plików | 16 547 133 714 B | drugi egzemplarz w układzie `HF_HOME` (patrz niżej) |
| `J:\cache` | pusty katalog | 0 B | błąd starego `src/paths.py` (`parents[2]`) |

Duplikat Music Flamingo: przed usunięciem sprawdzono, że obie kopie `model.safetensors` mają ten sam SHA-256 (`4da26452…eb15b`, 16 534 531 504 B; dowód: `p3_0_evidence/music_flamingo_hash.json`). Zachowana kopia w `cache\huggingface\hub\` działa: pełna analiza P1 w GUI po usunięciu przeszła (sekcja 9). Przyczyna duplikatu: GUI pobierało Music Flamingo z `cache_dir=HF_HOME` zamiast `hub` — naprawione w `src/gui/app.py`.

Nie usuwano danych innych projektów ani niczego o niepewnym pochodzeniu. Nie było masowego czyszczenia AppData.

## 3. Przeniesione dane

Nic nie wymagało przenoszenia. Wszystkie modele, środowiska i cache VClipMk były już na J:, a pliki na C: były tylko odtwarzalnymi cache, więc usunięto je zamiast przenosić.

Dystrybucja WSL **Ubuntu nie jest na C:** — `ext4.vhdx` leży w `H:\WSL\Ubuntu`, więc zgodnie z zadaniem nie była przenoszona. `docker-desktop` (inny projekt) też jest na H:. Pliki projektu w WSL (środowisko SongFormer, cache, temp) są wyłącznie pod `/mnt/j/VClipMk`.

## 4. Lokalizacje modeli (wszystkie na J:)

| Model | Lokalizacja |
|---|---|
| Qwen3.5 9B Q4_K_M | `J:\VClipMk\models\ollama` — 7 blobów, 6,2 GB, nienaruszone po teście `pull` (tylko weryfikacja skrótu) |
| NVIDIA Music Flamingo 2601 | `J:\VClipMk\cache\huggingface\hub\models--nvidia--music-flamingo-2601-hf` |
| SongFormer (ASLP-lab) | `J:\VClipMk\cache\huggingface\models--ASLP-lab--SongFormer` (środowisko: `environments\songformer`, WSL) |
| Beat This! | `J:\VClipMk\cache\torch\hub\checkpoints\beat_this-final0.ckpt` |
| faster-whisper large-v3 | `J:\VClipMk\cache\huggingface\hub\models--Systran--faster-whisper-large-v3` (+ `models\whisper`) |
| WhisperX — wav2vec2 / conformer | `J:\VClipMk\cache\torch\hub\checkpoints\wav2vec2_*`, `cache\huggingface\hub\models--facebook--wav2vec2-conformer-rope-large-960h-ft` |
| Demucs htdemucs / htdemucs_ft | `J:\VClipMk\cache\huggingface\hub\models--adefossez--HTDemucs*` |
| NLTK punkt_tab | `J:\VClipMk\cache\nltk_data` |

Globalna Ollama (port 11434, modele na H:) nie była dotykana.

## 5. Przekierowanie zapisów (tylko procesy VClipMk i potomne)

`src/paths.py` jest centralnym modułem ścieżek. `bootstrap()` (import `src`) ustawia **27 zmiennych** wyłącznie w środowisku procesu:

- Hugging Face: `HF_HOME`, `HF_HUB_CACHE`, `HUGGINGFACE_HUB_CACHE`, `TRANSFORMERS_CACHE`, `HF_MODULES_CACHE`, `HF_XET_CACHE`, `HF_DATASETS_CACHE`;
- Torch i CUDA: `TORCH_HOME`, `PYTORCH_KERNEL_CACHE_PATH`, `CUDA_CACHE_PATH`, `TRITON_CACHE_DIR`, `TORCHINDUCTOR_CACHE_DIR`, `TORCH_EXTENSIONS_DIR`;
- Ollama: `OLLAMA_MODELS`;
- pip i Conda: `PIP_CACHE_DIR`, `CONDA_PKGS_DIRS`, `CONDA_ENVS_PATH`;
- pliki tymczasowe: `TEMP`, `TMP`, `TMPDIR`, `XDG_CACHE_HOME`;
- pozostałe: `PYTHONPYCACHEPREFIX`, `MPLCONFIGDIR`, `NUMBA_CACHE_DIR`, `NLTK_DATA`, `LIBROSA_DATA_DIR`, `PYANNOTE_CACHE`.

Ustawia też `PIP_REQUIRE_VIRTUALENV=1`, `PIP_NO_INPUT=1`, `tempfile.tempdir` i `sys.pycache_prefix`.

Zmiany w procesach i skryptach:
- Procesy robocze dostają `paths.child_env()`.
- Ollama dostaje `paths.ollama_env()`, z katalogiem domowym `cache\ollama_home`, bo Ollama zapisuje klucz i `model-recommendations.json` w katalogu domowym.
- Polecenia WSL dostają `paths.wsl_exports()`, czyli odpowiedniki `/mnt/j/VClipMk/cache/wsl/…`.
- `VClipMk.bat` i `setup.ps1` pobierają zmienne z `python -m src.pathcheck --print-env`. Skrypty instalacyjne korzystają z `scripts/project_env.ps1`.
- Zmienne globalne Windows i `.wslconfig` nie zostały zmienione.

## 6. Zabezpieczenia

- **Strażnik zapisu** (`sys.addaudithook`, tryb enforce):
  - obejmuje `open` w trybach zapisu, `os.mkdir/remove/rmdir/rename/replace/truncate/symlink/link` i `shutil.copyfile/copytree/rmtree/move`;
  - zapis poza `J:\VClipMk` kończy się błędem `ProjectWriteViolation` i wpisem w `logs\write_guard.log`;
  - działa w GUI, w procesach roboczych P1 i P2 oraz w workerze SongFormer w WSL (tam dozwolone są tylko `/mnt/j/VClipMk`, `/dev` i `/proc`).
- **Kontrole lokalizacji przed działaniem**:
  - `check_root()` odrzuca katalog projektu poza `J:\VClipMk` lub na dysku systemowym;
  - `ensure_inside()` chroni pobieranie modeli w GUI, interpreter i katalogi zadań workerów, `ollama pull` (tylko na własnym serwerze), eksporty i zapis logu;
  - `Assert-InProject` w PowerShell pilnuje instalacji venv.
- **Reguły** obowiązujące P3–P7: `AGENTS.md`, `.github/copilot-instructions.md`, README (sekcja „Przechowywanie danych”), skrypty instalacyjne, `VClipMk.bat` i konfiguracja workerów.

## 7. Monitoring zapisów na C:

Procmon nie jest zainstalowany, a sesja nie ma uprawnień administratora (ETW również ich wymaga). Zamiast tego użyto **`scripts/monitor_c_writes.py`**, który działa jak Procmon dla zmian plików:
- `ReadDirectoryChangesW`, rekursywnie na całym `C:\`, z buforem 1 MB;
- 0 przepełnień bufora we wszystkich przebiegach.

Ograniczenia tej metody:
- rejestruje zmiany plików, a nie identyfikator procesu;
- zdarzenia klasyfikuje porównaniem z oknem bazowym jako: noise = znane tło systemu i innych programów; suspect = lokalizacje domyślne komponentów VClipMk (`.cache`, `.ollama`, `nltk_data`, `\Temp\`, torch, pip…); unclassified = reszta.

Poprawność monitora potwierdzono sondą: zapisy w `%USERPROFILE%\.cache` i `C:\Users\Public` zostały wykryte jako suspect.

| Przebieg | Czas [s] | Zdarzenia | noise | suspect | unclassified | Wynik |
|---|---|---|---|---|---|---|
| Bazowy (bezczynność, początek) | 180 | 896 | 893 | 3 | 0 | 3 × `%LOCALAPPDATA%\NVIDIA` (DXCache sterownika w tle, bez VClipMk) |
| Strażnik zapisu (główny + lyrics env) | 3,5 | 36 | 36 | 0 | 0 | oba zapisy na C: **zablokowane**, plik nie powstał |
| Pliki tymczasowe (GUI, worker P1, worker P2) | 3,4 | 1 | 1 | 0 | 0 | wszystkie w `J:\VClipMk\temp` |
| Start aplikacji (okno, 8 zakładek) | 35,8 | 127 | 127 | 0 | 0 | OK |
| Qwen (start serwera, odpowiedź, `pull` istniejącego, stop) | 125,8 | 512 | 512 | 0 | 0 | OK; pliki domowe Ollama w `cache\ollama_home\.ollama` |
| Pobranie modelu HF (`tiny-random-bert`) | 25,0 | 136 | 136 | 0 | 0 | do `cache\huggingface\hub`, usunięty po teście |
| Instalacja zależności (pip w venv; pip globalny) | 15,6 | 36 | 36 | 0 | 0 | venv OK; globalny **odrzucony** („Could not find an activated virtualenv”) — kod 1 oczekiwany |
| Pełna analiza P1 w GUI (zimny start, SongFormer WSL2, Music Flamingo, Qwen) | 968,4 | 4666 | 4591 | 25 | 50 | suspect = `swap.vhdx` WSL2 (sekcja 8); unclassified = GoogleUpdater (49), `C:\Users\Public` (1 zmiana metadanych samego katalogu, 2,4 s po starcie WSL — prawdopodobnie usługa WSL/Windows; strażnik nie zarejestrował żadnej próby zapisu) |
| Synchronizacja P2 w GUI (zimna, `--fresh`) | 298,6 | 2047 | 2045 | 0 | 2 | unclassified = log MSI Center (niezwiązany) |
| Testy techniczne P1 | 24,5 | 187 | 187 | 0 | 0 | OK |
| Testy jednostkowe P2 | 3,4 | 57 | 57 | 0 | 0 | OK |
| Bazowy (bezczynność, koniec) | 180 | 1025 | 1025 | 0 | 0 | OK |

- `logs\write_guard.log`: w czasie weryfikacji tylko 2 zamierzone blokady testu strażnika. Komponenty VClipMk nie próbowały pisać poza J:.
- WSL po wszystkich przebiegach: w `~` brak nowych plików od 15:49; w `/tmp` i `/var/tmp` tylko katalogi usług systemd.

Dowody: `reports/p3_0_evidence/*.json` (przebiegi monitora, scenariusze komponentów, testy regresji, hash Music Flamingo).

## 8. Nieuniknione zapisy systemowe na C:

Mechanizmy Windows i sterowników, niezależne od zmiennych środowiskowych VClipMk. Zgodnie z zadaniem nie były zmieniane:

1. **WSL2 `swap.vhdx`** — `%LOCALAPPDATA%\Temp\<GUID>\swap.vhdx`:
   - tworzony przy starcie maszyny wirtualnej WSL2 (tu: przez SongFormer) i usuwany przy jej zatrzymaniu;
   - lokalizację można zmienić tylko globalnie przez `swapFile=` w `%USERPROFILE%\.wslconfig`, co wpływa na wszystkie dystrybucje (także docker-desktop), więc nie zostało ustawione;
   - **decyzja dla użytkownika:** dopisanie `swapFile=J:\\VClipMk\\cache\\wsl\\swap.vhdx` do `.wslconfig` przeniosłoby ten plik.
2. Windows Prefetch (`C:\Windows\Prefetch\PYTHON.EXE-*.pf`) i `Amcache.hve` — rejestr uruchomień programów prowadzony przez system.
3. Cache shaderów sterownika NVIDIA (`%LOCALAPPDATA%\NVIDIA Corporation`, `%LOCALAPPDATA%\NVIDIA\DXCache`) przy rysowaniu okna Qt. Występuje też w bezczynności (okno bazowe).
4. Wpisy stanu Windows (`%LOCALAPPDATA%\Packages`, `%LOCALAPPDATA%\Microsoft\Windows`, `SRU`) — tło systemu, również w oknie bazowym.

## 9. Regresja P1 i P2

| Test | Wynik |
|---|---|
| Pełna analiza P1 w GUI, zimny start (CC BY „Rxbyn – Bad Side”, wszystkie silniki, Music Flamingo NF4, Qwen) | **20/20 PASS**: segmenty, paleta, PL/EN, odsłuchy, edycja granic, ponowna analiza jednego segmentu, anulowanie w trakcie Music Flamingo (1,96 s), eksport |
| Synchronizacja P2 w GUI, zimna (separacja i transkrypcja od zera) | **21/21 PASS**: import, anulowanie, synchronizacja 165,8 s, karaoke, tryby odsłuchu, edycja, cofanie, przesunięcie globalne, ponowne wyrównanie linii, cache przy zmianie tekstu |
| Testy techniczne P1 (CUDA, bitsandbytes, FFmpeg/Librosa, eksporty, GUI, metronomy) | **PASS** |
| Testy jednostkowe P2 | **37/37 PASS** |
| Scenariusze P3.0: start aplikacji, Qwen, pobranie modelu, pip, pliki tymczasowe, strażnik | PASS (sekcja 7) |

## 10. Zmienione pliki

- `src/paths.py` (przepisany: moduł centralny, strażnik, zmienne Windows/WSL);
- `src/__init__.py`, `src/pathcheck.py` (nowy), `main.py`, `VClipMk.bat`, `setup.ps1`;
- `scripts/project_env.ps1` (nowy), `scripts/setup_lyrics_env.ps1`, `scripts/setup_songformer_wsl.sh`;
- `src/workers/process_runner.py`, `src/llm/ollama_runtime.py`, `src/analyzers/songformer/analyzer.py`, `src/analyzers/songformer/wsl_worker.py`;
- `src/gui/app.py`, `src/gui/lyrics_tab.py` (wyniki w `projects/<nazwa>_<sha8>/`, odczyt starszych wyników obok audio jako zapasowy, poprawka pobierania Music Flamingo);
- `scripts/monitor_c_writes.py`, `scripts/p3_0_component_checks.py` (nowe), `scripts/run_gui_checks.py`, `scripts/run_lyrics_gui_checks.py`;
- `AGENTS.md`, `.github/copilot-instructions.md` (nowe), `README.md`.

Zmiana zachowania: wyniki P1/P2 trafiają teraz do `J:\VClipMk\projects\<nazwa>_<sha8>\` zamiast obok pliku audio. Starsze wyniki obok audio są tylko odczytywane.

## 11. Potwierdzenie reguł

Reguły izolacji (wszystko pod `J:\VClipMk`, brak instalacji globalnych, przerwanie instalacji komponentu, którego zapisów nie da się przekierować, brak masowego czyszczenia, raport zapisów) są zapisane w:
- `AGENTS.md`, `.github/copilot-instructions.md`, README;
- skryptach instalacyjnych (`setup.ps1`, `scripts/project_env.ps1`, `scripts/setup_lyrics_env.ps1`, `scripts/setup_songformer_wsl.sh`) i `VClipMk.bat`;
- konfiguracji workerów (`process_runner`, `ollama_runtime`, SongFormer).

Obowiązują dla P3–P7. P3 może być kontynuowane.
