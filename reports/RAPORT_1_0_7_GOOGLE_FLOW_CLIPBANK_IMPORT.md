# VClipMk 1.0.7 — Import Google Flow (Veo) i zarządzanie Bankiem klipów

Data: 2026-12-09 · wersja `1.0.7` · gałąź `main`.

**Status: PASS** — zweryfikowano również na **4 rzeczywistych klipach Veo 3.1 - Lite** i rzeczywistym manifeście JSON z narzędzia „Band Clip Bank Generator” w `J:\VClipMk\ClipBank\Incoming\GoogleFlow\`.

Ograniczenia testów:
- Nie generowano nowych filmów AI.
- Nie instalowano modeli i nie wykonywano benchmarków.
- Nie automatyzowano nieudokumentowanego API Google ani nie odczytywano ciasteczek sesji.

## 1. Zrealizowane zmiany

### 1.1 Importer Google Flow / ZIP / Takeout / katalogów (`src/clipbank/importer.py`)
- Obsługa pojedynczych i wielu plików wideo (MP4/MOV/MKV/WEBM), całych katalogów, przeciągania plików na okno banku (drag-and-drop), manifestów JSON (elastyczny parser tolerujący różne nazwy pól i zagnieżdżenia + ręczne nadpisywanie metadanych), archiwów ZIP oraz Google Takeout (`Takeout/Flow/...` z plikami sidecar `.mp4.json` / `.json`).
- Rzeczywiste parametry wideo (`width`, `height`, orientacja `16:9` / `9:16`, `fps`, `duration`, `codec`, obecność audio) odczytywane przez `ffprobe` bez automatycznego kadrowania ani skalowania.
- Wykrywanie duplikatów po SHA-256 oryginalnego pliku.
- Każdy zaimportowany klip trafia ze statusem `pending` (`accepted=False`) i wymaga ręcznej akceptacji użytkownika — deklaracja braku śpiewu w prompcie nie akceptuje klipu automatycznie.

### 1.2 Obsługa audio (stream copy bez rekompresji) (`src/clipbank/store.py`)
- Jeżeli importowany plik (np. z Veo / Google Flow) zawiera ścieżkę dźwiękową, oryginał pozostaje nienaruszony w `ClipBank/originals/<format>/<band_id>/`, a wersja robocza w `ClipBank/clips/<format>/<band_id>/` powstaje przez `ffmpeg -map 0:v:0 -c:v copy -an -movflags +faststart` (bez rekompresji wideo).
- Projekty linkują wyłącznie wersję bez audio; finalny teledysk zawsze korzysta z oryginalnego utworu użytkownika.
- Migracja schematu SQLite (`ALTER TABLE`) bez utraty danych 1.0.6: kolumny `codec`, `origin` (`Veo`/`Omni`/`LTX`/`Wan`/`import`), `status` (`pending`/`accepted`/`rejected`), `has_original_audio`, `original_relpath`, `silent_relpath`, `external_id`, `musician_refs_json`.

### 1.3 Zarządzanie Bankiem klipów i katalog `Incoming/` (`src/gui/clipbank_tab.py`, `src/gui/production_view.py`)
- Rozbudowano zakładkę **„Bank klipów”** o galerię zespołów, podgląd wideo, filtry (zespół, gatunek, format, miejsce, instrument, status, pochodzenie, szukanie), akceptację i odrzucanie całych zaznaczonych grup (`bulk_set_status`), edycję metadanych, licznik wykorzystania, pochodzenie (`Veo`/`Omni`/`LTX`/`Wan`/`import`) oraz rozmiar biblioteki na dysku.
- Dodano dostęp do Banku klipów bezpośrednio z prostego interfejsu (`ProductionView` → „Otwórz Bank klipów”).
- Utworzono katalog `J:\VClipMk\ClipBank\Incoming\` z wykrywaniem nowych plików przy starcie i opcjonalnym monitorowaniem okresowym (`Monitoruj Incoming/`). Pliki w trakcie pobierania (`.crdownload`, `.part`, `.tmp`, puste) są pomijane; pliki źródłowe nigdy nie są usuwane.

### 1.4 Eksport pakietu produkcyjnego dla Google Flow (`src/clipbank/flow_pack.py`)
- Eksport definicji zespołu wraz z referencjami (portrety/sylwetki muzyków, scena koncertowa, studio), `instruments.json`, `manifest.json`, archiwum ZIP oraz osobnymi zestawami różnorodnych promptów instrumentalnych dla `16:9` i `9:16` (`prompts_16x9.{json,txt}`, `prompts_9x16.{json,txt}`).
- Wszystkie prompty jawnie wykluczają śpiewanie, mówienie i ruch ust imitujący wokal (`no singing, no speaking, no lip movement`).

### 1.5 Domyślny analizator dla szybkiego profilu (`src/gui/production_view.py`, `src/production/orchestrator.py`)
- W prostym interfejsie wybór szybkiego profilu (`fast`/`preview`) domyślnie ustawia `ACE-Step — szybka analiza`; `Music Flamingo — szczegółowa analiza` oraz `Automatyczny` pozostają do wyboru. Beat This!, Librosa, SongFormer oraz synchronizacja tekstu pozostały bez zmian.

## 2. Wyniki testów

| Test | Wynik |
|---|---|
| `scripts/test_1_0_7_units.py` | **5/5 PASS** (usuwanie audio stream copy z zachowaniem oryginału, duplikaty SHA-256, import grupowy manifest/ZIP/Takeout, wymóg akceptacji `pending`, filtry/edycja/akceptacja grupowa/odrzucanie, separacja 16:9 i 9:16, hardlink w 2. projekcie, `Incoming/` z pomijaniem `.crdownload`/pustych bez usuwania źródeł, eksport pakietu Google Flow 16:9 i 9:16, GUI smoke + domyślny ACE-Step dla szybkiego profilu) |
| Regresja `scripts/test_1_0_6_units.py` | **8/8 PASS** |
| Zgodność z rzeczywistym manifestem Google Flow | **PASS (ZWERYFIKOWANA)** na `band_clip_bank_2026-12-09.json` + 4 plikach MP4 (`Veo 3.1 - Lite`, `1280×720`, `24 fps`, `7,917 s`, `h264` + `aac`): zaimportowano 4/4 jako `pending` (`accepted=False`), 2× `concert` + 2× `studio`, usunięto audio przez stream copy (`work_audio=False`, oryginały z AAC zachowane w `originals/`), ponowne skanowanie wykryło 4/4 duplikatów SHA-256, pliki źródłowe w `Incoming/GoogleFlow/` nietknięte |
| Poprawki wynikające z rzeczywistego manifestu | Dodano obsługę pól camelCase (`uniqueName`, `bandName`, `shotType`, `shotLabel`, `modelDisplayName`, `mediaId`, `referenceMediaIds`, `exportedAt`), odczyt `stream_duration` z `ffprobe` (`7,917 s`) oraz priorytet jawnego `location` (`concert_stage`/`recording_studio`) nad tekstem promptu (reguła ciągłości wspominała oba miejsca) |
| Monitor zapisów na `C:` (`monitor_c_writes.py`) | **0 naruszeń strażnika** (`guard: 0 lines`), 0 zapisów VClipMk na `C:` |

## 3. Pliki

- **Nowe:** `src/clipbank/importer.py`, `src/clipbank/flow_pack.py`, `scripts/test_1_0_7_units.py`, `reports/RAPORT_1_0_7_GOOGLE_FLOW_CLIPBANK_IMPORT.md`.
- **Zmienione:** `src/__init__.py`, `src/paths.py`, `src/clipbank/__init__.py`, `src/clipbank/store.py`, `src/gui/clipbank_tab.py`, `src/gui/production_view.py`, `src/gui/app.py`, `src/production/orchestrator.py`, `README.md`.
