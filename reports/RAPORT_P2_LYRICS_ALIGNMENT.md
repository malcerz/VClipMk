# RAPORT P2 — Lyrics Alignment (VClipMk 0.2.0)

Data: 2026-12-06 · Sprzęt: Windows 11, RTX 5070 Ti 16 GB (Blackwell, sm_120) · Wszystko lokalnie, bez płatnych API.

## 1. Podsumowanie

| Obszar | Status |
|---|---|
| Import tekstu (schowek, TXT/LRC/SRT, edycja, znaczniki, powtórzenia, język) | PASS (37/37 testów jednostkowych) |
| Demucs htdemucs (vocals.wav + accompaniment.wav, pełna długość) | PASS (75 utworów, 0 błędów, długość = oryginał co do próbki) |
| Metoda A: faster-whisper Large V3 + WhisperX + DP | PASS |
| Metoda B: stable-ts (cały tekst i okna A) | PASS |
| Tryby Automatyczny / A / B / Porównanie, statusy, detekcje | PASS |
| Integracja z P1 (segmenty, beaty, ostrzeżenia rytmu) | PASS |
| GUI „Tekst piosenki” z prawdziwymi modelami | PASS (21/21) |
| Odsłuch: oryginał / wokal / instrumenty / metronom z zachowaniem pozycji, karaoke | PASS |
| lyrics_alignment.json + LRC/SRT/CSV/JSON | PASS |
| Proces roboczy na model, VRAM, anulowanie, cache, blokada uśpienia | PASS |
| Poprawki P1 przed P3 (ograniczenia produkcyjne) | PASS |
| Cel jakości (mediana < 250 ms, p95 < 500 ms) na wyraźnym wokalu | **PASS dla linii „zsynchronizowanych” w trybie automatycznym** (55,4% linii); dla wszystkich linii z czasem: **FAIL** (p95 1,67 s) |
| Dokładność czasów na polskich utworach | **NOT TESTED** — brak ręcznie zweryfikowanych czasów (patrz §7) |
| Regresja P1 | PASS (testy techniczne 9/9, pełny test GUI P1 20/20) |

**Rekomendowana metoda domyślna:** tryb **Automatyczny** ze źródłem **Automatyczne** (w praktyce wyizolowany wokal), Whisper **FP16**, Demucs **htdemucs**. Linia jest „zsynchronizowana” tylko wtedy, gdy obie metody (A i B w oknach A) wyrównały ją zgodnie (różnica startów ≤ 0,5 s); pozostałe linie z czasem są „niepewne” i wymagają odsłuchu. Na JamendoLyrics daje to 99,1% linii zsynchronizowanych z błędem startu ≤ 1 s, medianę 56 ms i p95 381 ms.

## 2. Stan wejściowy i środowisko

- Punkt startowy: commit `a7c4090` (P1.2 + blokada uśpienia), raport `reports/RAPORT_P1_2_MUSIC_ANALYZER_FINAL.md`.
- Konflikt zależności: WhisperX 3.8.6 wymaga torch 2.8, a P1 (`.venv310`) używa nowszego torch. Dlatego powstało osobne środowisko `environments/lyrics` (Python 3.10.11, torch 2.8.0+cu128, torchaudio 2.8.0, CTranslate2 4.9.2, faster-whisper 1.2.1, WhisperX 3.8.6, stable-ts 2.19.1 + openai-whisper 20250625, Demucs 4.1.0). Blackwell sm_120 działa z kołami cu128. Środowiska P1 nie zmieniano.
- Instalacja: `scripts/setup_lyrics_env.ps1`, lista: `requirements-lyrics.txt`.
- Modele i cache na J: — HF `cache/huggingface` (Whisper Large V3 CT2, wav2vec2), `models/whisper` (stable-ts), `cache/torch` (Demucs), `cache/lyrics/<sha>/` (separacja, transkrypcje, wyrównania).
- Licencje: faster-whisper/CTranslate2 MIT, Whisper MIT, WhisperX BSD-2-Clause, wav2vec2 (jonatasgrosman/…-polish, domyślne modele WhisperX) Apache-2.0, stable-ts MIT, Demucs MIT. Brak konfliktu dla użytku lokalnego.

## 3. Architektura

