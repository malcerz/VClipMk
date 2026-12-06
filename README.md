# VClipMk 0.1.2

Lokalna aplikacja desktopowa do analizy muzyki pod kątem montażu teledysku. Wersja 0.1.2 (P1.2) obejmuje: DSP (Librosa), Beat This!, SongFormer (WSL2), NVIDIA Music Flamingo 2601 (opis całego utworu i szczegółowa analiza segmentów), weryfikację rytmu, kandydatów cięć oraz Qwen3.5 9B (polskie tłumaczenie i osobne sugestie wizualne). Nie generuje scenariusza, obrazów ani wideo.

## Uruchomienie

1. Uruchom `setup.ps1` w PowerShell. Projekt tworzy `.venv310` na J: z systemowego Python 3.10.11. Wymaga FFmpeg w PATH.
2. Uruchom `VClipMk.bat`.

Wybierz plik MP3/WAV/FLAC/M4A/OGG, tryb analizy, kliknij Analizuj. Eksporty trafiają do sąsiedniego folderu `<nazwa>_analysis` (`analysis.json`, `analysis.md`, `benchmark.json`, `beats.csv`, `sections.csv`, `cut_candidates.csv`).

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

## Architektura

- Modele GPU (Beat This!, Music Flamingo) działają w osobnych procesach (`src/workers/model_jobs.py`); po zakończeniu NVML sprawdza, czy proces zwolnił VRAM. Anulowanie przerywa trwającą inferencję (plik anulowania, potem zabicie drzewa procesów).
- SongFormer działa w WSL2; anulowanie zabija proces Linux po PID i weryfikuje jego zakończenie.
- Music Flamingo ładowany jest raz na przebieg; segmenty krótsze niż 10 s dostają kontekst czasowy, a użyty zakres audio jest zapisywany. Do modelu nie trafia artysta ani tytuł.
- Qwen działa dopiero po zakończeniu Music Flamingo i zwolnieniu GPU. Nie zmienia BPM, beatów ani granic; sugestie twórcze są zapisywane osobno (`creative_suggestions`) od wyników analizy.
- Podczas analizy system nie przechodzi w uśpienie z bezczynności (`SetThreadExecutionState`; ustawienia systemu bez zmian).
- Cache: `cache/analysis/<sha>/`, osobno dla każdego silnika i każdego segmentu, więc ponowna analiza jednego segmentu nie powtarza całego utworu.

Cache Hugging Face/Torch, modele Ollama i pliki tymczasowe są w katalogu projektu na J:. NVIDIA Music Flamingo jest licencjonowany wyłącznie do użytku niekomercyjnego. Przed zastosowaniem komercyjnym sprawdź licencje każdego modelu i danych.

## Skrypty

- `scripts/run_pipeline.py <audio> --out <folder> [--detailed] [--qwen] [--cold] [--segments S03 S05]` – analiza bez GUI.
- `scripts/run_p1_2_validation.py <audio> --out <folder>` – anulowanie w trakcie inferencji (Music Flamingo, SongFormer/WSL2, Qwen) i precyzje NF4/INT8/BF16.
- `scripts/run_gui_checks.py <audio> --out <folder>` – test GUI offscreen ze zrzutami ekranu.
- `scripts/test_metronome_sync.py <audio> <analysis.json> --out <folder> [--no-playback]` – dokładność położenia kliknięć w PCM i pomiar odtwarzania przez WASAPI loopback.
- `scripts/run_technical_checks.py` – CUDA, bitsandbytes, FFmpeg/Librosa, eksporty, GUI, syntetyczne metronomy (`reports/TECHNICAL_CHECKS.json`).

## Ograniczenia

Teksty Music Flamingo (8B) bywają nieprecyzyjne (np. tonacja, metrum, etykiety gatunków); są oznaczane jako opis modelu, nie pomiar. Ocena subiektywna wymaga odsłuchu przez człowieka. Szczegóły: `reports/RAPORT_P1_2_MUSIC_ANALYZER_FINAL.md`.
