# RAPORT 1.0.18 — integracja ze wspólną instalacją Ollama

Data: 2026-12-17 · wersja `1.0.18` · zakres: tylko warstwa LLM (P1 opis PL, P3 reżyser). ClipBank, LTX A2V i pozostałe etapy produkcji nie zostały zmienione. Nie generowano filmów ani obrazów.

## 1. Wykryta instalacja (stan na 2026-12-17)

| Element | Wynik |
|---|---|
| `ollama.exe` | `H:\Ollama\ollama.exe` (oraz `ollama app.exe`) |
| Serwer wspólny | `http://127.0.0.1:11434`, Ollama **0.40.21**, uruchomiony przez aplikację Ollama |
| `OLLAMA_MODELS` (maszyna) | `H:\Dysk512\Ollama\Models` |
| `OLLAMA_MODELS` (użytkownik) | `\\?\Volume{cf6bffbf-2ac8-493b-92ad-3f44918df9de}\Ollama\Models` → przez `GetVolumePathNamesForVolumeNameW` = `H:\Dysk512\Ollama\Models` (osobny wolumin zamontowany w folderze `H:\Dysk512`, ~320 GB wolnego) |
| Magazyn na C:? | **Nie** — wymóg 10 spełniony, brak blokady |
| Modele na serwerze (`/api/tags`) | 8: `hf.co/ngquocvinh/Qwen4-35B-A3B-GGUF:IQ2_M_XL` (IQ2_M, 36,7 GB), `gpt-oss:20b`, `qwen3.5:4b`, `qwen3.6:27b`, `gemma4:latest`, `deepseek-coder:6.7b-instruct`, `qwen3:14b`, `qwen2.5-coder:14b` |
| **Qwen3.5 9B Q4_K_M** (domyślny reżyser) | **Brak we wspólnym magazynie.** Jest tylko w dawnym prywatnym magazynie VClipMk `J:\VClipMk\models\ollama` |
| Dawny serwer VClipMk :11435 | Nadal działa (PID 45392, uruchomiony z PowerShell przed 1.0.18, model `qwen3.5:9b-q4_K_M`). 1.0.18 go nie używa i **nie zamyka** — można go zakończyć ręcznie |

Dowód: `reports/1_0_18_evidence/ollama_store.json` (`scripts/ollama_shared_store.py`, tryb raportu).

## 2. Zmiany

- **`src/llm/ollama_runtime.py`** (przepisany): klient wspólnego serwera.
  - adres: `VCLIPMK_OLLAMA_HOST` > `J:\VClipMk\config\ollama.json` (`host`) > `127.0.0.1:11434` (wymóg 7);
  - `list_models()` przez `/api/tags`, `detect()` (exe, procesy, wersja, rzeczywisty `OLLAMA_MODELS` z rejestru użytkownika/maszyny, rozwinięcie ścieżki woluminu, flaga dysku systemowego);
  - `start()` tylko sprawdza, czy serwer odpowiada — **nie uruchamia instancji** (wymóg 2); `stop()` nic nie zamyka; `pull()` zawsze odmawia (wymóg 8);
  - anulowanie generowania zamyka połączenie HTTP (serwer przerywa tylko to zapytanie), zamiast zabijać proces serwera;
  - `unload()` / `unload_vclipmk_models()` zwalniają z VRAM tylko modele używane przez VClipMk (lista w `cache\ollama_used_models.json` na J:); modele innych aplikacji zostają i są logowane jako ostrzeżenie.
- **`src/paths.py`**: `OLLAMA_MODELS` usunięte z wymuszanych zmiennych (nie wymuszamy J:); usunięto `ollama_env()`. Dawny magazyn: `OLLAMA_MODELS_LEGACY`. Nowy **`paths.shared_store_writes(root)`** — wyjątek strażnika zapisu ograniczony do bieżącego wątku i bloku `with`, odrzuca dysk systemowy i katalog główny dysku, każdy zapis logowany jako `shared_store_exception`. Strażnik dalej blokuje wszystko inne poza J: (brak globalnego zniesienia ograniczeń). `scripts/project_env.ps1` nie sprawdza już `OLLAMA_MODELS`.
- **Reżyser P3** (`src/director/llm.py`, `engine.py`): model z `settings["model"]` projektu (`state.json`), domyślnie `qwen3.5:9b-q4_K_M`; zmiana modelu zwalnia poprzedni i tworzy nowego klienta. Komunikat przy braku modelu wskazuje serwer i wybór innego modelu.
- **GUI — zakładka Reżyser** (wymogi 5–7): wiersz „Model reżysera” (lista z `/api/tags`: domyślny Qwen3.5 9B na pierwszym miejscu — oznaczony „BRAK na serwerze”, gdy go nie ma; potem wszystkie kwantyzacje Qwen4 35B A3B, także niestandardowe z hf.co; potem pozostałe modele czatowe, bez modeli tylko-embedding), „Odśwież modele”, pole „Serwer Ollama” + „Zapisz adres”, linia stanu (wersja, adres, liczba modeli, magazyn, ostrzeżenia). Wybór zapisywany natychmiast w ustawieniach projektu.
- **GUI — Modele / menedżer modeli**: status Qwen3.5 9B ze wspólnego serwera; „Pobierz” i „Usuń” dla Ollama odmawiają (nie pobieramy, nie usuwamy z cudzego magazynu). Rejestr: wpis „Ollama — wspólny serwer” (tylko odczyt, bez ścieżek do usunięcia, nie wliczany do zajętości J:); dawny magazyn J: opisany jako kopia źródłowa.
- `src/imagegen/runner.py` `unload_ollama()` → zwalnia tylko modele VClipMk; `error_classifier` — podpowiedź o wspólnym serwerze; P1 (`src/llm/director.py`) — używa wspólnego serwera (model P1 bez zmian: Qwen3.5 9B).
- Dokumentacja: `AGENTS.md` (nowa zasada Ollama i zatwierdzony wyjątek H:), `README.md`, `.github/copilot-instructions.md`.