- `src/lyrics/text.py` — import i struktura tekstu: bloki → zwrotki (`T01…`), linie (`L001…`), słowa (`L001W01…`). Znaczniki: `[Zwrotka]`, `[Refren]`, `Ref.:`, `[Solo]`, `[Instrumental]`, `x2`. Pusty znacznik refrenu powtarza refren (nowe ID, `repeat_of`). Identyczne linie tworzą `repeat_group`, a każde wystąpienie ma własne ID. Język: heurystyka stopwords + polskie znaki, z możliwością ręcznej zmiany.
- `src/lyrics/matching.py` — dopasowanie DP (semi-global Needleman–Wunsch, podobieństwo Levenshteina na słowach znormalizowanych bez diakrytyków).
- `src/lyrics/methods.py` — post-processing metod A/B, porównanie i tryb automatyczny.
- `src/lyrics/pipeline.py` — etapy w procesach roboczych, cache, walidacja, powiązania z P1, budowa `lyrics_alignment.json`.
- `src/workers/lyrics_jobs.py` — procesy robocze środowiska lyrics: `separate`, `transcribe`, `align_a`, `stable_ts`, `batch`. Ten sam protokół `@@VCLIP`, plik anulowania, zabicie drzewa procesów i kontrola zwolnienia VRAM (NVML) co w P1.2.
- `src/gui/lyrics_tab.py` — zakładka GUI; `src/lyrics/playback.py` — kopie PCM16 stemów do odsłuchu; `src/lyrics/export.py` — eksporty.
- Oś czasu: każde dekodowanie przez FFmpeg, tak jak w P1 i w odtwarzaczu. Demucs zwraca dokładnie tyle próbek, ile ma oryginał (sprawdzone na 75 utworach i w teście GUI: 3 848 986 = 3 848 986 próbek przy 16 kHz).
- Cache — klucze:
  - separacja: model i shifts;
  - transkrypcja: źródło, model, compute_type, język, VAD;
  - metoda A: transkrypcja, model wyrównania, hash tekstu;
  - metoda B: źródło, hash tekstu, okna.

  Zmiana tekstu nie powtarza separacji ani transkrypcji (test GUI: Demucs i Whisper z cache, wyrównania przeliczone, 52 s wobec 97 s). „Ponów zaznaczony fragment” wyrównuje tylko okno jednej linii obiema metodami (24 s, bez transkrypcji; pozostałe linie bez zmian).
- Blokada uśpienia: `keep_awake()` (SetThreadExecutionState) obejmuje całą synchronizację; stan zapisywany jest w `benchmark.sleep_blocked_during_analysis`.

### Metoda A (faster-whisper + WhisperX)
1. Transkrypcja Whisper Large V3 (`beam_size=5`, `word_timestamps`, `condition_on_previous_text=False`, `hallucination_silence_threshold=2 s`). **VAD wyłączony domyślnie** — VAD mowy nie jest stosowany bezwarunkowo; opcja `vad` istnieje.
2. Wyrównanie WhisperX (wav2vec2; dla polskiego `jonatasgrosman/wav2vec2-large-xlsr-53-polish`). Słowa bez `score` (interpolowane przez WhisperX) traktowane są jako pozbawione czasu.
3. Normalizacja (małe litery, bez diakrytyków, ł→l) i dopasowanie DP do tekstu oryginalnego. Czas dostają tylko słowa dopasowane do rozpoznanych.
4. Lokalizacja linii, okna, ponowne wymuszone wyrównanie **znanego tekstu** w oknach (±0,6 s wokół dopasowania; dla linii niedopasowanych — luka między sąsiadami, jeżeli ma 0,3–30 s).
5. Walidacja. Z benchmarku wynika, że starty słów z rozpoznania są dokładniejsze niż z okien, a końce lepsze z okien. Dlatego zachowujemy rozpoznane starty, bierzemy końce z okien i uzupełniamy pominięte słowa. Linia wstawiona w lukę ma najwyżej status „niepewna”.

### Metoda B (stable-ts)
`model.align(audio, tekst, original_split=True)` — podział na linie oryginału jest zachowany. Słowa o prawdopodobieństwie < 0,35 lub czasie trwania < 40 ms **nie dostają czasu**; zapisywany jest powód (`low_probability` / `zero_duration`). Metoda działa w dwóch wariantach: cały tekst albo okna wyznaczone przez metodę A.

