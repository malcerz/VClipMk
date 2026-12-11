# Raport VClipMk 1.0.15 – LTX-2.5 Audio-to-Video jako silnik Lip-Sync

Data: 2026-12-11 · dane wyłącznie na `J:\VClipMk\` · **nie instalowano modeli, nie wykonywano generacji GPU, benchmarków ani pełnego teledysku.**

## 1. Co się zmieniło

- **Silnik domyślny:** LTX-2.5 A2V (`ltx25_int8`, dwustopniowo, 24 fps, `8n+1` klatek, `--reserve-vram 3.0`, izolowany wokal Demucs z cache, dźwięk modelu odrzucany). Kod: `src/lipsync/a2v.py`.
- **MuseTalk** to „eksperymentalny”, uruchamiany tylko po wybraniu i kliknięciu. Zapisane w starszych projektach `musetalk` (dawny domyślny) oznacza teraz A2V. LatentSync nie jest częścią aplikacji (został tylko skrypt instalacyjny).
- **Pipeline:** śpiewające ujęcie powstaje od razu z obrazu startowego i wokalu. Fabuła i instrumentaliści bez zmian (LTX / bank). Brak obrazu startowego, wokalu w cache lub VRAM kończy się konkretnym błędem, bez silnika zastępczego.
- **Rozdzielczość:** 720p, gdy profil o to prosi i jest ≥13 GiB wolnego VRAM (karta ≥15 GiB); inaczej 480p z komunikatem; poniżej 9 GiB wolnych błąd. Progi są przyjęte z jednego pomiaru, nie z benchmarku.
- **Kolejka:** jeden ComfyUI na kolejkę; gdy są w niej ujęcia A2V, zwykłe klipy LTX dostają te same flagi.
- **Bank:** zespół ma obrazy startowe A2V (wokalista/wokalistka, koncert/studio, zbliżenie/półzbliżenie, 16:9/9:16, import także z Google Flow), w oknie „Edytuj zespół”. Klipy wideo z banku nie zastępują ujęć śpiewanych. Obrazy jednego zespołu nie trafiają do drugiego.
- **GUI:** „Synchronizacja ust: LTX-2.5 A2V” domyślnie w nowych projektach; etykiety „BANK — Google Flow”, „AI — LTX”, „AI — LTX A2V Lip-Sync”. „Ponów Lip-Sync” regeneruje tylko wybrany klip.
- **Starsze projekty:** „Przelicz ujęcia Lip-Sync” (po potwierdzeniu) oznacza niezweryfikowane wyniki MuseTalk (`src/lipsync/migrate.py`) i generuje tylko ujęcia śpiewane bez ważnego A2V. Nic nie dzieje się bez tej akcji.
- Dołączona poprawka z testu porównawczego: zespół projektu nie wypełnia ujęć obok materiału zespołu z banku bez składu.

## 2. Weryfikacja

| Test | Wynik |
|---|---|
| `python -m unittest discover -s tests` | 44 OK, 1 pominięty |
| `1_0_15_evidence/e2e_a2v.py` (kopia projektu, `B_LTX25_A2V.mp4` zamiast generacji) | rejestracja, akceptacja, eksport 14,75–19,75 s: wejście renderera zgodne, prędkość 1,0, dźwięk = oryginalny utwór (korelacja 1,0) |
| Graf ComfyUI wobec grafu testu B | identyczny skrót szablonu (`2c66d8f4715997e1`); różnią się rozmiar (720p), tekst, seed i pliki |
| Kolejka: 1 zwykły + 2 A2V | jeden start ComfyUI, `--reserve-vram 3.0` |
| Przeliczenie projektu | tylko brakujące ujęcia A2V, żadna wersja nie zginęła |
| `1_0_15_evidence/gui_check.py` (offscreen) | domyślny silnik, propagacja udziału/wokalu/izolacji do Orchestratora i Reżysera, etykiety, okno banku |

Zaktualizowano dwa testy, które sprawdzały dawny domyślny MuseTalk.

## 3. Czego nie sprawdzono

- **Żadnej nowej generacji A2V na GPU.** W szczególności 720p, 16:9, ujęć dłuższych niż 5 s i nowego promptu (dodano wymóg powściągliwej mimiki, więc wynik może różnić się od testu B). Zaakceptowany test B był w 480p (448×832).
- Przeliczenie projektu testowano bez ponownego uruchomienia etapów LLM Reżysera (atrapa).
- Pełny tryb automatyczny na prawdziwym ComfyUI; testowano tę samą kolejkę P5 z atrapą serwera.
- Monitora C: nie uruchamiano (brak nowych komponentów); w `write_guard.log` brak nowych wpisów.

## 4. Ograniczenia

- Zespół banku bez składu przy dużym udziale banku: ujęcia śpiewane są zablokowane, dopóki nie zaimportujesz mu obrazów startowych A2V lub referencji wokalisty (dotyczy m.in. projektu testowego).
- Automatyczny zapis obrazów startowych do banku działa po ręcznej akceptacji storyboardu i tylko, gdy zespół projektu pochodzi z banku. W innych przypadkach – import ręczny.
- Przydatność istniejącej klatki do A2V sprawdzana jest tylko po formacie; usta i mikrofon oceniasz sam (odrzuć klatkę, aby powstała nowa).
