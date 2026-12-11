# Raport VClipMk 1.0.14 – Bank klipów, rzeczywista jakość Lip-Sync i montaż ujęć wokalnych

Data: 2026-12-11
Środowisko: Windows 11, RTX 5070 Ti 16 GB, izolacja `J:\VClipMk\`
Projekt testowy (kopia): `J:\VClipMk\projects\02 Kiedy umrę_ kochanie_2026-06-05_01_fdb0067d_20261211_1008_T1014`.
Oryginalny projekt nie był modyfikowany. Kopia zachowuje storyboard, bazowe klipy LTX, referencje, scenariusz i cache P1/P2.
W teście **nie wygenerowano** nowych obrazów ani filmów LTX, nie instalowano modeli i nie wykonywano benchmarków.

Ten raport uzupełnia zmiany 1.0.14 dotyczące scenariuszy dosłownych (`src/director/literalism.py`, testy `tests/test_1_0_14_literal_scenarios_lipsync_qc.py`).

---

## Część A – Bank klipów

### A1. Dlaczego `inventory()` zwracało `None` (`zespół=None, proporcje=None, dopasowane=0, do_generacji=30`)

Przyczynę potwierdził test GUI offscreen (`reports/1_0_14_evidence/_gui_bank_test.py`) na rzeczywistym `ProductionView`.

- **Przyczyna główna.** Kontrolki zespołu, banku i Lip-Sync w widoku uproszczonym nie miały autozapisu. GUI pokazywało bank 100%, ale do `production.json` i budżetu Reżysera trafiały poprzednie wartości: `use_clip_bank=False`, `clip_bank_max_share=0.5`. Ponieważ `Director.load_context()` woła `inventory()` tylko przy `use_clip_bank=True`, katalog był pusty i w logu pojawiało się `zespół=None`.
- **Kierunek nadpisywania.** `Orchestrator.band_settings()` traktuje budżet z `director/work/state.json` jako wspólne źródło. Starszy stan Reżysera wygrywał więc z ustawieniem widocznym w GUI, które nie zostało zapisane.

**Poprawka** (`src/gui/production_view.py`): kontrolki zespołu, banku i Lip-Sync uruchamiają autozapis (`_band_timer`, 500 ms) przy każdej zmianie. Po zapisie i po ponownym otwarciu projektu GUI, `production.json`, budżet Reżysera i `band_budget` mają te same wartości: `use_clip_bank=True`, `clip_bank_band_id=auto`, `clip_bank_max_share=1.0`, `lipsync_enabled=True`, `lipsync_vocal_share=0.4`. `inventory()` wybiera wtedy automatycznie zespół `malcerzpostwave_41508f` (19 klipów, 9:16).

### A2. Folder projektu Reżysera

Przy kilku projektach z tego samego MP3 `Director` mógł wskazywać katalog wyliczony z pliku audio zamiast aktywnego projektu.

- `Director(..., project_dir=...)` przyjmuje teraz katalog wprost.
- `Orchestrator.get_director()` i zakładka Reżysera tworzą Reżysera ponownie, gdy jego `pdir` różni się od aktywnego projektu, i logują to ostrzeżeniem.
- W teście `director.pdir == projekt` przy otwarciu, po zapisie i po ponownym otwarciu.

### A3. Stan materiału MalcerzPostWave

Zespół `malcerzpostwave_41508f` ma pusty skład, brak referencji muzyków oraz `venues = {studio: False, concert: False}`.

Klipy (wszystkie zaakceptowane):

| Proporcje | Miejsce | Tryb wokalu | Liczba |
|---|---|---|---|
| 9:16 | koncert | no_vocals | 8 |
| 9:16 | studio | no_vocals | 4 |
| 16:9 | koncert | no_vocals | 6 |
| 16:9 | studio | no_vocals | 1 |

Bank **nie zawiera baz `lipsync_base`**, więc ujęcia Lip-Sync zawsze wymagają bazy LTX.

Każdy odrzucony kandydat ma teraz konkretną przyczynę, liczoną przez `reject_reason()` i `rejection_summary()` w `src/clipbank/integrate.py`. Możliwe przyczyny to:
- inny zespół;
- niezgodne proporcje;
- status;
- miejsce występu;
- brak `lipsync_base`;
- tryb wokalu;
- zbyt krótki klip;
- brak MP4;
- limit udziału banku.

W logu `clipbank` pojawia się suma przyczyn (INFO) i rozbicie na ujęcia (DEBUG).

### A4. Przy braku referencji zespołu w banku ujęcia były blokowane zamiast generowane

Macierz Reżysera (deterministyczny `compute_montage`, bez LLM i bez generacji) przed poprawką:

| Udział banku | Wynik przed poprawką |
|---|---|
| 0% | wszystkie 30 ujęć zespołu = `bank_unavailable` |
| 50% / 100% | 9 ujęć Lip-Sync = `bank_unavailable`; przy 50% ponowne użycie ponad limit, bo wygenerowanie ujęcia uznawano za niemożliwe |

Przyczyna: `generation_support()` uznawało, że ujęcia nie da się wygenerować, bo zespół z banku nie ma składu ani referencji. Pomijało przy tym własny zespół projektu z biblii, z istniejącym wokalistą `CHAR_81`.

Poprawka (`src/clipbank/integrate.py`, `src/director/engine.py`):
- Gdy zespół z banku nie ma składu, generacja korzysta z **istniejącego zespołu projektu** (`ctx["project_band_members"]`) i dodaje ostrzeżenie `project_band`. Nowy zespół nie jest tworzony.
- Udział banku 0% oznacza „generuj wszystko”, a nie „blokuj”.
- `bank_unavailable` zostaje tylko wtedy, gdy nie ma żadnej definicji zespołu (ani w banku, ani w projekcie) albo gdy wyłączono generowanie brakujących ujęć.

Macierz po poprawce (`clipbank_matrix_after.json`, 36 kombinacji: zespół automatyczny lub ręczny MalcerzPostWave × studio, koncert lub mieszane × udział 0/50/100% × Lip-Sync włączony lub wyłączony):

| Miejsce | Udział | Lip-Sync | Z banku | Do generacji | Niedostępne | Ujęcia Lip-Sync | Udział banku na osi |
|---|---|---|---|---|---|---|---|
| studio / koncert | 0% | wł./wył. | 0 | 30 | 0 | 9 (35,75 s) / 0 | 0% |
| studio / koncert | 50% | wł. | 11 | 19 | 0 | 9 (35,75 s) | 50% |
| studio / koncert | 50% | wył. | 14 | 16 | 0 | 0 | 50% |
| studio / koncert | 100% | wł. | **21** | **9 (tylko bazy Lip-Sync)** | 0 | 9 (35,75 s) | 80,5% |
| studio / koncert | 100% | wył. | **30** | **0** | 0 | 0 | 100% |
| mieszane | 100% | wł. | 20 | 10 (tylko bazy Lip-Sync) | 0 | 10 (36,67 s) | 80,0% |

Wybór zespołu automatyczny i ręczny daje identyczne wyniki, bo w obu przypadkach wybierany jest `malcerzpostwave_41508f`.

Przy 100% bank wykorzystuje cały pasujący materiał. Generowane są wyłącznie bazy Lip-Sync, których bank nie ma. Limit 50% jest przestrzegany.

### A5. Brak dopasowań przy włączonym banku wymaga zgody przed storyboardem

- `Orchestrator.bank_zero_match()` porównuje ustawienia projektu z zaakceptowanym planem.
- Gdy bank jest włączony (udział > 0), są ujęcia zespołu, a nie dopasowano żadnego klipu, `run_storyboard()` przerywa start wyjątkiem `BankZeroMatchError`.
- GUI (`_confirm_bank_zero`) pokazuje ostrzeżenie z przyczyną. Start jest możliwy tylko po wyraźnym „Tak”, które zapisuje `acknowledge_bank_zero()` w `x_bank_zero_ack`. Zgoda dotyczy konkretnej wersji planu; nowy plan wymaga nowej zgody.
- Dodatkowo ostrzeżenie mówi, że **plan powstał przy wyłączonym banku**, gdy GUI ma bank włączony.

Na kopii projektu ostrzeżenie odtwarza dokładnie sytuację z testu użytkownika: „Bank klipów jest włączony (limit 100%), ale nie dopasowano żadnego klipu do 30 ujęć zespołu … Plan reżysera powstał przy wyłączonym banku — przelicz plan”.

### A6. Podsumowanie Lip-Sync i przycisk „Przelicz ujęcia Lip-Sync”

- Podsumowanie w GUI pokazywało 0 s i 0 operacji. Teraz czyta faktycznie zaakceptowany plan (`Orchestrator.lipsync_plan_summary()`: `performance.allocation.lipsync` oraz sekundy na osi czasu). Dla kopii pokazuje 35,75 s i 9 klipów.
- Zanim powstanie scenariusz, GUI wyświetla „plan Lip-Sync powstanie po zaakceptowaniu scenariusza”.
- Przycisk i akcja menu „Przelicz ujęcia Lip-Sync” są nieaktywne, dopóki nie istnieją analiza P1, wyrównanie tekstu P2 (jeśli utwór ma tekst) i plan Reżysera (`lipsync_recalc_readiness()`). Zamiast `FileNotFoundError: Brak analizy P1` użytkownik dostaje czytelny komunikat.

---

## Część B – P0: rzeczywista jakość Lip-Sync

### B1. Pomiar dotychczasowych wyników MuseTalk (v002)

Pomiar na zdekodowanych klatkach (`scripts/diag_lipsync_1014.py`, `lipsync/diag_before.json` z seriami dla każdego klipu):

| Klip | Twarz px (mediana) | Szerokość ust px | Klatki ze zmienionymi ustami |
|---|---|---|---|
| CLIP_003 | 105 | 42 | 121/121 |
| CLIP_005 | 91 | 41 | 111/121 |
| CLIP_010 | 221 | 90 | 118/121 |
| CLIP_012 | 72 | 32 | 76/121 |
| CLIP_013 | 154 | 58 | 112/121 |
| CLIP_018 | 92 | 42 | 116/121 |
| CLIP_019 | 108 | 31 | 28/121 |
| CLIP_022 | 193 | 88 | 102/121 |
| CLIP_024 | 193 | 89 | 34/121 |

Ustalenia:

1. **MuseTalk modyfikował usta.** Średnia różnica w obszarze ust wynosi 10–28, a w tle około 2. Wynik nie jest więc zwykłym przekodowaniem, z wyjątkiem CLIP_019 i CLIP_024.
2. **Bazowe klipy LTX już „śpiewają”, a MuseTalk przeważnie zamyka usta.** Dla CLIP_003 pole wnętrza ust (BiSeNet, klasa 11) wynosi 0,0029–0,004 po MuseTalk wobec 0,0099 w bazie. Usta są otwarte w 48% klatek z wokalem wobec 81% w bazie. Korelacja z obwiednią wokalu jest bliska zeru. Dlatego w filmie wokalistka „przestawała śpiewać”.
3. **Maska „jaw” niszczyła mikrofon.** BiSeNet klasyfikuje mikrofon pod ustami jako skórę lub szyję, więc wklejany dolny fragment twarzy zamazywał mikrofon (`lipsync/clip003_parsing_debug.jpg`, `clip003_mouth_v001_vs_v002.jpg`).
4. **Referencja wokalisty była ignorowana.** `cv2.imread` nie czyta ścieżek z „ę”, więc `CHAR_81_master_v001.png` dawał `None`. Tracker działał bez tożsamości, a cache śledzenia był zapisany z kluczem tak, jakby referencję użyto.
5. **Każdy wynik był automatycznie akceptowany.** `register_lipsync_version()` przenosiło akceptację klipu bazowego na wersję MuseTalk.
6. **Audio jest poprawne i wyrównane.** `vocal_fragment.wav` ma 16 kHz, a korelacja obwiedni wokalu z miksem wynosi 0,94 dla CLIP_003 (zakres 14,75–19,75 s). To nie przyczyna.

### B2. Porównanie A/B/C na CLIP_003 i zgodność z oficjalnym MuseTalk 1.5

Przegląd kodu wykazał, że worker odpowiada oficjalnemu potokowi w zakresie:
- latentów VAE: wejście w połowie zamaskowane oraz referencja, 8 kanałów;
- cech Whisper-tiny (`get_whisper_chunk`, padding 2/2);
- `PositionalEncoding` i UNet z timestep 0;
- dekodowania do BGR i kolejności RGB/BGR.

Jedyna różnica to kadrowanie twarzy: MTCNN zamiast landmarków DWPose/mmpose. mmpose nie jest zainstalowany, a instalacja modeli była zabroniona, więc pełnej oficjalnej inferencji nie wykonano.

Warianty z kadrowaniem emulującym landmarki (`lipsync/ab/`) dały **gorsze** otwarcie ust: 0,0019 wobec 0,0038 dla MTCNN. Test wrażliwości na audio (`audio_sensitivity_fp16.jpg`, `audio_amp.jpg`) pokazuje, że model reaguje na wokal (cisza 0,001, wokal 0,004), ale słabo. Wzmocnienie cech Whisper niewiele zmienia.

**Wniosek co do przyczyny:**
- Główna przyczyna to **ograniczenie modelu na tym materiale**: mała twarz (72–221 px), mikrofon tuż pod ustami, baza LTX już ze śpiewającymi ustami.
- Problem pogarszały **błędy workera i rejestracji**: niszczący kompozyt, ignorowana referencja i automatyczna akceptacja.
- Do tego dochodził **błąd montażu** opisany w B5.
- Dane wejściowe (audio i wyrównanie) są poprawne.

### B3. Poprawki workera (`src/lipsync/worker.py`)

- `imread_unicode()` (`np.fromfile` + `cv2.imdecode`) zastępuje `cv2.imread`. Jedyne inne użycie, w `scripts/consistency_test.py`, też poprawiono.
- `ReferenceFaceError`: brak pliku, nieczytelny obraz albo brak twarzy na referencji przerywa zadanie danego klipu jako `clip_error`. Błąd nie jest ignorowany. Wynik bez referencji jest możliwy tylko przy jawnym `allow_no_reference`.
- Klucz cache śledzenia `v3_ref_unicode` unieważnia tracki policzone bez tożsamości.
- Nowy domyślny kompozyt `blend_mode="mouth"`: tylko maska warg i wnętrza ust (BiSeNet 11/12/13, dolne 3/5 twarzy), poszerzona eliptycznie i wtapiana. Mikrofon i podbródek pozostają z bazy. Poprzedni tryb `jaw` jest nadal dostępny.
- Metadane zapisują `target_face_ref`, sumę SHA-256, wersję referencji, `reference_identity_used` i `blend_mode`.
- `Orchestrator._vocalist_reference()` bierze **aktualnie zaakceptowaną** referencję wokalisty z rejestru obrazów: zaakceptowany master, potem ¾, potem inne, na końcu referencje z banku. Nie zakłada `v001`. Brak referencji zapisuje błąd Lip-Sync klipu i pomija go.

### B4. QC mierzy rzeczywistą geometrię ust (`src/lipsync/qc.py`)

`evaluate_mouth_animation()` liczy dla używanego zakresu klatek:
- udział klatek z realnie zmienionym obszarem ust (powyżej max(3, 2,5 × szum tła); próg ≥ 50%);
- otwarcie ust w klatkach z aktywnym wokalem względem bazy;
- ruch ust w trakcie wokalu (średnie |Δ wysokości otwarcia|; próg 0,006);
- korelację otwarcia ust z obwiednią wokalu (±200 ms);
- najdłuższą przerwę śledzenia i skuteczność detekcji.

Wynik ma cztery stany:

| Stan | Znaczenie | Automatyczny wybór |
|---|---|---|
| `inference_completed` | inferencja wykonana | – |
| `mouth_animation_detected` | animacja ust potwierdzona | tak |
| `manual_review` | wynik wymaga oceny człowieka | **nie** |
| `sync_error` | usta statyczne lub niezmienione podczas śpiewu | **nie**, `qc.pass=False` |

Rejestracja (`src/videogen/assets.py`) wybiera wersję MuseTalk automatycznie tylko przy `auto_accept`. W pozostałych przypadkach wersja trafia do alternatyw z flagą `lipsync_review_pending`, a ujęcie ma status „review” zamiast „stale”.

Zbiorcza akceptacja ujęć i eksport nie przepuszczają ujęć oczekujących na przegląd. Gdy użytkownik ręcznie wybierze sprawdzoną wersję, flaga znika, a decyzja zapisuje się w `lipsync.manual_review`. Wybór nie oznacza akceptacji.

Ponowna kwalifikacja dotychczasowych v002 nowym QC (`lipsync/requalify_v002.json`):

| Klip | Status | Zmienione klatki | Usta otwarte przy wokalu (MuseTalk / baza) | Korelacja z wokalem |
|---|---|---|---|---|
| CLIP_003 | manual_review | 100% | 48% / 81% | 0,12 |
| CLIP_005 | manual_review | 72% | 32% / 42% | 0,31 |
| CLIP_010 | manual_review | 98% | 74% / 90% | 0,42 |
| CLIP_012 | **sync_error** | 31% | 36% / 45% | −0,01 |
| CLIP_013 | manual_review | 95% | 78% / 76% | 0,65 |
| CLIP_018 | manual_review | 99% | 57% / 100% | 0,30 |
| CLIP_019 | **sync_error** | 36% | 46% / 62% | 0,27 |
| CLIP_022 | manual_review | 86% | 75% / 80% | 0,03 |
| CLIP_024 | **sync_error** | 10% | 89% / 91% | −0,21 |

Żaden z dziewięciu wyników nie zostałby dziś przyjęty automatycznie.

### B5. Montaż: CLIP_003, 005 i 018 znikały z eksportu

Przyczyna jest w `src/editing/planner.py`. Przy intensywności montażu ≠ 0,5 planner P6 dzielił oś na nowe cięcia i zachowywał ujęcie wokalne tylko wtedy, gdy nowe cięcie mieściło się w ujęciu bazowym. W pozostałych przypadkach slot dostawał inny klip, czyli przebitkę.

Poprawka:
- Ujęcia wokalne P3 z `audio_locked` i `lipsync_required` są **kotwicami** (`vocal_anchor`), których planner nie przecina ani nie podmienia.
- `lipsync_coverage()` porównuje zaplanowany i użyty czas śpiewu.
- Brakujące ujęcia zgłaszane są jako konflikt `vocal_shots_dropped`.
- Klucz cache P6 zawiera rewizję plannera. Plan z 1.0.13 bez `lipsync_coverage` lub z brakami jest przeliczany (bez generowania obrazów i wideo).

Wynik dla trybów script 0,5 / 0,98, dynamic 0,98, calm 0,2 i standard 0,7: **9 z 9 klipów i 35,75 s śpiewu na osi**, 0 błędów osi czasu.

Weryfikacja renderera: `src/postprocess/engine.py::verify_render_inputs()` porównuje faktyczne wejście FFmpeg (`segment.src_path` lub `bundle.clip_paths`) z wybraną wersją Lip-Sync każdego ujęcia wokalnego. Wynik jest logowany jako `export.lipsync` i zapisywany w rekordzie eksportu (`lipsync_render_check`).

### B6. Test końcowy: rzeczywisty eksport P6/P7 10–20 s (kopia projektu)

Skrypt `reports/1_0_14_evidence/_export_test.py` uruchamia pełną ścieżkę `Orchestrator.run_edit(default_edit_settings, range_seconds=(10, 20))`.

| Eksport | CLIP_003 – wybrana wersja | Wejście renderera | Śpiew w zakresie | Zgodność | Sync A/V | Czas |
|---|---|---|---|---|---|---|
| Przed | `CLIP_003_v002` (stary MuseTalk, kompozyt jaw) | `assets/videos/CLIP_003_v002.mp4` | 3,833 s | tak | tak | 24,9 s |
| Po | `CLIP_003_v003` (= v1014, kompozyt mouth, referencja `CHAR_81_master_v001`) | `assets/videos/CLIP_003_v003.mp4` | 3,833 s | tak | tak | 24,8 s |

Przebieg rejestracji v1014: QC = `manual_review`. Wersja **nie** została wybrana automatycznie (`lipsync_review_pending=CLIP_003_v003`). Do testu wybrano ją ręcznie, symulując decyzję użytkownika po przeglądzie.

Materiały porównawcze (lokalne, nie do publikacji):
- `projects/…_T1014/exports/T1014_before_10-20s.mp4` i `T1014_after_10-20s.mp4` – film z oryginalną muzyką;
- `projects/…_T1014/exports/T1014_CLIP003_mouth_zoom_before_after.mp4` – zbliżenie ust przed i po, obok siebie, z oryginalnym dźwiękiem;
- `reports/1_0_14_evidence/export/clip003_export_mouth_sheet.jpg` – klatki co 0,35 s z gotowego filmu;
- `reports/1_0_14_evidence/lipsync/clip003_ABC_mouth.jpg` – A (baza), B (v002) i C (v1014).

**Ocena wyniku:**
- **Poprawiony kompozyt jest widoczny w gotowym filmie.** W v002 na mikrofonie pojawiała się rozmyta tekstura skóry (14,80, 15,15 i 16,20 s). W v1014 mikrofon i podbródek pozostają nienaruszone, a tożsamość pochodzi z właściwej referencji.
- **Wyraźnej animacji śpiewu sterowanej wokalem nie potwierdzono.** Usta otwierają się w 50% klatek z wokalem wobec 81% w bazie LTX. Pole otwarcia to 0,003 wobec 0,0099, a korelacja z wokalem wynosi 0,03. Zmienność ust widoczna w filmie pochodzi głównie z bazowego klipu LTX.

Zgodnie z poleceniem **pozostałych klipów MuseTalk nie przetworzono ponownie**, bo poprawa widocznego śpiewu nie została potwierdzona. Stan jest uczciwie oznaczony: wszystkie wyniki MuseTalk wymagają przeglądu albo są błędem synchronizacji. System nie przyjmie ich już automatycznie, a eksport nie gubi ujęć wokalnych.

**Rekomendacja.** Na tym materiale (twarz ok. 100 px w kadrze 448×832, mikrofon przy ustach) bazowe ujęcia LTX śpiewają wiarygodniej niż MuseTalk 1.5. Lepszy wynik może dać:
- baza z większą twarzą: plan średni lub zbliżenie, mikrofon niżej lub z boku;
- ewentualnie pełne kadrowanie DWPose, co wymaga zgody na instalację mmpose/DWPose do `environments\musetalk`.

Do decyzji użytkownika, dla każdego ujęcia: wersja MuseTalk, baza LTX (świadome zrzeczenie się Lip-Sync) albo przebitka.

---

## Testy

- `tests/test_1_0_14_bank_lipsync_montage.py` (nowy):
  - werdykt QC: statyczne usta → brak automatycznej akceptacji; niezmienione klatki → błąd; `merge_animation_verdict` przy `sync_error` daje `pass=False`;
  - fallback banku: udział 0% nie blokuje; zespół projektu zastępuje brakujące referencje zespołu z banku; brak jakiejkolwiek definicji zespołu nadal blokuje;
  - przegląd ręczny: niezweryfikowana wersja czeka na decyzję, a ręczny wybór zdejmuje flagę i nie akceptuje ujęcia;
  - `imread_unicode` na ścieżce z polskimi znakami (w środowisku `musetalk`).
- Pełny zestaw `python -m unittest discover -s tests`: **35 testów OK** (1 pominięty w `.venv310`, bo nie ma tam OpenCV). Ten test przechodzi w `environments\musetalk`.
- Testy integracyjne na kopii projektu:
  - `_gui_bank_test.py`: GUI offscreen, zapis i ponowne otwarcie;
  - `_bank_matrix.py`: 36 kombinacji;
  - `_plan_test.py`: tryby montażu;
  - `_export_test.py`: rzeczywisty P6/P7.

## Uwagi i rzeczy otwarte

- `production.json` i `director/work/state.json` kopii zostały zmienione przez test GUI na `use_clip_bank=True`, udział 100%. Kopie zapasowe: `reports/1_0_14_evidence/_production_backup.json`, `_dirstate_backup.json`.
- Plan Reżysera kopii (v002) powstał przy wyłączonym banku. Aby użyć 21 klipów z banku, trzeba przeliczyć montaż Reżysera. Ten krok jest deterministyczny i nie generuje obrazów, ale zmienia plan, dlatego nie wykonano go na zaakceptowanym planie.
- W projektach z 1.0.13 wersje MuseTalk v002 zostały automatycznie wybrane i mają `lipsync_status=None`, więc są traktowane jako gotowe. Proponowana migracja: jednorazowa ponowna kwalifikacja (jak `lipsync/_requalify.py`) i przeniesienie wyników `sync_error` / `manual_review` do przeglądu.
- Zapisów na C: nie było; wszystkie procesy startowały przez `import src`, a potomne z `paths.child_env()`.
- Materiały z eksportu (twarz postaci, muzyka) są prywatne i nie są dodawane do repozytorium.