### Statusy i heurystyki
- `aligned` / `uncertain` / `unmatched` / `manual`. Linia jest `aligned` przy ≥ 60% słów z czasem (i ≥ 2 słowach) oraz monotonicznej kolejności.
- `heuristic_confidence` to odsetek słów × średnie prawdopodobieństwo. Jest to heurystyka, **nie** skalibrowane prawdopodobieństwo — opisane w JSON (`method.confidence_note`).
- Brakujące zwrotki nie są interpolowane: test jednostkowy `unsung_verse_unmatched_no_times`, a w GUI dopisana nieśpiewana linia → `unmatched`, bez czasu.
- Wykrywane zjawiska:
  - brakujące słowa (`missing`) i dodatkowe (`extra_words`);
  - niezapisane powtórzenia refrenu (`unwritten_repeat_candidate`, z `similar_stanza_id`);
  - frazy halucynacji („napisy stworzone przez…”, „thanks for watching”);
  - słowa w regionach instrumentalnych (`hallucination_in_instrumental`);
  - partie instrumentalne ≥ 3 s z energii wokalu po separacji (próg 0,08 × p90; heurystyka);
  - krzyk / mowa (płaskość widmowa, harmoniczność; heurystyka);
  - przeciągnięte sylaby (słowo > max(1 s, 3 × mediana));
  - rozbieżność metod (> 0,5 s);
  - regiony z niepewną detekcją rytmu w P1.
- Qwen nie jest używany w P2. Nie wymyśla znaczników czasu; różnice tekstu wykrywa deterministyczne DP.

## 4. Integracja z P1

Z `analysis.json` wykorzystywane są: `segments_detailed` (każda linia ma listę segmentów z czasem nakładania), `beats`/`downbeats` (najbliższy beat i downbeat do startu linii z przesunięciem — **bez przyciągania**) oraz `rhythm_verification` (`possible_extra_detections`, `possible_missed_detections` → flaga `rhythm_detection_unreliable` i `rhythm_unreliable_regions`). Ten sam plik wykorzystywany jest też do metronomu w odsłuchu.

Wyszukiwanie wokalu obejmuje cały utwór, niezależnie od etykiet SongFormer. `p1_analysis` zawiera `analysis_id`, schemat i zgodność SHA-256 audio; przy niezgodności powiązania są pomijane z ostrzeżeniem.

Błąd znaleziony w teście: `possible_missed_detections` ma pola `after_beat_at`/`gap_seconds`, a nie `start`/`end`. Poprawiono mapowanie.

### Poprawki P1 przed P3 (§12)
`analysis.json` ma schemat 1.2.0 (zmiana addytywna, P1 zgodny) i nowy blok `production_constraints` (`src/project/production.py`):
- klip generowany 4–6 s osobno od długości ujęcia w montażu: spokojny 3–8 s, standardowy 2–5 s, dynamiczny 1–3 s;
- ujęcia < 1 s tylko jako akcenty; „nie każdy beat oznacza zmianę ujęcia”; dane rytmu bez zmian;
- `strobe_policy.auto_recommend = false`;
- sugerowany profil montażu (heurystyka BPM/energia, oznaczona jako sugestia);
- oryginalne rekomendacje Qwen bez zmian, konflikty w `qwen_conflicts`. Na utworze referencyjnym P1.2 wykryto: ujęcia 0,3–0,6 s jako tempo bazowe oraz wzmianki o błyskach w oświetleniu i 4 segmentach.

GUI (Podsumowanie) pokazuje ograniczenia i ostrzeżenia pod sugestiami Qwen.

## 5. Benchmark JamendoLyrics (porównanie metod, efekt separacji)

- Zestaw: JamendoLyrics MultiLang. Ręczne adnotacje startów i końców słów oraz końców linii (licencja MIT), utwory na licencjach CC. Pobrany lokalnie do `datasets/` (ignorowane przez git).
- Zakres: 75 z 78 utworów (3 z niespójną liczbą linii lub słów pominięto), 3185 linii; en 20, de 20, es 17, fr 18. Język polski nie występuje w zestawie.
- Metryki liczone na liniach o danym statusie względem adnotacji:
  - „poprawna linia” = linia ma czas i |błąd startu| ≤ 1 s;
  - „błędny refren” = linia z grupy powtórzeń z |błędem| > 2 s.