## 3. Przeniesienie modeli VClipMk do wspólnego magazynu (wymóg 9) — **nie wykonano**

`scripts/ollama_shared_store.py` porównuje magazyny bez zapisu poza J:. Wynik dla `qwen3.5:9b-q4_K_M`:

- 7 blobów, z czego **3 już są** w `H:\Dysk512\Ollama\Models\blobs` (małe pliki szablonu/licencji/parametrów); do skopiowania **4 bloby, 6,55 GB** (wagi 5,63 GB + projektor wizji 0,92 GB + config) i manifesty (`manifests\registry.ollama.ai\library\qwen3.5\9b-q4_K_M`, `manifests-v2\ollama.com\…`) oraz `metadata`;
- J: i `H:\Dysk512` to różne woluminy — „przeniesienie” oznacza kopię (bez pobierania z sieci), nie natychmiastowe przesunięcie; miejsce wystarcza;
- **przeniesienie jest możliwe bez ponownego pobierania**: Ollama adresuje bloby przez SHA-256, a manifest jest odczytywany przy `/api/tags`.

Zgodnie z uzupełnieniem („Nie kopiuj ani nie przenoś ponownie modeli”) nic nie skopiowano i nic nie usunięto. Jeśli zechcesz udostępnić Qwen3.5 9B na wspólnym serwerze, służy do tego jawne polecenie (kopiuje tylko brakujące bloby z weryfikacją SHA-256, manifest na końcu, nie nadpisuje, **nie usuwa oryginałów** z J:):

```powershell
J:\VClipMk\.venv310\Scripts\python.exe J:\VClipMk\scripts\ollama_shared_store.py --execute --model qwen3.5:9b-q4_K_M --confirm qwen3.5:9b-q4_K_M
```

Do tego czasu domyślny model reżysera jest oznaczony w GUI jako brakujący; projekt może używać innego modelu z listy (np. Qwen4 35B A3B). Dawny magazyn `J:\VClipMk\models\ollama` (6,55 GB) zostaje do decyzji użytkownika.

## 4. Testy

| Test | Wynik |
|---|---|
| `tests/test_1_0_18_ollama_shared.py` (adres/konfiguracja, brak wymuszania `OLLAMA_MODELS`, lista wyboru, brak startu/stopu/pobierania, komunikat braku modelu, zwalnianie tylko modeli VClipMk, zapis wyboru w projekcie i po ponownym otwarciu, strażnik: wyjątek tylko w wątku i bloku, odmowa dla C: i katalogu głównego, testy na żywo `/api/tags`, `/api/show` Qwen4) | **15/15 OK** |
| Wszystkie moduły `tests/` | **70 OK** (2 pominięte, jak wcześniej) |
| `scripts/test_director_units.py` | **34/34 PASS** |
| `python -m src.pathcheck --check` | OK, 31 zmiennych na J:, strażnik `enforce` |
| Na żywo (`evidence/live_smoke.json`): reżyser na Qwen4 35B A3B IQ2_M przez wspólny serwer, JSON Schema, `think=false` | poprawny JSON, 33 tok, **56 tok/s**, 16,1 s z ładowaniem |
| Na żywo: anulowanie generowania | przerwane po 4,2 s; serwer dalej odpowiada (0.40.21); **PID-y procesów Ollama bez zmian** |
| Na żywo: zwolnienie modelu | `/api/ps` puste po `unload`; serwer nie zamknięty |
| GUI offscreen (`evidence/gui_check.json`) | lista 9 pozycji (domyślny „BRAK”, Qwen4 35B A3B, 7 innych), wybór Qwen4 zapisany w `state.json` i odtworzony po ponownym otwarciu, zapis adresu działa (konfiguracja przywrócona po teście) |

Monitor zapisów C: (`scripts/monitor_c_writes.py`) nie był uruchamiany: 1.0.18 nie dodaje komponentu natywnego — przeciwnie, VClipMk przestał uruchamiać `ollama.exe`. Zapisy wspólnej aplikacji Ollama (jej logi/klucze w profilu użytkownika) należą do globalnej instalacji użytkownika, a nie do VClipMk.

## 5. Uwagi i rzeczy otwarte

- **Domyślny Qwen3.5 9B nie jest dostępny na wspólnym serwerze** — wymaga decyzji: skopiować (polecenie z p. 3) albo pobrać samodzielnie (`ollama pull qwen3.5:9b-q4_K_M`). P1 (polski opis muzyki) używa tego modelu na stałe i do tego czasu zgłosi jego brak.
- Qwen4 35B A3B IQ2_M (36,7 GB) nie mieści się w 16 GB VRAM RTX 5070 Ti — Ollama część warstw liczy na CPU (wynik 56 tok/s w teście jest dobry dzięki architekturze MoE A3B). Przed obrazami/wideo VClipMk zwalnia go z VRAM.
- Dawny serwer VClipMk na :11435 (PID 45392) nadal działa — można go zakończyć ręcznie; VClipMk 1.0.18 tylko zwalnia jego modele z VRAM przed generowaniem obrazów i wideo.
- Zmiana modelu reżysera nie unieważnia automatycznie gotowych etapów P3 (cache wywołań jest kluczowany modelem — nowe wywołania pójdą do nowego modelu przy regeneracji).
