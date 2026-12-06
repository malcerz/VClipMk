# VClipMk 0.2.0

Lokalna aplikacja desktopowa do analizy muzyki pod kątem montażu teledysku. P1 (analiza muzyki): DSP (Librosa), Beat This!, SongFormer (WSL2), NVIDIA Music Flamingo 2601 (opis całego utworu i szczegółowa analiza segmentów), weryfikacja rytmu, kandydaci cięć, Qwen3.5 9B (polskie tłumaczenie i osobne sugestie wizualne) oraz ograniczenia produkcyjne dla przyszłego modułu scenariusza. P2 (0.2.0): synchronizacja tekstu piosenki z nagraniem (Demucs, faster-whisper + WhisperX, stable-ts). Nie generuje scenariusza, obrazów ani wideo.

## Uruchomienie

1. Uruchom `setup.ps1` w PowerShell. Projekt tworzy `.venv310` na J: z systemowego Python 3.10.11. Wymaga FFmpeg w PATH.
2. Uruchom `VClipMk.bat`.

Wybierz plik MP3/WAV/FLAC/M4A/OGG, tryb analizy, kliknij Analizuj. Eksporty trafiają do sąsiedniego folderu `<nazwa>_analysis` (`analysis.json`, `analysis.md`, `benchmark.json`, `beats.csv`, `sections.csv`, `cut_candidates.csv`).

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
- Wyniki: `<nazwa>_analysis/lyrics/lyrics_alignment.{json,lrc,srt,csv}`; czasy w sekundach od początku oryginalnego audio. Oryginalny plik audio nie jest modyfikowany.
- Cache `cache/lyrics/<sha>/`: separacja (model), transkrypcja (źródło, precyzja, język), wyrównanie (hash tekstu). Zmiana tekstu nie powtarza separacji ani transkrypcji; korekta linii nie przelicza utworu.

## Architektura

- Modele GPU (Beat This!, Music Flamingo) działają w osobnych procesach (`src/workers/model_jobs.py`); po zakończeniu NVML sprawdza, czy proces zwolnił VRAM. Anulowanie przerywa trwającą inferencję (plik anulowania, potem zabicie drzewa procesów).
- SongFormer działa w WSL2; anulowanie zabija proces Linux po PID i weryfikuje jego zakończenie.
- Music Flamingo ładowany jest raz na przebieg; segmenty krótsze niż 10 s dostają kontekst czasowy, a użyty zakres audio jest zapisywany. Do modelu nie trafia artysta ani tytuł.
- Qwen działa dopiero po zakończeniu Music Flamingo i zwolnieniu GPU. Nie zmienia BPM, beatów ani granic; sugestie twórcze są zapisywane osobno (`creative_suggestions`) od wyników analizy.
- Podczas analizy system nie przechodzi w uśpienie z bezczynności (`SetThreadExecutionState`; ustawienia systemu bez zmian).
- Cache: `cache/analysis/<sha>/`, osobno dla każdego silnika i każdego segmentu, więc ponowna analiza jednego segmentu nie powtarza całego utworu.
- Modele P2 (Demucs, faster-whisper, WhisperX, stable-ts) działają sekwencyjnie w procesach roboczych środowiska `environments/lyrics` (`src/workers/lyrics_jobs.py`) z tym samym protokołem, anulowaniem i kontrolą zwolnienia VRAM co P1; podczas synchronizacji system nie usypia się.
- `analysis.json` (schemat 1.2.0) zawiera `production_constraints`: długość klipu generowanego 4–6 s oddzielnie od długości ujęć w montażu (spokojny 3–8 s, standardowy 2–5 s, dynamiczny 1–3 s), cięcia < 1 s tylko jako akcenty, beaty jako kandydaci (nie wymagania), brak automatycznej rekomendacji stroboskopu; oryginalne sugestie Qwen pozostają bez zmian, a konflikty są oznaczane.

Cache Hugging Face/Torch, modele Ollama i pliki tymczasowe są w katalogu projektu na J:. NVIDIA Music Flamingo jest licencjonowany wyłącznie do użytku niekomercyjnego. Przed zastosowaniem komercyjnym sprawdź licencje każdego modelu i danych.

## Skrypty

- `scripts/run_pipeline.py <audio> --out <folder> [--detailed] [--qwen] [--cold] [--segments S03 S05]` – analiza bez GUI.
- `scripts/run_p1_2_validation.py <audio> --out <folder>` – anulowanie w trakcie inferencji (Music Flamingo, SongFormer/WSL2, Qwen) i precyzje NF4/INT8/BF16.
- `scripts/run_gui_checks.py <audio> --out <folder>` – test GUI offscreen ze zrzutami ekranu.
- `scripts/test_metronome_sync.py <audio> <analysis.json> --out <folder> [--no-playback]` – dokładność położenia kliknięć w PCM i pomiar odtwarzania przez WASAPI loopback.
- `scripts/run_lyrics.py <audio> <tekst.txt> --mode auto|A|B|compare --source auto|mix|vocals [--analysis analysis.json]` – synchronizacja tekstu bez GUI.
- `scripts/benchmark_lyrics_jamendo.py` – benchmark P2 na JamendoLyrics (adnotacje MIT, utwory CC; pobierz do `datasets/jamendolyrics`).
- `scripts/test_lyrics_units.py` – testy jednostkowe P2 (bez GPU); `scripts/run_lyrics_gui_checks.py` – test zakładki „Tekst piosenki” offscreen.
- `scripts/run_technical_checks.py` – CUDA, bitsandbytes, FFmpeg/Librosa, eksporty, GUI, syntetyczne metronomy (`reports/TECHNICAL_CHECKS.json`).

## Ograniczenia

Teksty Music Flamingo (8B) bywają nieprecyzyjne (np. tonacja, metrum, etykiety gatunków); są oznaczane jako opis modelu, nie pomiar. Ocena subiektywna wymaga odsłuchu przez człowieka. Szczegóły: `reports/RAPORT_P1_2_MUSIC_ANALYZER_FINAL.md`, `reports/RAPORT_P2_LYRICS_ALIGNMENT.md`.