| Konfiguracja | zsynchr. | precyzja zsynchr. (≤1 s) | mediana startu [ms] | p95 startu [ms] | mediana końca [ms] | poprawne linie (wszystkie) | słowa ≤ 300 ms | niedopas. | błędy > 2 s (zsynchr.) | błędne powtórzenia |
|---|---|---|---|---|---|---|---|---|---|---|
| **Automatyczny** (A + B w oknach, zgodność) | 55,4% | **99,1%** | **56** | **381** | **241** | 88,6% | 81,4% | 2,9% | 5 | 88 / 1448 |
| Auto bez wymogu zgodności | 69,0% | 96,5% | 62 | 707 | 275 | 88,6% | 81,4% | 2,9% | 32 | 88 |
| A, wokal | 88,1% | 94,4% | 69 | 1060 | 284 | 87,7% | 81,4% | 4,6% | 53 | 83 |
| A, wokal, bez okien (tylko rozpoznanie) | 88,1% | 94,3% | 72 | 1091 | 423 | 86,8% | 77,3% | 6,4% | 54 | 60 |
| A, miks | 87,7% | 89,8% | 106 | 1558 | 409 | 83,0% | 69,8% | 4,4% | 89 | 110 |
| B cały tekst, wokal | 87,6% | 90,4% | 151 | 1532 | 417 | 83,4% | 61,5% | 5,8% | 87 | 78 |
| B cały tekst, miks | 87,4% | 81,6% | 310 | 2018 | 408 | 76,0% | 58,6% | 4,7% | 144 | 121 |
| B w oknach A, wokal | 71,8% | 96,6% | 105 | 748 | 438 | 85,7% | 51,0% | 8,8% | 13 | 41 |
| B w oknach A, miks | 67,1% | 95,2% | 119 | 956 | 435 | 82,0% | 48,0% | 10,2% | 26 | 52 |

- Tryb automatyczny według języka — linie zsynchronizowane / mediana / p95 startu:

  | Język | Zsynchronizowane | Mediana | p95 |
  |---|---|---|---|
  | en | 58,8% | 45 ms | 341 ms |
  | de | 57,7% | 98 ms | 358 ms |
  | es | 53,7% | 34 ms | 437 ms |
  | fr | 50,3% | 34 ms | 415 ms |

  Wynik jest spójny między językami.
- Wszystkie linie z czasem w trybie automatycznym (zsynchronizowane + niepewne, 97,1% linii): mediana 80 ms, p95 1668 ms. **Cel p95 < 500 ms nie jest spełniony dla wszystkich linii z czasem**; jest spełniony tylko dla podzbioru „zsynchronizowane”. Dlatego reszta ma status „niepewna”.
- Koniec linii (zsynchronizowane, auto): p95 1615 ms. Końce linii są wyraźnie mniej dokładne niż początki (wybrzmiewanie, przeciągnięte sylaby).
- **Wnioski**
  - **Separacja wokalu pomaga, ale nie zawsze.** Metoda A: mediana 69 ms (wokal) wobec 106 ms (miks), błędy > 2 s: 53 wobec 89. Metoda B (cały tekst): 151 ms wobec 310 ms. Na poziomie utworów wokal był lepszy w 38, miks w 14, remis w 23 (różnica > 2 p.p. poprawnych linii).
  - Wybór źródła przez prostą maksymalizację dopasowania słów był gorszy niż „zawsze wokal”. Tryb `auto` wybiera więc wokal, chyba że miks ma wyraźnie (> 5 p.p.) wyższe dopasowanie słów; miks wybrano w 9/75 utworach.
  - **Metoda B na całym tekście** jest wyraźnie słabsza: nie potrafi „przeskoczyć” niezapisanych powtórzeń i partii instrumentalnych. W prywatnym utworze punkowym umieściła 4 linie końcowe ~95 s za wcześnie (z niskim prawdopodobieństwem, więc odrzucone jako niepewne).
  - **B w oknach A** ma najmniej błędów grubych i działa jako weryfikator. Ostateczny podział ról: A daje czasy (mediana startu 56 ms), B potwierdza.
  - Pierwotny wariant ponownego wyrównania w oknach (zastępowanie startów) pogarszał start (mediana 87 ms, p95 1329 ms). Wariant przyjęty: rozpoznane starty + końce z okien + uzupełnienia.
  - Zastrzeżenie: politykę (3–4 dyskretne warianty) wybrano na tych samych danych — brak osobnego zbioru testowego. Wyniki per język są spójne, ale ryzyko lekkiego dopasowania do JamendoLyrics istnieje.
