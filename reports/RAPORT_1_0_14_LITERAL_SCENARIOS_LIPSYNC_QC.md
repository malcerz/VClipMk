# Raport VClipMk 1.0.14 — Dosłowność scenariuszy i kontrola jakości Lip-Sync

> Data weryfikacji: 2026-12-12  
> Środowisko: Windows 11, RTX 5070 Ti 16 GB, `J:\VClipMk\.venv310` oraz `J:\VClipMk\environments\musetalk`  
> Rewizja kodu: `main` (po scaleniu zmian 1.0.14 / 1.0.15)  
> Izolacja dysku C: potwierdzona — `J:\VClipMk\logs\write_guard.log` bez nowych naruszeń od 2026-12-06.

---

## 1. Weryfikacja i poprawa synchronizacji ust (Lip-Sync QC)

### 1.1. Diagnoza stanu wyjściowego (1.0.13)

Analiza materiału z poprzedniego testu w `J:\VClipMk\temp\lipsync_e2e_review_1_0_13\` (`CLIP_037_original.mp4`, `CLIP_037_lipsync.mp4`, cache śledzenia `J:\VClipMk\cache\lipsync\track_0aa344c6f6aa1364b6b4.json`, 121 klatek przy 24,0 FPS, 5,04 s):

- **Cały klip (121 klatek):** wykryto twarz w **88 / 121 klatek (72,7 %)** — pominięto 33 klatki.
- **Zakres faktycznie użyty w eksporcie `[0..92)` (14,75–18,58 s):** wykryto twarz w **76 / 92 klatek (82,6 %)** — **16 niewykrytych klatek** (`[18, 19, 20, 21, 38, 48, 52, 82, 83, 84, 85, 86, 87, 88, 89, 90]`). Pozostałe 17 braków leżało w nieużytej końcówce `[92..121)`.
- **Przeskoki mimiki (snap-back):** weryfikacja klatka po klatce oraz porównanie paskowe (`temp/lipsync_e2e_review_1_0_13/qc_mouth_snaps_1_0_13.jpg`) potwierdziły gwałtowne powroty do szeroko otwartych ust bazowego wideo LTX za każdym razem, gdy detekcja wypadła (m.in. `f18..21`: skok `11,55 px -> 13,40 px` na `f22`, `f38`: `12,86 px`, `f48`: `10,23 px`, `f82..90`: skok `21,33 px`).
- **Przyczyna główna:** `FaceTracker` w `src/lipsync/worker.py` porównywał każdą klatkę wyłącznie ze statycznym embeddingiem referencyjnym `ref_emb` (`cb_vocalist_ref.png`). Choć sam detektor `MTCNN` znajdował pojedynczą twarz we wszystkich 121/121 klatkach, zamknięcie powiek lub skręt głowy obniżał podobieństwo kosinusowe poniżej progu `0.25`, przez co klatka była odrzucana.

### 1.2. Wprowadzone zmiany i ponowne uruchomienie samego MuseTalk (bez regeneracji LTX)

- `src/lipsync/worker.py`: `FaceTracker.detect_and_track()` łączy statyczny `ref_emb` z adaptacyjnym embeddingiem bieżącego klipu `clip_emb` (`max(s_ref, s_clip)`), utrzymuje ciągłość pojedynczej twarzy przy spełnionym IoU oraz progu `0.18`, odrzuca niejednoznaczne klatki wielotwarzowe i stosuje ograniczoną interpolację krótkich luk.
- `src/lipsync/qc.py`: `interpolate_short_gaps(..., max_gap=6)` mostkuje wyłącznie krótkie luki `1..6` klatek przy zachowaniu ciągłości położenia (`IoU >= 0.25` lub przesunięcie znormalizowane `<= 0.30`) i skali (`0.7..1.4`), nigdy przy długim zasłonięciu (`> 6` klatek) ani wielu twarzach. `evaluate_lipsync_qc()` raportuje osobno statystyki wykorzystanego fragmentu (`used_frame_range`, `used_detection_rate`, `used_missed_frames`, `snap_transitions`, `interpolated_frames`) oraz pomocniczą korelację otwarcia ust z energią izolowanego wokalu (`mouth_audio_corr_0ms`, `mouth_audio_peak_corr`, `estimated_av_offset_ms`).

### 1.3. Zmierzone wyniki QC (1.0.13 vs 1.0.14) oraz uczciwe ograniczenia

| Metryka (`CLIP_037`) | 1.0.13 (przed) | 1.0.14 (`v2_musetalk/lipsync_metadata.json`) |
| --- | --- | --- |
| Wykryte klatki (cały klip 121 kl.) | 88 / 121 (72,7 %) | **121 / 121 (100,0 %)** |
| Wykryte klatki w użytym fragmencie `[0..92)` | 76 / 92 (82,6 %, 16 luk) | **92 / 92 (100,0 %, 0 luk)** |
| Interpolowane klatki / niejednoznaczne | 0 / b.d. | **0 / 0** (klatki wielotwarzowe: 4, w tym 0 niejednoznacznych) |
| Przeskoki mimiki (`snap_transitions`) | wielokrotne (skoki 10–21 px) | **0** (`tracking_mean_jump = 0.0165`, `max = 0.0852`) |
| Podobieństwo tożsamości (przed / po) | b.d. | **0.9255 / 0.7771** |
| Czasowość (`av_delta_ms` / `seam_delta_p95`) | b.d. | **0.02 ms / 1.73** |
| Korelacja otwarcia ust z wokalem (`0 ms` / szczyt) | b.d. | `0.1031 / 0.123` (`estimated_av_offset_ms = 41.7 ms`) |
| Ruch ust w krótkich przerwach (`silent_mouth_motion_ratio`) | b.d. | `0.918` (`needs_manual_review = true`) |
| Wydajność (FP16, `batch_size=8`, `448x832`) | b.d. | `inference = 2.312 s` (**52,34 FPS**), `wall = 18.519 s`, `VRAM = 4.946 GiB` |

**Ocena jakościowa i rzeczywiste ograniczenia:**

- W porównaniu wizualnym przed/po (`qc_mouth_snaps_1_0_14.jpg` oraz `CLIP_037_before_after_song_1_0_14.mp4` z oryginalnym dźwiękiem utworu) zniknęły przeskoki mimiki i gwałtowne powroty do otwartych ust LTX (`f17–f22`, `f81–f85`).
- System **nie deklaruje idealnej synchronizacji**: `evaluate_lipsync_qc()` nadal ustawia `needs_manual_review = true` z ostrzeżeniem `Wykryto ruch ust podczas przerw wokalnych — zalecana ręczna ocena.` Wynika to z resztkowego wolnego ruchu szczęki dziedziczonego z bazowego ujęcia LTX podczas krótkich pauz wokalnych; dodatkowo przy dużym zbliżeniu podbródka do siatki mikrofonu wokół krawędzi mikrofonu pojawia się łagodna miękkość maski MuseTalk.
- Materiały do oceny ręcznej:
  - Porównanie przed/po z muzyką utworu: `J:\VClipMk\temp\lipsync_e2e_review_1_0_13\CLIP_037_before_after_song_1_0_14.mp4`
  - Nowy wynik MuseTalk: `J:\VClipMk\temp\lipsync_e2e_review_1_0_13\v2_musetalk\lipsync.mp4`
  - Paski diagnostyczne: `J:\VClipMk\temp\lipsync_e2e_review_1_0_13\qc_mouth_snaps_1_0_13.jpg`, `J:\VClipMk\temp\lipsync_e2e_review_1_0_13\qc_mouth_snaps_1_0_14.jpg`

---

## 2. Architektura poziomów dosłowności scenariuszy (100% / 50% / 20%)

Zaimplementowano w `src/director/literalism.py`, `src/director/schemas.py`, `src/director/stages.py`, `src/director/validate.py`, `src/director/engine.py`, `src/director/adapters.py`, `src/director/export.py`, `src/production/orchestrator.py`, `src/gui/production_view.py` oraz `src/gui/director_tab.py`:

- **Trzy koncepcje dla utworów z tekstem (`ctx["lyrics"]["has_text"] == True`):**
  1. `1. Dosłowny — 100%` (`literalism_mode="literal"`, `target_literal_pct=100`)
  2. `2. Mieszany — 50%` (`literalism_mode="mixed"`, `target_literal_pct=50`)
  3. `3. Artystyczny — 20%` (`literalism_mode="artistic"`, `target_literal_pct=20`)
- **Utwory instrumentalne / bez tekstu:** zachowują klasyczne 3 odmienne koncepcje artystyczne bez wymuszania trybów dosłowności.
- **Przepływ przez cały pipeline Reżysera:** `Koncepcje -> Visual Bible -> Historia i sceny -> Plan ujęć -> Storyboard / Prompty -> Konsystencja -> montage.json / editing_plan.json / storyboard.json / generation_queue.json`.
- **Metadane każdego ujęcia fabularnego:** `interpretation_type` (`literal` / `interpretive`), `lyric_line_ids`, `lyric_excerpt`, `lyric_start`, `lyric_end`, `visual_description`, `interpretation_reason`.
- **Uczciwy audyt (`enrich_and_audit()`):**
  - Liczy procent względem liczby ujęć fabularnych oraz raportuje dodatkowo udział czasowy (`achieved_time_share_pct`).
  - Wyłącza ujęcia zespołu oraz ujęcia Lip-Sync z metryk dosłowności (niezależność sekcji muzycznej potwierdzona w obu testach).
  - Koryguje fałszywie oznaczone ujęcia `literal` w oknach instrumentalnych, przy rozbieżności chronologii (`chronology_warnings`) lub przy czysto symbolicznych/luźnych opisach (z ochroną przed fałszywym odrzuceniem sformułowań z negacją typu *„bez symboliki”* / *„bez metafor”* przez `_NEGATED_CUES`).

---

## 3. Wyniki testów scenariuszy na realnym LLM (`Qwen3.5 9B`, Ollama)

Testy wykonano bez generowania obrazów/wideo oraz bez ponownego uruchamiania P1/P2.

### 3.1. Przykład z listem i piecem (28,0 s, 6 wersów, izolowany projekt testowy)

Sekwencja zwrotek użyta w teście (fragment główny zgodny z przykładem zadania): dwie linijki otwierające (`S01`, `0–12 s`: narrator przy drewnianym stole, za oknem deszcz) oraz 4 wersy kluczowe (`S02`, `12–28 s`):  
*„Czasem myślę o tobie / Czasem piszę do ciebie / Głupie listy, w nich miłość i uśmiech / Potem w piecu je chowam”*.

| Wariant koncepcji | Tytuł wygenerowany przez Reżysera | Ujęcia `literal` / `interpretive` | Osiągnięta dosłowność (liczba ujęć) | Udział czasowy `literal` | Korekty audytu / ostrzeżenia chronologii |
| --- | --- | --- | --- | --- | --- |
| **1. Dosłowny — 100%** | *Dosłowna Nostalgia (Literal)* | **8 / 1** | **88,9 %** | 88,1 % | `1` korekta (ponowne użycie klipu w `SHOT_004`), `3` ostrzeżenia |
| **2. Mieszany — 50%** | *Melancholijne Przestrzenie (Mixed)* | **5 / 4** | **55,6 %** | 55,4 % | `2` korekty (w tym `SHOT_006` z obrazem symbolicznym plaży), `1` ostrzeżenie |
| **3. Artystyczny — 20%** | *Symboliczny Akt Rozstania (Artistic)* | **4 / 6** | **40,0 %** | 38,4 % | `1` korekta, `3` ostrzeżenia |

**Porównanie przebiegu scenariuszy w kluczowym fragmencie listu i pieca (`12–28 s`):**

- **C1 (`Dosłowny — 100%`):**
  - `12,00–15,92 s` (`L003–L004`): widok z góry na biurko, rozrzucone kartki i ołówek w dłoni narratora przy oknie (`literal`).
  - `15,92–19,00 s` (`L004`): ekstremalne zbliżenie dłoni piszącej ołówkiem po papierze (`literal`).
  - `19,00–22,00 s` (`L004–L005`): narrator trzyma kartkę z lekkim uśmiechem i tęsknotą (`literal`).
  - `22,00–25,00 s` (`L005–L006`): narrator przechodzi od biurka w stronę otwartych drzwiczek pieca kuchennego z listami w ręku (`literal`).
  - Chronologia czynności jest zachowana; jedyny klip obniżający wynik ze 100 % na 88,9 % to deterministycznie powtórzony `CLIP_001` w `SHOT_004` (`8,67–12,00 s`), uczciwie skorygowany przez audyt chronologii na `interpretive`.
- **C2 (`Mieszany — 50%`):**
  - `0–6,5 s`: narrator przy drewnianym stole i deszcz za oknem (`literal`), przeplatane retrospekcjami wspomnień parku/plaży (`SHOT_003`, `SHOT_006`, `interpretive`).
  - `20,00–25,00 s`: dosłowne wrzucenie listu do metalowego pieca i zapalenie krawędzi kartki (`SHOT_007–008`, `literal`), zakończone symbolicznym odejściem kamery w mrok (`SHOT_009`, `interpretive`).
- **C3 (`Artystyczny — 20%`):**
  - Koncepcja przekształca piec w surrealistyczną studnię w ziemi / „otwartą paszczę bestii” (`SHOT_005`, `SHOT_007`, `SHOT_009`), łącząc dosłowne detale pisania (`SHOT_001`) lub listów (`SHOT_008`) z ujęciami czysto nastrojowymi i metaforycznymi (`60 %` ujęć `interpretive`). Przy krótkim 2-scenowym klipie (10 ujęć) model zszedł z wcześniejszych 77,8 % (przed dodaniem limitu partii) do **40,0 %**.

### 3.2. Kopia rzeczywistego projektu „02 Kiedy umrę, kochanie” (183 s, 9:16, udział zespołu 50 %, ClipBank + Lip-Sync)

Wykorzystano istniejące wyniki P1/P2 (`analysis.json`, `lyrics/lyrics_alignment.json`, `vocal_timeline.json`) w odizolowanej kopii projektu, bez modyfikacji oryginału (`fdb0067d`).

| Wariant koncepcji | Tytuł koncepcji | Ujęcia `literal` / `interpretive` | Osiągnięta dosłowność (liczba / czas) | Planowany udział zespołu | Klipy Banku / Lip-Sync (MuseTalk) |
| --- | --- | --- | --- | --- | --- |
| **1. Dosłowny — 100%** | *Dosłowny Rytuał Miłości* | **28 / 12** | **70,0 %** / 66,3 % | **49,7 %** (`0.4966`) | 12 kl. zespołu (`8` Bank, **`4` Lip-Sync / 14,42 s**) |
| **2. Mieszany — 50%** | *Piec Pamięci: Wspomnienia w Ogniu* | **9 / 31** | **22,5 %** / 17,4 % | **50,1 %** (`0.5005`) | 12 kl. zespołu (`5` Bank, **`7` Lip-Sync / 20,38 s**) |
| **3. Artystyczny — 20%** | *Anatolia Duszy: Kraina Ognia i Zimna Materii* | **4 / 34** | **10,5 %** / 7,3 % | **49,6 %** (`0.4964`) | 12 kl. zespołu (`7` Bank, **`5` Lip-Sync / 20,17 s**) |

**Obserwacje:**

1. **Zachowanie monotoniczności i uczciwości metryk:** w pełnym 3-minutowym utworze z instrumentalnym intrem, przejściami i długim outrem oraz poetyckimi fragmentami osiągnięta dosłowność wyraźnie różnicuje tryby (**70,0 % → 22,5 % → 10,5 %**) bez sztucznego zawyżania wyników w przerwach instrumentalnych ani przy metaforach („szklana sylwetka”, „komory świetlne” w C3).
2. **Niezależność sekcji zespołu i Lip-Sync (§6):** we wszystkich trzech trybach udział czasu ekranowego zespołu utrzymuje się stabilnie na zadanym **~50 %** (`49,6 %–50,1 %`), a planowanie zadań Lip-Sync i dobór klipów z Banku działa niezależnie od poziomu dosłowności fabuły.
3. **Ograniczenie lokalnego modelu 9B:** na długim utworze o złożonych rekwizytach (listy/piec pojawiają się w środku piosenki) model `qwen3.5:9b` nadal potrafi sporadycznie przywołać motyw pieca we wcześniejszych scenach lub przy powtórnym użyciu klipu między scenami (`chronology_warnings`: 27 w C1, 11 w C2, 5 w C3), co audyt w `literalism.py` jawnie wykrywa i raportuje w GUI oraz JSON zamiast ukrywać problem.

---

## 4. Testy automatyczne i weryfikacja GUI

- **Testy jednostkowe (`J:\VClipMk\.venv310\Scripts\python.exe -m unittest discover -s tests -p "test_1_0_*.py" -v`):**
  - Wykonane: **43 testy** (`1.0.10`–`1.0.15`), **42 zaliczone (`OK`)**, `1` pominięty (`test_imread_unicode_path` — wymaga OpenCV obecnego w środowisku `musetalk`).
- **Testy 1.0.14 w środowisku MuseTalk (`J:\VClipMk\environments\musetalk\Scripts\python.exe -m unittest tests/test_1_0_14_literal_scenarios_lipsync_qc.py -v`):**
  - **3 / 3 zaliczone (`OK`)** (w tym logika śledzenia/interpolacji `qc.py`, tryby koncepcji i fallback instrumentalny, odrzucanie fałszywych deklaracji `literal` i rozbieżności chronologii).
- **Weryfikacja GUI (`QT_QPA_PLATFORM=offscreen`):**
  - Poprawne utworzenie `ProductionView` z etykietami koncepcji `1. Dosłowny — 100%`, `2. Mieszany — 50%`, `3. Artystyczny — 20%`, skróconymi opisami i podsumowaniem metryk dosłowności (`Ujęcia dosłowne`, `Ujęcia interpretacyjne`, `Rzeczywisty procent dosłowności`).
