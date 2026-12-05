# VClipMk 0.1.1

Lokalna aplikacja desktopowa do analizy muzyki. P1 obejmuje DSP i opcjonalne silniki Beat This!, SongFormer i NVIDIA Music Flamingo 2601. Nie generuje scenariusza ani wideo.

## Uruchomienie

1. Uruchom `setup.ps1` w PowerShell. Projekt tworzy `.venv310` na J: z systemowego Python 3.10.11. Wymaga FFmpeg w PATH.
2. Uruchom `VClipMk.bat`.

Wybierz plik MP3/WAV/FLAC/M4A/OGG, tryb analizy, kliknij Analizuj. Eksporty trafiają do sąsiedniego folderu `<nazwa>_analysis`.

SongFormer wymaga WSL2 z Ubuntu. Jednorazowo uruchom w PowerShell: `wsl -d Ubuntu -- bash /mnt/j/VClipMk/scripts/setup_songformer_wsl.sh`. Pobranie wag nastąpi przy pierwszej inferencji.

## Tryby

- Szybka: Beat This! i Librosa.
- Pełna: wszystkie cztery silniki, sekwencyjnie; niedostępny silnik jest oznaczony jako unavailable, pozostałe wyniki są zachowane.
- Własna: wybór silników.

Cache Hugging Face/Torch i pliki tymczasowe kierowane są do katalogu projektu. NVIDIA Music Flamingo jest licencjonowany wyłącznie do użytku niekomercyjnego. Przed zastosowaniem komercyjnym sprawdź licencje każdego modelu i danych.

## Ograniczenia P1

SongFormer opublikowano z workflow zweryfikowanym na Ubuntu; natywna instalacja Windows wymaga walidacji. Music Flamingo ma 8B parametrów; aplikacja używa 4-bitowego NF4 przez bitsandbytes na Windows/Blackwell, z 8-bitowym wyborem i fallbackiem po OOM. Wynik językowy jest przechowywany surowo po angielsku oraz w osobnych polskich i angielskich polach, jeśli model dostarczy poprawny JSON. Nie przedstawiaj integracji jako działającej, dopóki rzeczywista inferencja nie przejdzie testu.

## Testy techniczne

` .venv310\Scripts\python.exe scripts\run_technical_checks.py ` wykonuje CUDA, bitsandbytes 4/8-bit, FFmpeg/Librosa, eksporty, GUI i syntetyczne metronomy dla Beat This! Wynik zapisywany jest w `reports/TECHNICAL_CHECKS.json`.