- **INT8_FLOAT16 vs FP16** (Whisper, 20 utworów en, wokal):
  - jakość praktycznie ta sama: mediana 51,7 / 51,9 ms, p95 950 / 849 ms, słowa ≤ 300 ms 85,1% / 84,3%;
  - **INT8 nie jest szybsze** na RTX 5070 Ti (RTF 0,041 wobec 0,038);
  - INT8 zużywa mniej VRAM (wsad INT8: szczyt +3,8 GB ponad bazę, FP16 pojedynczo: +4,5 GB).

  Domyślnie FP16; INT8 jako opcja przy braku VRAM.
- **htdemucs_ft vs htdemucs** (20 utworów en, metoda A): mediana 54 / 52 ms, p95 985 / 849 ms, zsynchronizowane 84,2% / 87,0%; ft jest 4× wolniejszy (RTF 0,057 wobec 0,014). **Bez korzyści — domyślnie htdemucs.**

## 6. Benchmark GPU (RTX 5070 Ti 16 GB)

Czasy i RTF to mediany z 75 utworów (~3–4 min). VRAM podano jako przyrost globalnego zajęcia (NVML) ponad bazę — z pojedynczych przebiegów na zimno (utwór ref_punk, 165 s); RAM to szczytowy RSS drzewa procesu.

| Etap | Ładowanie | Inferencja (mediana) | RTF | VRAM ponad bazę | Szczyt RAM procesu |
|---|---|---|---|---|---|
| Demucs htdemucs | 1,0 s | 3,0 s | 0,014 | +1,0 GB (torch 0,77 GB) | 2,8 GB |
| Demucs htdemucs_ft | 2,6 s | 12,5 s | 0,057 | +1,3 GB (torch) | 5,4 GB (wsad) |
| Whisper Large V3 FP16 | 4–5 s (pierwsze pobranie 45 s) | 8,5 s | 0,038 | +4,5 GB | 3,7 GB |
| Whisper Large V3 INT8_FLOAT16 | 6,7 s | 9,7 s | 0,041 | +3,8 GB (wsad) | 3,9 GB |
| WhisperX wav2vec2 (+DP, okna) | 6–10 s (pierwsze pobranie 32 s) | 6,2 s | 0,028 | +2,0 GB (torch 3,1 GB max) | 2,0 GB |
| stable-ts cały tekst | 10 s | 2,8 s | 0,014 | +7,4 GB (torch 7,2 GB) | 9,9 GB |
| stable-ts w oknach A | 10 s | 7,7 s | 0,035 | +7,2 GB | 9,9 GB |

- Pełna synchronizacja na zimno w trybie Porównanie (Demucs, 2 transkrypcje, 2 × WhisperX, 2 × stable-ts):
  - 105 s dla utworu 165 s; 102 s dla 143 s;
  - tryb Automatyczny w GUI na zimno: 95 s dla 241 s;
  - ponowienie po zmianie tekstu: 52 s;
  - ponowienie jednej linii: 24 s.

  Dominuje ładowanie modeli w każdym procesie.
- Każdy etap działa w osobnym procesie; po każdym etapie NVML potwierdził zwolnienie VRAM (`vram_released: true` we wszystkich 9 wsadach i we wszystkich etapach przebiegów pojedynczych). Modele nigdy nie są jednocześnie na GPU.
- Anulowanie w trakcie inferencji: 3,3 s od żądania do końca (test GUI).
- Uwaga: szczyt 17,05 GB we wsadzie Whisper FP16 nie jest wiarygodny — w tym czasie równolegle działała analiza P1 (SongFormer + Beat This!) dla zrzutów ekranu.

## 7. Wyniki na prywatnych utworach (bez tekstów i nazw)

- Teksty pobrano z LRCLIB (wyłącznie lokalnie, `temp/`, ignorowane przez git); w repozytorium są tylko metryki.
- Tekst z LRCLIB może różnić się od nagrania. Dla „electronic” tekst pochodzi z wersji 237 s, a nagranie ma 143 s; dla „acoustic” 209 s wobec 197 s.
- **Dla utworów polskich nie ma ręcznie zweryfikowanych czasów.** Zgodnie z §13 nie używam transkrypcji tego samego modelu jako referencji. Dokładność czasu: **NOT TESTED**. Poniżej jest tylko zgodność metod i statusy.

