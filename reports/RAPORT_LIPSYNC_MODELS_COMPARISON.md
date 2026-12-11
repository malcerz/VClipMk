# Raport VClipMk – porównanie trzech metod Lip-Sync

Data: 2026-12-11 · RTX 5070 Ti 16 GB · wszystkie dane na `J:\VClipMk\`
Fragment: **CLIP_003, 14,75–19,75 s** (5,0 s), wokalistka `CHAR_81`, projekt testowy `…_20261211_1008_T1014`.
**Żaden nowy model nie został włączony do produkcji.** Nie generowano pełnego teledysku i nie powtarzano P1/P2.

## 1. Werdykt (do potwierdzenia przez użytkownika)

| | Metoda | Ocena |
|---|---|---|
| **B** | LTX-2.5 Audio-to-Video | **Najlepsza synchronizacja i widoczność śpiewu.** Wady: przerysowana mimika, inne ujęcie niż w bazie. |
| **C** | LatentSync 1.5 | Zachowuje bazowy kadr i nie maluje po mikrofonie. Synchronizacja wyraźnie lepsza niż A, ale ruch ust mały i miękki. |
| **A** | MuseTalk 1.5 | **Nie nadaje się** na tym materiale: brak związku z wokalem, usta namalowane na mikrofonie. |

Ocena pochodzi z pomiarów i oglądu klatek. **Odsłuchu z oglądaniem w czasie rzeczywistym nie wykonano** – to należy do użytkownika.

## 2. Pliki do obejrzenia (lokalne, prywatne)

Folder `J:\VClipMk\projects\lipsync_compare_CLIP_003\`:

- `A_MuseTalk15.mp4`, `B_LTX25_A2V.mp4`, `C_LatentSync15.mp4` – 448×832, po 5,000 s, z **identyczną ścieżką oryginalnej muzyki** (MD5 zdekodowanego audio zgodne);
- `ABC_side_by_side_zoom.mp4` – baza LTX (odniesienie), A, B, C obok siebie, pod każdym zbliżenie twarzy;
- `sheet_faces_1.jpg`, `sheet_faces_2.jpg` – twarze co 0,2 s.

A i B mają 24 fps, C ma 25 fps (natywne dla LatentSync).

## 3. Warunki testu

- **A** – istniejący wynik `CLIP_003_v003` (1.0.14, kompozyt `mouth`).
- **B** – LTX-2.5 distilled INT8, dwustopniowy, 121 klatek, seed bazy; audio: izolowany wokal Demucs. Nowa klatka startowa: zbliżenie z **zaakceptowanej** referencji `CHAR_81_master_v001` (Qwen-Image-Edit 2511), mikrofon poniżej brody, usta odsłonięte.
- **C** – LatentSync 1.5 na bazie `CLIP_003_v001`: `stage2.yaml` (256 px), 20 kroków, guidance 1,5, DeepCache, seed 1247; ten sam wokal.

B ma celowo inny kadr (większa twarz) niż A i C. Część jego przewagi może wynikać z kadru, a nie tylko z modelu; nie testowano B na kadrze bazowym.

## 4. Synchronizacja z wokalem

| Pomiar | baza LTX | A | B | C |
|---|---|---|---|---|
| SyncNet confidence (wyżej = lepiej) | 1,38 | 1,39 | **5,79** | 3,95 |
| SyncNet min. distance (niżej = lepiej) | 11,19 | 10,47 | 8,58 | **8,47** |
| SyncNet przesunięcie A/V [klatki 25 fps] | −15 (bez znaczenia) | 0 | −1 | 0 |
| Korelacja otwarcia ust z obwiednią wokalu | **0,31** | −0,03 | 0,28 | 0,26 |
| Usta otwarte podczas wokalu | 82% | 50% | **87%** | 67% |
| Pole otwarcia ust podczas wokalu | 0,0100 | 0,0030 | **0,0169** | 0,0044 |
| Pole otwarcia w przerwach (niżej = lepiej) | 0,0003 | 0,0025 | 0,0104 | **0,0000** |

Zastrzeżenia:
- SyncNet trenowano na mowie, nie na śpiewie. LatentSync uczono z nadzorem SyncNet, więc wynik C może być zawyżony.
- Przerw wokalnych jest tylko 17 klatek.
- Baza LTX ma dobrą korelację geometrii, ale w SyncNet wypada jak losowa: „śpiewa”, lecz nie te głoski.

## 5. Jakość obrazu i tożsamość

| | A | B | C | baza |
|---|---|---|---|---|
| Podobieństwo twarzy do referencji (średnie / min.) | 0,62 / 0,44 | **0,79 / 0,67** | 0,69 / 0,55 | 0,68 / 0,51 |
| Mediana twarzy [px] | 102 | 275 | 101 | 110 |

Podobieństwo B jest częściowo wyższe dzięki większej twarzy.

- **Baza LTX (dotyczy A i C):** około 16,2–16,7 s mikrofon unosi się i zasłania usta. Żadna metoda działająca na bazie tego nie naprawi.
- **A:** w tym miejscu **maluje wargi na mikrofonie** (ok. 16,45–16,65 s). W pozostałych klatkach usta są małe, ściągnięte.
- **B:** mikrofon nieruchomy i nie zasłania ust, wyraźne różne układy ust. Mimika przesadzona (grymasy, długo zmrużone lub zamknięte oczy), w przerwach usta nie zawsze się domykają. Mocniejszy kontrast, brak ziarna i mgiełki bazy, mikrofon na statywie zamiast w dłoni.
- **C:** kadr, gesty i mikrofon z bazy, bez warg na mikrofonie. Dolna część twarzy miększa (kadr 256 px), ruch ust umiarkowany.

## 6. Czas i VRAM

Zimny start (osobny proces, ładowanie modeli w cenie). VRAM = szczyt całego GPU z NVML; przed testem zajęte było ok. 1,8–2,1 GB przez inne programy.

| | A | B | C |
|---|---|---|---|
| Czas całkowity | 67,5 s | **61,1 s** (start serwera 12,3 s) | 48,3 s (ładowanie 21,1 s, potok 23,1 s) |
| Dodatkowo potrzebne | baza LTX (30,7 s wg zapisu projektu) | klatka startowa (ok. 46–50 s za obraz) | baza LTX (30,7 s) |
| Szczyt VRAM | 9,05 GiB (+7,3) | **15,65 GiB (+13,5)** | 8,54 GiB (+6,8) |
| Szczyt alokacji PyTorch | 4,95 GiB | – | 5,28 GiB |

B nie wymaga osobnej bazy. Mieści się w 16 GB tylko z `reserve_3gb`, praktycznie bez zapasu.
A zmierzono ponownie (bez cache śledzenia); do porównania wizualnego użyto istniejącego wyniku.

## 7. LatentSync 1.5 – licencja i zgodność

Instalacja: `scripts/setup_latentsync.ps1` → `environments\latentsync`, `engines\LatentSync`, `models\latentsync` (ok. 5,5 GB z wagami oceny).

| Składnik | Licencja | Uwaga |
|---|---|---|
| Kod `bytedance/LatentSync` | Apache-2.0 | |
| Wagi `ByteDance/LatentSync-1.5` | OpenRAIL++ | komercyjnie z ograniczeniami użycia |
| **InsightFace `buffalo_l`** (detekcja i landmarki) | **tylko badania niekomercyjne** | **blokuje użycie komercyjne** bez wymiany detektora lub osobnej licencji |
| Whisper-tiny, SD-VAE-ft-mse | MIT | VAE współdzielony z MuseTalk |
| SyncNet, S3FD | tylko ocena w tym teście | nie są potrzebne do inferencji |

**Blackwell SM120: działa.** torch 2.14.1+cu130, Python 3.13, detektor na `CUDAExecutionProvider`. Kod repozytorium bez zmian.
Odstępstwa od `requirements.txt`: oficjalne torch 2.5.1/cu121 nie obsługuje SM120; użyto też `insightface` 1.0.1 (0.7.3 wymaga kompilatora C++), NumPy 2 i nowszego `onnxruntime-gpu`.

## 8. Migracja wyników MuseTalk z 1.0.13 (przygotowana, nie zastosowana)

`src/lipsync/migrate.py`. Kryterium: wersja MuseTalk bez oceny animacji ust i bez ręcznej decyzji.

- Przywraca klip bazowy, a wersję MuseTalk przenosi do przeglądu (`lipsync_review_pending`, `manual_review`, bez akceptacji).
- Nie usuwa plików, robi kopię indeksu, nie przełącza klipów zablokowanych, powtórne uruchomienie nic nie zmienia.

Raport próbny: po **9 wersji** w `…_20261211_1008` i w jego kopii `…_T1014`. `--apply` sprawdzono tylko na jednorazowej kopii. Po zastosowaniu te ujęcia czekają na decyzję i wstrzymują eksport.

```powershell
J:\VClipMk\.venv310\Scripts\python.exe -m src.lipsync.migrate --all
```

Dodanie `--apply` zapisuje zmiany. Polecenie uruchamia się z `J:\VClipMk`.

## 9. Bank klipów: bez mieszania wyglądu muzyków

1.0.14 przy zespole z banku bez składu generowało brakujące ujęcia zespołem projektu, także gdy na oś trafiały klipy z banku. W jednym filmie byliby dwaj różni wykonawcy.

Teraz (`src/clipbank/integrate.py`): **jeśli używany jest materiał takiego zespołu, zespół projektu nie wypełnia pozostałych ujęć.** Bez materiału z banku (udział 0% lub brak pasujących klipów) działa jak w 1.0.14.

Skutek dla MalcerzPostWave (macierz `lipsync_models_evidence/clipbank_matrix_no_mix.json`, bez LLM i generacji):

| Udział banku | Lip-Sync | z banku | generowane | zablokowane | udział na osi |
|---|---|---|---|---|---|
| 0% | wł./wył. | 0 | 30 | 0 | 0% |
| 50% i 100% | wył. | 30 | 0 | 0 | 100% |
| 50% i 100% | wł. (studio, koncert) | 21 | 0 | **9** | 80% |
| 50% i 100% | wł. (mieszane) | 20 | 0 | **10** | 80% |

**To kompromis do akceptacji:** limit 50% jest wtedy przekraczany, a ujęcia Lip-Sync blokowane, dopóki w banku nie będzie referencji zespołu lub baz `lipsync_base`.

Pozostałe poprawki 1.0.14 (autozapis banku, katalog projektu, montaż ujęć wokalnych, dosłowność scenariuszy) nie były zmieniane.

## 10. Testy i zapisy na dysku

- `python -m unittest discover -s tests`: **38 OK** (1 pominięty), w tym 2 testy migracji i 1 test zakazu mieszania.
- Monitor C: objął instalację, B, C i ocenę SyncNet: tylko szum systemowy i logi usługi Tailscale; w `write_guard.log` brak nowych wpisów.
- Poza monitorem: generacja klatki startowej, ponowny pomiar A, pomiar geometrii i składanie filmów (komponenty już używane w projekcie).
- Skrypt instalacyjny w końcowej postaci uruchomiono na istniejącym środowisku, nie od zera.
- Nic nie zatwierdzono w Git.

## 11. Rekomendacja i następny krok

Po obejrzeniu filmów:
1. **B jako kandydat główny** dla ujęć śpiewu. Przed integracją: stonować mimikę w prompcie i sprawdzić dłuższe oraz inne ujęcie (tu oceniono tylko jeden fragment i jeden seed).
2. **C jako ewentualna naprawa**, gdy trzeba zachować bazowy kadr – po rozstrzygnięciu licencji InsightFace.
3. **A wyłączyć** z domyślnej ścieżki.

Dowody i skrypty: `reports/lipsync_models_evidence/` (`metrics.json`, `run_ltx.py`, `run_latentsync.py`, `measure.py`, `eval_syncnet.py`, `eval_mouth.py`, `compose.py`).
