# VClipMk — AGENTS.md

> Zasady dla agentów programistycznych (Claude Code, Codex, Copilot i innych). Obowiązują we wszystkich etapach: P3, P4, P5, P6, P7 i kolejnych.

## 1. Bezwzględna izolacja danych na J: (P3.0)

Wszystkie pliki związane z VClipMk są przechowywane **wyłącznie w `J:\VClipMk\`**. Dotyczy to:

- modeli AI i ich wag;
- Hugging Face, Ollama, PyTorch / Torch Hub, Whisper, WhisperX, Demucs i SongFormer;
- środowisk Python, pip i Conda oraz instalatorów i pobieranych archiwów;
- plików tymczasowych (TEMP/TMP/TMPDIR);
- cache CUDA, NVIDIA, Triton, Transformers, kompilacji i bibliotek;
- zbiorów testowych, logów, raportów i benchmarków;
- danych WSL2 używanych przez projekt;
- przyszłych instalacji ComfyUI oraz generatorów obrazów i wideo.

Zasady pracy:

- **Nie zapisuj niczego na C:** i nie używaj domyślnych katalogów użytkownika: `%USERPROFILE%\.cache`, `%APPDATA%`, `%LOCALAPPDATA%`, `~/.ollama`, `~/.nv` i podobnych.
- **Nie instaluj zależności globalnie.** Używaj tylko venv w `J:\VClipMk\.venv310` albo `J:\VClipMk\environments\<nazwa>`. `PIP_REQUIRE_VIRTUALENV=1` blokuje `pip install` poza venv.
- Jeżeli komponent nie pozwala zmienić lokalizacji zapisu, **wstrzymaj jego instalację i zgłoś problem** — nie instaluj go „na próbę”.
- Nie ustawiaj zmiennych środowiskowych globalnie (rejestr, profil użytkownika). Obowiązują tylko w procesach VClipMk i ich procesach potomnych.
- Nie ingeruj w mechanizmy Windows niezwiązane z projektem. Nie usuwaj cudzych modeli, środowisk, dystrybucji WSL ani cache.
- Globalny Ollama użytkownika (port 11434, `OLLAMA_MODELS` użytkownika) jest nietykalny. VClipMk używa własnego `ollama serve` na porcie 11435 z `OLLAMA_MODELS=J:\VClipMk\models\ollama` i `USERPROFILE/HOME=J:\VClipMk\cache\ollama_home`.

### Mechanizm (nie omijaj go)

- `src/paths.py` to jedyne źródło ścieżek. `import src` wywołuje `bootstrap()`, który:
  - sprawdza, że kod działa z `J:\VClipMk`;
  - ustawia zmienne: `HF_HOME`, `HF_HUB_CACHE`, `HF_DATASETS_CACHE`, `TORCH_HOME`, `OLLAMA_MODELS`, `PIP_CACHE_DIR`, `CONDA_PKGS_DIRS`, `CONDA_ENVS_PATH`, `TEMP/TMP/TMPDIR`, `XDG_CACHE_HOME`, `CUDA_CACHE_PATH`, `TRITON_CACHE_DIR`, `TORCHINDUCTOR_CACHE_DIR`, `TORCH_EXTENSIONS_DIR`, `PYTHONPYCACHEPREFIX`, `MPLCONFIGDIR`, `NUMBA_CACHE_DIR`, `NLTK_DATA` i inne;
  - instaluje strażnika zapisu (Python audit hook). Każdy zapis poza `J:\VClipMk` (`open` do zapisu, `mkdir`, `rename`, `replace`, `remove`, `copy`, `rmtree`) przerywa operację wyjątkiem `ProjectWriteViolation` i trafia do `logs/write_guard.log`.
- Nowy kod, skrypt lub proces roboczy musi zaczynać się od `import src` (albo uruchamiać się przez `run_job`, który przekazuje `paths.child_env()`).
- Procesy potomne startuj z `env=paths.child_env()`, a serwer Ollama z `paths.ollama_env()`. Polecenia WSL poprzedzaj `paths.wsl_exports()`.
- Przed pobraniem modelu, instalacją zależności lub startem procesu wywołaj `paths.ensure_inside(...)` lub `paths.require_env(...)`.
- Skrypty instalacyjne PowerShell zaczynają się od `. "$PSScriptRoot\project_env.ps1"` (główny `setup.ps1`: `. "$PSScriptRoot\scripts\project_env.ps1"`). Ten plik ustawia zmienne z `src/paths.py` i udostępnia `Assert-InProject`. `VClipMk.bat` sprawdza lokalizację i uruchamia `python -m src.pathcheck --check`.
- Wyniki projektu trafiają do `J:\VClipMk\projects\<nazwa>_<sha8>\`, nie obok pliku audio użytkownika.
- Nie wyłączaj strażnika. `VCLIPMK_WRITE_GUARD=audit` (tylko zapis do logu) wolno użyć wyłącznie do diagnostyki i nigdy w kodzie produkcyjnym.
- **Wyjątek sterownika zatwierdzony przez użytkownika (P7, 2026-12-07):** NVIDIA RTX Video Super Resolution (`nvidia-vfx`) przez środowisko NGX sterownika pobiera i aktualizuje swoje modele do współdzielonego magazynu `C:\ProgramData\NVIDIA\NGX\models\{vsr,truehdr}` (ok. 23 MB) i dopisuje wpis do `nvngx_config.txt`. Ścieżkę ustala globalny klucz rejestru sterownika (`NGXCore\NGXPath`, współdzielony z DLSS), więc **nie wolno** jej przekierowywać. Monitor oznacza te zapisy klasą `driver_exception`. Każdy inny zapis NGX/VFX na C: jest błędem. RTX Video Frame Generation, Real-ESRGAN i RIFE/FILM nie zapisują niczego na C:.
- Strażnik widzi operacje Pythona. Zapisy natywne (sterownik CUDA, Qt, `ollama.exe`, WSL) weryfikuj monitorem: `scripts/monitor_c_writes.py` (watcher C: + okno bazowe). Po dodaniu nowego komponentu uruchom go pod monitorem i opisz wynik w raporcie.

## 2. Repozytorium i dane prywatne

- Repozytorium: `malcerz/VClipMk`, gałąź `main`. Commit i push wykonuj tylko po pozytywnych testach, gdy zadanie tego wymaga.
- Dodawaj wyłącznie przejrzane, nazwane pliki. Nie używaj `git add .` ani `git add -A`.
- Nie publikuj prywatnych nagrań, pełnych tekstów piosenek ani danych ujawniających prywatną kolekcję. Na zrzutach ekranu i w przykładach używaj tylko materiału z odpowiednią licencją (np. CC BY z JamendoLyrics).
- W raportach zastępuj ścieżki profilu użytkownika `%USERPROFILE%` / `%APPDATA%`.

## 3. Usuwanie i porządki

- Przed usunięciem potrzebnych plików zweryfikuj kopię na J: (SHA-256) i działanie komponentu.
- Usuwaj tylko pliki, których pochodzenie z VClipMk jest jednoznaczne. Pliki o niepewnym pochodzeniu zostaw i opisz w raporcie.
- Nie czyść masowo AppData ani katalogów systemowych.

## 4. Raporty

- Raporty etapów: `J:\VClipMk\reports\RAPORT_<ETAP>.md`, dowody w `reports/<etap>_evidence/` (bez danych prywatnych).