| Utwór (etykieta) | Język | Linie | Auto: zsynchr. / niepewne / niedopas. | Dopasowanie słów (miks / wokal) | A vs B w oknach: mediana |Δstart|, ≤ 0,5 s | A vs B cały tekst: ≤ 0,5 s | Inne wykrycia |
|---|---|---|---|---|---|---|---|
| ref_punk (polski krzyczany punk) | pl | 16 | 14 / 2 / 0 | 94,4% / 93,1% | 0,10 s, 87,5% | 22,2% | 3 partie instrumentalne, 3 niezapisane powtórzenia refrenu, 1 halucynacja w partii instrumentalnej |
| postpunk (polski post-punk) | pl | 23 | 9 / 7 / 7 | 58,2% / 54,1% | 0,10 s, 84,6% | 71,4% | 13 partii instrumentalnych, 4 linie „krzyk” |
| acoustic (polski akustyczny) | pl | 59 | 37 / 22 / 0 | 98,3% / 98,5% | 0,22 s, 64,4% | 91,5% | 18 linii w regionach niepewnego rytmu P1, 3 przeciągnięte sylaby |
| hardcore2 (angielski hardcore) | en | 29 | 0 / 24 / 5 | 9,3% / 9,0% | 0,50 s, 50% | 0% | Whisper rozpoznał ~9% słów — system niczego nie uznaje za pewne |
| electronic (angielski, powtarzany refren) | en | 30 | 3 / 19 / 8 | 59,5% / 61,5% | 0,60 s, 26,3% | 35% | tekst z innej wersji utworu → 8 linii niedopasowanych, 11 serii dodatkowych słów |

- Wnioski:
  - Przy wyraźnym wokalu (ref_punk, acoustic) dopasowanie słów wynosi 93–98%, a metody zgadzają się w medianie 0,1–0,2 s.
  - Przy tekście niezgodnym z wykonaniem (electronic) lub nierozpoznawalnym krzyku (hardcore2) system nie wymusza czasów: linie zostają „niepewne” lub „niedopasowane”.
  - Heurystyka „krzyku” jest słaba: nie oznaczyła żadnej linii w krzyczanym ref_punk (harmoniczność 0,77–0,90). Wymaga kalibracji — ryzyko opisane w §10.
- Czas, VRAM i RAM dla prywatnych utworów: `reports/p2_evidence/private_tracks_metrics.json` (bez ścieżek i tekstów).

## 8. GUI (zakładka „Tekst piosenki”)

- **Panel górny**:
  - Wklej ze schowka; Importuj TXT/LRC/SRT;
  - Język (auto, z wykrytym językiem, lub ręczny); Model (4 tryby); precyzja FP16/INT8; Źródło (auto / miks / wokal);
  - Synchronizuj, Anuluj, Ponów zaznaczony fragment;
  - Odsłuch (oryginał / sam wokal / same instrumenty / muzyka z metronomem); Karaoke + podświetlanie słowa; Fala wokalu;
  - Przesunięcie globalne; ▶ Linia, ⟲ Zapętl linię, Start = pozycja, Koniec = pozycja, Oznacz jako ręczna, Cofnij, Eksportuj.
- **Obszar główny**:
  - edytor tekstu oryginalnego;
  - oś czasu: fala oryginału, fala wokalu, beaty, segmenty SongFormer, partie instrumentalne, linie jako przeciągane regiony w kolorze statusu, kursor odtwarzania (kliknięcie = przewinięcie);
  - pole karaoke;
  - tabela: Nr, Start, Koniec, Tekst oryginalny, Tekst rozpoznany, Status, Źródło, Rozbieżność metod. Start i koniec można edytować w komórkach.
