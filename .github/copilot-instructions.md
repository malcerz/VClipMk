# VClipMk — instrukcje dla GitHub Copilot

Pełne zasady: `AGENTS.md` w katalogu głównym. Najważniejsze (obowiązują w P3–P7 i dalej):

1. Wszystkie dane VClipMk (modele, cache, środowiska, pliki tymczasowe, logi, raporty, zbiory testowe, WSL) są wyłącznie w `J:\VClipMk\`. Nic nie trafia na C: ani do katalogów profilu użytkownika.
2. Ścieżki pochodzą tylko z `src/paths.py` (`ROOT`, `CACHE`, `MODELS`, `TEMP`, `PROJECTS`, `project_dir()`). Nie wpisuj ścieżek na sztywno i nie używaj `Path.home()`, `%APPDATA%`, `%LOCALAPPDATA%` ani `~/.cache`.
3. Każdy proces zaczyna od `import src`: przekierowania zmiennych i strażnik zapisu, który przerywa zapis poza `J:\VClipMk` wyjątkiem `ProjectWriteViolation`. Procesy potomne startują z `paths.child_env()`, serwer Ollama z `paths.ollama_env()`, polecenia WSL z prefiksem `paths.wsl_exports()`.
4. Przed pobieraniem modeli, instalacją zależności i startem procesów roboczych wywołaj `paths.ensure_inside()` lub `paths.require_env()`.
5. Żadnych instalacji globalnych (`PIP_REQUIRE_VIRTUALENV=1`), tylko venv w `.venv310` lub `environments/`. Skrypty instalacyjne zaczynają od `. "$PSScriptRoot\project_env.ps1"` (główny `setup.ps1`: `. "$PSScriptRoot\scripts\project_env.ps1"`).
6. Komponentu, który nie pozwala zmienić lokalizacji zapisu, nie instaluj — zgłoś problem.
7. Globalny Ollama użytkownika (port 11434) i cudze modele, środowiska oraz dystrybucje WSL są nietykalne.
8. Nie commituj prywatnych nagrań, pełnych tekstów piosenek ani ścieżek profilu użytkownika.