- Każda poprawka trafia do `manual_corrections` (typ, stare i nowe wartości, czas) i na stos cofania. Status linii zmienia się na „ręczna”, podsumowanie jest przeliczane, a JSON/LRC/SRT/CSV zapisywane ponownie.
- Przełączanie odsłuchu zachowuje pozycję. QMediaPlayer ładuje źródło asynchronicznie, więc pozycja jest ustawiana ponownie po załadowaniu mediów. Ten sam błąd (utrata pozycji) istniał w przełączniku odsłuchu P1 i został tam naprawiony tym samym mechanizmem.
- Test `scripts/run_lyrics_gui_checks.py`: offscreen, prawdziwe modele, zimny cache, utwór CC BY — **21/21 PASS** (`reports/p2_evidence/lyrics_gui_checks.json`). Obejmuje:
  - import, anulowanie w trakcie, pełną synchronizację, tabelę i regiony, auto-eksport, powiązanie z P1;
  - brak wycieku VRAM, karaoke z linią i słowem, cztery tryby odsłuchu z zachowaniem pozycji, równą długość stemu;
  - przeciąganie z cofnięciem, start z pozycji odtwarzacza, edycję końca w tabeli, przesunięcie globalne w eksporcie z cofnięciem;
  - ponowienie jednej linii bez zmian w innych liniach, ponowną synchronizację po zmianie tekstu z cache separacji i transkrypcji, nieśpiewaną linię jako niedopasowaną.

Zrzuty ekranu (utwór: Cortez — „Feel (Stripped)”, Jamendo, licencja **CC BY**):

![Zakładka Tekst piosenki](p2_evidence/gui_lyrics_tab.png)
![Karaoke i oś czasu](p2_evidence/gui_lyrics_karaoke.png)
![Po edycji](p2_evidence/gui_lyrics_after_edit.png)

## 9. Testy i regresja

| Test | Wynik |
|---|---|
| `scripts/test_lyrics_units.py` (bez GPU, tekst syntetyczny) | 37/37 PASS |
| `scripts/run_lyrics_gui_checks.py` (prawdziwe modele) | 21/21 PASS |
| `scripts/benchmark_lyrics_jamendo.py` (75 utworów; wsady: 75 + 20 separacji, 170 + 40 transkrypcji, 210 wyrównań A, 300 stable-ts) | wszystkie zadania 0 błędów, exit 0 |
| `scripts/run_lyrics.py` tryb Porównanie, 5 prywatnych utworów | 5/5 zakończone (po poprawce mapowania `possible_missed_detections`) |
| P1: `scripts/run_technical_checks.py` | 9/9 PASS (CUDA, bitsandbytes, FFmpeg, eksporty, GUI smoke, anulowanie, Beat This!) |
| P1: `scripts/run_pipeline.py` (Beat This!, Librosa, SongFormer) na kopii utworu CC BY | PASS, schemat 1.2.0 z `production_constraints` |
| P1: `scripts/run_gui_checks.py` — pełna analiza GUI (wszystkie silniki, Music Flamingo, Qwen) na kopii utworu CC BY | **20/20 PASS**: analiza 499 s; segmenty, paleta, PL/EN, oś czasu, odtwarzanie segmentu, 5 trybów odsłuchu, edycja granic, ponowna analiza 1 segmentu (14 z cache), anulowanie Music Flamingo 1,7 s, eksport (`reports/p2_evidence/p1_gui_regression_checks.json`) |

Poprawność po ręcznej edycji: cofanie przywraca stan linii i historię; przeciąganie generuje jeden wpis (wcześniej region emitował dwa sygnały → dwa wpisy; naprawione); eksporty stosują przesunięcie globalne; podsumowanie jest przeliczane.

## 10. Zidentyfikowane błędy, ograniczenia i ryzyka

- Naprawione w trakcie:
  - utrata pozycji przy zmianie źródła odtwarzacza (P1 i P2);
  - podwójny wpis poprawki przy przeciąganiu;
  - KeyError w mapowaniu `possible_missed_detections`;
  - stable-ts `align()` nie przyjmuje `fp16`;
  - przycinanie akompaniamentu (szczyt 1,30) — stemy zapisywane jako FLOAT WAV, a kopie do odsłuchu skalowane tylko w dół.
- Ograniczenia:
  - Tylko ~55% linii osiąga status „zsynchronizowana” w trybie automatycznym. Reszta ma czasy (97% linii łącznie), ale p95 dla nich to 1,7 s — wymagają weryfikacji w GUI.
  - Powtórzenia (refreny) bywają przypisane do złego wystąpienia (88 z 1448 linii powtarzanych z błędem > 2 s, w większości oznaczone jako niepewne).
  - Heurystyki krzyku i mowy oraz progi partii instrumentalnych nie są skalibrowane.
  - Polski: brak zbioru referencyjnego — dokładność czasu NOT TESTED. Model wyrównania polskiego (wav2vec2 XLSR-53 PL) działa, ale nie został zmierzony.
  - Koniec linii jest mniej dokładny niż początek (p95 1,6 s).
  - Ładowanie modeli w każdym procesie wydłuża przebieg (~40% czasu na zimno). To świadomy koszt izolacji i zwalniania VRAM.
- Ryzyko regresji: zmiana `analysis.json` jest addytywna (nowy blok i wersja schematu 1.2.0). Zmiany w GUI P1 ograniczają się do nowej zakładki, wiersza ograniczeń w Podsumowaniu i ponownego ustawiania pozycji odtwarzacza.

## 11. Pliki

- Nowe:
  - `src/lyrics/{text,matching,methods,audio,pipeline,export,playback}.py`, `src/workers/lyrics_jobs.py`, `src/gui/lyrics_tab.py`, `src/project/production.py`;
  - `scripts/{run_lyrics,benchmark_lyrics_jamendo,test_lyrics_units,run_lyrics_gui_checks}.py`, `scripts/setup_lyrics_env.ps1`, `requirements-lyrics.txt`;
  - `reports/p2_evidence/*`.
- Zmienione:
  - `src/__init__.py` (0.2.0), `src/gui/app.py` (zakładka, ograniczenia, pozycja odtwarzacza);
  - `src/project/result.py` (schemat 1.2.0, `production_constraints`), `src/workers/process_runner.py` (parametry `python`/`module`);
  - `README.md`, `.gitignore` (`datasets/`).
- Dowody: `reports/p2_evidence/` — `jamendo_benchmark_summary.json`, `private_tracks_metrics.json`, `lyrics_gui_checks.json`, `unit_checks.json`, `sample_lyrics_alignment.json` (próbka skrócona, utwór CC BY), zrzuty ekranu.

## 12. Przykład `lyrics_alignment.json` (fragment)

Pełna struktura znajduje się w `reports/p2_evidence/sample_lyrics_alignment.json`. Klucze najwyższego poziomu:
- `schema_version` (1.0.0), `application_version`, `time_reference`;
- `audio` {name, sha256, duration}, `p1_analysis` {analysis_id, audio_sha256_matches, used_fields}, `language` {value, source, scores};
- `lyrics` {original_text — tekst nadrzędny, text_sha256}, `transcription` {source, text, segments};
- `method` {mode, source_selected, thresholds, confidence_note}, `models`, `separation`, `summary`;
- `stanzas`, `lines`, `methods` (wyniki A/B/B-okna), `method_comparison`;
- `instrumental_regions`, `vocal_activity`, `rhythm_unreliable_regions`, `unidentified_fragments`, `hallucinations`;
- `manual_corrections`, `global_offset_seconds`, `benchmark`, `warnings`.

Przykładowa linia (z próbki, słowa skrócone):

```json
{"id": "L003", "stanza_id": "T02", "start": 29.064, "end": 31.296, "status": "aligned", "match_ratio": 0.714,
 "heuristic_confidence": 0.574, "timing_source": "A+B", "flags": ["refined_in_window"],
 "comparison": {"start_diff": 0.04, "disagree": false, "status_a": "aligned", "status_b": "aligned"},
 "words": [{"id": "L003W01", "start": 29.064, "end": 29.227, "timing": "recognized_start+forced_end", "score": 0.904}],
 "p1": {"segments": [{"id": "S02", "type": "verse", "overlap_seconds": 2.232}],
        "nearest_beat_to_start": {"time": 28.98, "offset_seconds": 0.084}}}
```

## 13. Status końcowy

**PARTIAL**: funkcjonalność P2 jest kompletna i przetestowana, a regresja P1 przeszła w całości. Cel jakości (mediana < 250 ms, p95 < 500 ms) jest osiągnięty dla linii oznaczonych jako zsynchronizowane w trybie automatycznym, ale nie dla wszystkich linii z czasem. Dokładność czasu dla polskich nagrań nie została zmierzona (brak ręcznej referencji). Nie rozpoczęto P3 ani instalacji generatorów obrazu i wideo.
