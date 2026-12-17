# VClipMk 1.0.20 — zgodność storyboardu z filmami, absolutna synchronizacja Lip-Sync (LTX A2V), różnorodność A2V

Data: 2026-12-17 · Projekt testowy: `02 Kiedy umrę_ kochanie_2026-06-05_01_fdb0067d_20261217_1036` (testy wyłącznie na kopiach `…_t1020` (montaż/eksport), `…_t1020c` (podmiana obrazu), `…_t1020d` (rozkład obrazów A2V i nowe ujęcia)). Oryginał projektu nie był zmieniany. P1–P3 nie były powtarzane, żadne modele nie zostały pobrane, Ollama nie była używana ani zmieniana. Wszystkie zapisy w `J:\VClipMk`.

Dowody: `reports/1_0_20_evidence/` (pliki `_private_*` zawierają kadry z obrazami zespołu i **nie** są publikowane w repozytorium).

## 1. Storyboard → wideo: dlaczego podmienione i zaakceptowane obrazy nie trafiały do filmów

### Rzeczywista przyczyna (odtworzona na kopii przed poprawką — `stale_scenario_before.json`)

1. Podmiana obrazu (`replace_image`) i akceptacja zmieniały tylko `image_assets.json`. Film zbudowany ze starej klatki dalej miał `status=approved, accepted=true` w `video_assets.json`.
2. Wykrycie zmiany (`mark_if_source_changed`, porównanie SHA-256) działało **wyłącznie** przy uruchomieniu kolejki P5 (`runner.load_queue`). Dopóki P5 nie ruszyło, nic nie wiedziało o zmianie.
3. `shot_items` pokazywał ujęcie jako „zaakceptowane”, a dla ujęcia A2V dodatkowo `lipsync=done`, `stale=false` (warunek `not ls_done` wyłączał porównanie SHA dla wykonanego Lip-Sync).
4. `pending_a2v()` / `check_pending_lipsync()` uznawały ujęcie A2V za gotowe, bo sprawdzały tylko powiązanie z czasem utworu (`bound_to`), nie obraz startowy.
5. Eksport (P6/P7) brał `chosen` film bez żadnej kontroli źródła → stary `CLIP_003_v001` i `CLIP_016_v001` w teledysku.

Stan przed poprawką po podmianie CLIP_003 (zwykłe ujęcie) i CLIP_016 (A2V): filmy `approved/accepted`, `shot_items` = `accepted`, `pending_a2v = []`, `check_pending_lipsync = []`, eksport używa `CLIP_003_v001.mp4`, `CLIP_016_v001.mp4`.

W samym projekcie testowym wszystkie filmy odpowiadały w chwili analizy swoim aktualnym klatkom (porównanie SHA + arkusz pierwszych klatek `_private_before_first_frames.jpg`); ręcznie importowane referencje postaci nie były użyte przez żadną klatkę startową. Problem ujawniał się przy każdej późniejszej zamianie obrazu.

### Poprawka

- `src/imagegen/assets.py` — każda zmiana wybranego obrazu slotu `clip:<ID>:start` (wybór wersji, import, nowa wersja) wywołuje `VideoAssetStore.mark_start_image_changed` (po zakończeniu transakcji, poza blokadą obrazów).
- `src/videogen/assets.py` — `mark_start_image_changed` porównuje `start_frame_sha256` filmu z SHA-256 nowego obrazu (plik + `*_video.png`). Film z innego obrazu: `needs_update`, akceptacja cofnięta, `source_changed{kind=start_image, image_sha256, video_source_sha256}`, wpis w historii. Przywrócenie obrazu, z którego film powstał, przywraca film (status i akceptacja z wersji). Zablokowany klip zachowuje blokadę, ale jest oznaczony. Historia wersji filmów i obrazów nie jest usuwana.
- `src/videogen/currency.py` (nowy) — jedno źródło prawdy: `clip_currency` / `stale_clips` (SHA obrazu vs. rzeczywiste źródło filmu; materiał z Banku klipów i ujęcia proceduralne pominięte).
- `src/production/state.py` — `shot_items`: film z innego obrazu jest „nieaktualny” także dla wykonanego A2V (status `stale`, `start_image_changed`, powód po polsku).
- `src/production/orchestrator.py` — `pending_a2v` liczy ujęcie A2V jako gotowe tylko, gdy jest aktualne względem obrazu; `check_current_sources` przed planem P6 i po nim blokuje eksport (podgląd tylko ostrzega).
- `src/editing/renderer.py` / `src/postprocess/engine.py` — `export_guard` przed renderem (P6 i P7) ponownie sprawdza nieaktualne źródła — eksport nie użyje starego filmu, nawet z pominięciem orkiestratora.

### Wynik po poprawce (`stale_scenario_after.json`, kopia `…_t1020c`)

| | przed | po |
|---|---|---|
| CLIP_003 / CLIP_016 film po podmianie obrazu | `approved`, zaakceptowany | `needs_update`, akceptacja cofnięta (od razu, bez P5) |
| `shot_items` | `accepted` / A2V `done` | `stale` / A2V `pending` |
| `pending_a2v`, `check_pending_lipsync` | `[]` | `["CLIP_016"]` |
| etap „Ujęcia” | `needs_update` dopiero po P5 | `needs_update` od razu |
| eksport | używa `CLIP_003_v001`, `CLIP_016_v001` | **zablokowany**: „film CLIP_003_v001 ≠ obraz CLIP_003_start_v002; CLIP_016 (film CLIP_016_v001 ≠ obraz CLIP_016_start_v002)” — w orkiestratorze i w rendererze |

Pozostałe klipy i ręczne obrazy pozostały nietknięte; P5 (`select`) wybiera do ponownego wygenerowania tylko CLIP_003 i CLIP_016.

## 2. Absolutna synchronizacja Lip-Sync (LTX A2V)

### Model

Ujęcie A2V powstaje z fragmentu wokalu od `lipsync.audio_start_s` oryginalnego utworu (`offset_ms` przesuwa tylko audio warunkujące i jest świadomą korektą zapisaną w ujęciu). Klatka `k` ujęcia należy do czasu utworu `audio_start_s + k/24`. W montażu każde ujęcie pokazujące ten film jest nieruchomą kotwicą:

`start_ujęcia − source_in/fps = audio_start_s` (|błąd| ≤ 1 klatka), prędkość 1,0, zakres źródła w granicach ujęcia A2V, bez cichego przycinania.

### Znalezione ryzyka (przed poprawką)

Na tym projekcie macierz planu (tryby script/dynamic × intensywność 0–100 % × przejścia) dawała 0 klatek dryfu (`sync_matrix_before.json`), a pomiar istniejącego eksportu — 0 klatek na 7 ujęciach A2V i 0 ms przesunięcia audio (`measure_before_export_i0.json`). Rzeczywiste źródła rozjazdu znalezione w kodzie:

- selektor (`select_segments_for_shots`) **po cichu przycinał** `source_in` do zakresu ujęcia (tylko flaga `lipsync_needs_resync`) — obraz przesuwał się względem wokalu;
- planer pomijał kotwice wokalne przecinające granicę sceny (cała kotwica wypadała i jej zakres dostawał przebitki);
- GUI montażu: przeciągnięcie cięcia zmieniało początek ujęcia A2V bez zmiany `source_in`, a pole prędkości i ręczny zakres źródła działały także na ujęciach A2V;
- brak końcowej walidacji synchronizacji przed eksportem.

### Poprawka

- `src/editing/sync_verify.py` (nowy): `anchors_from_assets`, `take_coverage`, `fit_anchors` (głowa/ogon poza ujęciem A2V przechodzi do sąsiedniej przebitki — przesuwa się cięcie, nigdy obraz), `lock_anchors`, `validate_plan`, `validate_render_graph` (buduje **ten sam** graf FFmpeg co renderer i odczytuje `trim=start_frame`, uchwyty przejść, `setpts`), `measure_render_sync` (dopasowanie klatek wyrenderowanego pliku do klatek ujęcia A2V, dryf d∈[−6, 6]), `measure_audio_offset` (korelacja audio eksportu z oryginałem).
- `planner.build_editing_plan`: kotwice przecinające granice scen zostają (część w każdej scenie); po zbudowaniu ujęć (każdy tryb, także „zgodnie ze scenariuszem”) `fit_anchors` + `lock_anchors`.
- `selector`: ujęcie A2V zawsze z osi utworu (także zablokowane/ręcznie przycięte), bez cichego przycinania; wyjście poza ujęcie oznaczone i blokowane przez walidację.
- GUI `editing_tab`: przeciąganie cięcia ograniczone do zasięgu ujęcia A2V i z ponownym zakotwiczeniem; ręczny zakres i prędkość na ujęciu A2V są odrzucane (komunikat w pasku stanu).
- Eksport: `renderer.export_guard` (plan + graf FFmpeg; dla P7 — przez mapę segmentów postprocessu) przed renderem i `measure_after_render` po renderze — każda pewna niezgodność > 1 klatki zatrzymuje eksport z komunikatem; wynik w rekordzie eksportu (`a2v_sync`).

### Macierz planu po poprawce (`sync_matrix_after.json`)

Tryby `script` i `dynamic` × intensywność 0/25/50/75/100 % × przejścia wył./wł. (20 planów, 47–164 ujęć): we wszystkich 7 ujęć A2V, `plan_pass` i `ffmpeg_pass` = prawda, maks. błąd 0,001 kl. (zaokrąglenie czasu), 0 filtrów prędkości na kotwicach, **identyczne** pozycje kotwic: CLIP_016 89 kl., CLIP_018 60, CLIP_019 88, CLIP_021 67, CLIP_023 91, CLIP_025 117 (razem 512 kl.) niezależnie od intensywności — zmienia się wyłącznie montaż między kotwicami.

### Rzeczywiste eksporty 0/25/50/75/100 % (`export_matrix.json`)

Ścieżka: `orchestrator.run_edit` (P6 plan → P7 NVIDIA VSR 448×832→480×854 → FFmpeg `hevc_nvenc`) na kopii `…_t1020`, istniejące filmy, 24 kl./s. Kolumna „FFmpeg” = `trim=start_frame` odczytany z rzeczywistego grafu filtrów (przez mapę segmentów P7); „pomiar” = dopasowanie klatek pliku wynikowego do klatek ujęcia A2V (zakres ±6 kl., pewność = MSE drugiego najlepszego / najlepszego); audio = korelacja ścieżki eksportu z oryginałem w oknach 35 s, 84 s, 129 s.

| intensywność | przejścia | ujęć | ujęć A2V | plan (maks. błąd) | FFmpeg (maks. błąd, filtry prędkości) | pomiar w pliku (dryf, min. pewność) | audio [ms] | czas |
|---|---|---|---|---|---|---|---|---|
| 0 % | nie | 47 | 7 | sprawdzony przed P7¹ | OK (0.001 kl., 0) | 0 kl. (19.3) | 0.0, 0.0, 0.0 | 88.9 s |
| 25 % | nie | 53 | 7 | sprawdzony przed P7¹ | OK (0.001 kl., 0) | 0 kl. (19.3) | 0.0, 0.0, 0.0 | 104.2 s |
| 50 % | nie | 67 | 7 | sprawdzony przed P7¹ | OK (0.001 kl., 0) | 0 kl. (19.3) | 0.0, 0.0, 0.0 | 78.4 s |
| 75 % | nie | 70 | 7 | sprawdzony przed P7¹ | OK (0.001 kl., 0) | 0 kl. (19.3) | 0.0, 0.0, 0.0 | 99.6 s |
| 100 % | nie | 89 | 7 | sprawdzony przed P7¹ | OK (0.001 kl., 0) | 0 kl. (19.3) | 0.0, 0.0, 0.0 | 108.1 s |
| 0 % | tak | 47 | 7 | sprawdzony przed P7¹ | OK (0.001 kl., 0) | 0 kl. (19.2) | 0.0, 0.0, 0.0 | 79.6 s |
| 50 % | tak | 67 | 7 | OK (0.001 kl.) | OK (0.001 kl., 0) | 0 kl. (14.6) | 0.0, 0.0, 0.0 | 82.7 s |
| 100 % | tak | 89 | 7 | sprawdzony przed P7¹ | OK (0.001 kl., 0) | 0 kl. (16.3) | 0.0, 0.0, 0.0 | 86.8 s |

¹ Plan P6 był sprawdzany przez `export_guard` przed etapem GPU (blokada przy błędzie), ale jego wynik trafiał do rekordu eksportu dopiero po poprawce zapisanej w trakcie testów — eksport 50 % z przejściami wykonany już z nią pokazuje `plan_pass = true`, 0,001 kl.

Pozycje kotwic w każdym z 8 eksportów identyczne (klatki osi 24 kl./s → `source_in`): CLIP_016 812–901 → 0, CLIP_018 1408–1468 → 0, CLIP_019 1695–1783 → 0, CLIP_021 1992–2059 → 0, CLIP_023 2787–2832 → 0 i 2832–2878 → 45 (cięcie w środku ujęcia A2V kontynuuje ten sam film od klatki 45), CLIP_025 3079–3196 → 0. Zmienia się tylko liczba i położenie cięć między kotwicami (47 → 89 ujęć). Maksymalny dryf: **0 klatek** we wszystkich ujęciach A2V, bez kumulacji (pierwsze i ostatnie ujęcie A2V mają ten sam wynik), przesunięcie audio 0 ms.

Rzeczywiste parametry FFmpeg odczytane z grafu filtrów (plan `dynamic` 100 % z przejściami, 164 ujęcia, `sync_matrix_after.json` → `ffmpeg_rows`):

| ujęcie | klip | wejście FFmpeg | trim | filtr prędkości | klatka osi | klatka ujęcia A2V na starcie | czas utworu tej klatki | błąd [kl.] |
|---|---|---|---|---|---|---|---|---|
| SHOT_031 | CLIP_016 | CLIP_016_v001.mp4 | `trim=start_frame=0:end_frame=91` | brak | 812 | 0 | 33,8333 s | 0,001 |
| SHOT_054 | CLIP_018 | CLIP_018_v001.mp4 | `trim=start_frame=0:end_frame=62` | brak | 1408 | 0 | 58,6667 s | −0,001 |
| SHOT_065 | CLIP_019 | CLIP_019_v001.mp4 | `trim=start_frame=0:end_frame=96` | brak | 1695 | 0 | 70,625 s | 0 |
| SHOT_075 | CLIP_021 | CLIP_021_v001.mp4 | `trim=start_frame=0:end_frame=69` | brak | 1992 | 0 | 83,0 s | 0 |
| SHOT_106 | CLIP_023 | CLIP_023_v001.mp4 | `trim=start_frame=0:end_frame=47` | brak | 2787 | 0 | 116,125 s | 0 |
| SHOT_107 | CLIP_023 | CLIP_023_v001.mp4 | `trim=start_frame=45:end_frame=93` | brak | 2832 | 45 | 118,0 s | 0 |
| SHOT_116 | CLIP_025 | CLIP_025_v001.mp4 | `trim=start_frame=0:end_frame=119` | brak | 3079 | 0 | 128,2917 s | −0,001 |

(`end_frame` obejmuje uchwyt przejścia za ujęciem; błąd 0,001 kl. to zaokrąglenie `audio_start_s` do 4 miejsc.) W eksportach P7 renderer czyta segmenty VSR; `validate_render_graph` mapuje ich `trim` przez pozycje segmentów z powrotem na klatki ujęcia A2V — wynik identyczny (kolumna FFmpeg w tabeli eksportów).

Test negatywny (`export_guard_negative.json`, bez renderu): ujęcie CLIP_019 przesunięte o +3 kl. źródła, przyspieszone do 1,1× lub przycięte poza koniec ujęcia A2V → eksport **zablokowany** z komunikatem (np. „SHOT_021 (CLIP_019): przesunięcie −3.00 kl. względem audio”); plan bez zmian przechodzi.

Pomiar dla eksportu z interpolacją klatek (np. 48 kl./s) liczy pozycję w ujęciu A2V z proporcji kl./s (sprawdzone syntetycznie: znane przesunięcia 0/1/2/3 kl. wykryte dokładnie przy 24, 30 i 48 kl./s; test jednostkowy).

## 3. Różnorodność A2V (GothicMetal)

### Stan przed (rzeczywiste wejścia sześciu klipów A2V)

Klipy CLIP_016, 018, 019, 021, 023, 025 (koncert, wokalistka CHAR_81, projekt 9:16) używały tylko dwóch obrazów naprzemiennie: `dafc022e92` (016, 019, 023) i `e93918af42` (018, 021, 025) — a te dwa to niemal ten sam kadr (dHash różni się o kilka bitów). `pick` filtrował po dokładnej orientacji, więc koncertowe obrazy 16:9 `60693f9460` i `95fc3c2104` nigdy nie były brane pod uwagę. Wszystkie ujęcia miały tę samą frazę kamery „Static or very slow camera”.

### Poprawka

- `src/clipbank/a2v_faces.py` (nowy, środowisko ComfyUI, YuNet 2023mar już obecny w `models/qc`): dla każdego obrazu banku ramka twarzy, kąciki ust, dHash 64-bit i okno kadru dla drugiej orientacji (tylko gdy twarz i usta mieszczą się z marginesem 4 %). Wynik zapisany w `a2v_start.json` (`analysis`, związany z SHA-256 obrazu). GothicMetal: 8/8 twarzy; koncert 16:9 → kadr 9:16 `[445, 0, 426, 756]`; obrazy 9:16 nie dają bezpiecznego kadru 16:9.
- `a2v_images.compatible / distribute`: zgodność = ten zespół, ten wokalista, płeć, miejsce (koncert/studio), orientacja własna albo kadr wokół twarzy; bliźniacze obrazy łączone w „wygląd” (dHash ≤ 10 bitów). Rozkład w kolejności osi czasu: najmniej użyty obraz i wygląd, nigdy ten sam obraz ani — gdy to możliwe — ten sam wygląd w sąsiednich ujęciach; obrazy wybrane ręcznie / własne są zachowane i liczone.
- Orkiestrator: `apply_a2v_start_images` uzupełnia tylko brakujące klatki (bez dawnego `ValueError` „nie odpowiada aktualnemu planowi” — istniejące i ręczne obrazy zostają), `redistribute_a2v_start_images` (przycisk „Rozłóż obrazy A2V równomiernie”), `a2v_bank_candidates` + `choose_a2v_bank_image` (przycisk „Obraz z banku…” w storyboardzie: miniatury, kadr, użycie, ostrzeżenie o sąsiednim ujęciu). Kadr powstaje przez FFmpeg w `projekt\work\a2v_crops` i trafia do historii slotu jako nowa zaakceptowana wersja; film ze starego obrazu automatycznie dostaje `needs_update` (część 1).
- Ruch kamery: `A2V.camera_moves` — statyczna / dojazd / z ręki / odjazd / dryf boczny / łuk, rotacja bez powtórzeń obok siebie (ręczne nadpisanie `a2v_camera` respektowane). Ujęcia wykonane starym promptem nie są unieważniane samą zmianą promptu (`legacy_prompt_sha256`).

### Wynik (`a2v_redistribution.json`, kopia `…_t1020d`)

| klip | przed (bank SHA) | po | wygląd | kadr | film |
|---|---|---|---|---|---|
| CLIP_016 | dafc022e92 | dafc022e92 | A | — (9:16) | aktualny, bez zmian |
| CLIP_018 | e93918af42 | 60693f9460 | B | 426×756 | `needs_update` |
| CLIP_019 | dafc022e92 | e93918af42 | A | — | `needs_update` |
| CLIP_021 | e93918af42 | 95fc3c2104 | B | 426×756 | `needs_update` |
| CLIP_023 | dafc022e92 | dafc022e92 | A | — | aktualny, bez zmian |
| CLIP_025 | e93918af42 | 60693f9460 | B | 426×756 | `needs_update` |

Wykorzystane 4 z 4 zgodnych obrazów (użycia 2/2/1/1 — różnica ≤ 1), na przemian dwa różne wyglądy, żadnych dwóch identycznych klatek obok siebie. Drugie uruchomienie: 0 zmian. Ręczny wybór (CLIP_023 → `e93918af42`) przetrwał kolejny rozkład. Ruchy kamery: 016 statyczna, 018 dojazd, 019 z ręki, 021 odjazd, 023 dryf boczny, 025 łuk.

### Nowe ujęcia potwierdzające użycie podmienionego obrazu (LTX-2.5 A2V, 480p, przez `orchestrator.run_shots`)

| ujęcie | obraz (bank → wersja klatki) | `start_frame_sha256` filmu | MSE 1. klatki vs nowy / stary obraz | twarz / usta w kadrze | QC |
|---|---|---|---|---|---|
| CLIP_018_v002 (pierwszy prompt „push-in”) | 60693f9460, kadr 426×756 → `CLIP_018_start_v002` `523fdc1413…` | `523fdc1413…` (= obraz) | 232 / 1751 | 121/121, ale twarz 218→493 px (×2,26) | ostrzeżenie: dryf ΔE 33,6, DINO 0,46 |
| **CLIP_018_v003** (ruch umiarkowany) | j.w. | `523fdc1413…` (= obraz) | 232 / 1749 | 121/121, szer. twarzy ×0,96 | bez ostrzeżeń |
| **CLIP_019_v002** (z ręki) | e93918af42 → `CLIP_019_start_v002` | `e93918af42…` (= obraz) | 243 / 267 (stary obraz to bliźniak) | 121/121, ×0,96 | bez ostrzeżeń |

Kotwice bez zmian (`audio_start_s` 58,6667 s i 70,625 s), fragmenty wokalu jak w v001. Pierwsza wersja ruchu („very slow push-in”) okazała się dla LTX zbyt silna (skończyła się na zbliżeniu ust), więc opisy ruchu zostały przepisane na „ledwie zauważalny”, z kadrem pół-zbliżenia przypiętym do obrazu startowego; dopiero ta wersja trafiła do wydania. Czas generowania: 51 s inferencji / ~60 s na ujęcie.

## 4. Testy

- `tests/test_1_0_20_storyboard_a2v_sync.py` (11 testów, bez GPU): unieważnienie i przywrócenie filmu po zmianie obrazu, kotwice (trim/prędkość ignorowane, walidator odrzuca dryf / prędkość / wyjście poza ujęcie, cięcie przesuwa się zamiast obrazu, ta sama kotwica przy każdej pozycji cięcia), równomierny rozkład bez sąsiednich powtórzeń i bliźniaków, obrazy stałe, kadr wokół twarzy, rotacja ruchu kamery.
- Testy 1.0.15 / 1.0.16 dostosowane do nowego rozkładu (4 zgodne obrazy zamiast 2; obraz z kadru porównywany przez `a2v_bank_sha256`).
- Pełny zestaw `python -m unittest discover -s tests`: **88 testów OK** (2 pominięte — wymagają lokalnych danych), w tym test pomiaru dryfu przy 24 i 48 kl./s.
- GUI (offscreen, `gui_a2v_dialog_check.json`): dialog „Obraz z banku…” dla CLIP_021 pokazuje 4 obrazy z kadrem, użyciem i ostrzeżeniem „jak sąsiednie ujęcie”; wybór trafia do `choose_a2v_bank_image`.

## 5. Uwagi i ograniczenia

- Oryginalny projekt nie został zmieniony: rozkład obrazów A2V w nim jest nadal dafc/e939 naprzemiennie, a jego filmy są aktualne. Zmiana nastąpi dopiero po „Rozłóż obrazy A2V równomiernie” (storyboard) — wtedy 4 ujęcia A2V dostaną `needs_update` i „Generuj brakujące” / „Ponów Lip-Sync” wygeneruje je ponownie (~60 s na ujęcie w 480p).
- Kadr 9:16 z obrazu 16:9 ma 426×756 px: przy 480p (448×832) to powiększenie ≈1,05×, przy 720p ≈1,7×.
- Na końcu nowego CLIP_018_v003 wokalistka unosi dłoń obok twarzy (usta widoczne w 121/121 klatkach, QC bez ostrzeżeń) — to zachowanie modelu, nie skutek kadru.
- Kopie testowe (`…_t1020`, `…_t1020c`, `…_t1020d`, `…_t1020s`) zostały w `projects\` do wglądu (eksporty `matrix_i*.mp4`, nowe ujęcia A2V); można je usunąć — pochodzą wyłącznie z tych testów.

## 6. Ograniczenia zapisu na J:

Nowe kody: `import src` (strażnik zapisu), procesy potomne (ComfyUI, analiza twarzy, FFmpeg) z `paths.child_env()`. Kadry A2V w katalogu projektu (`work\a2v_crops`), analiza w indeksie banku (`ClipBank\bands\gothicmetal\a2v_start.json`; kopia sprzed zmiany: `reports/1_0_20_evidence/_a2v_start_backup.json`). Brak nowych zależności, modeli i zapisów poza `J:\VClipMk`.

## 7. Pliki

Nowe: `src/videogen/currency.py`, `src/editing/sync_verify.py`, `src/clipbank/a2v_faces.py`, `tests/test_1_0_20_storyboard_a2v_sync.py`. Zmienione: `src/imagegen/assets.py`, `src/videogen/assets.py`, `src/videogen/plan.py`, `src/videogen/runner.py`, `src/production/state.py`, `src/production/orchestrator.py`, `src/editing/planner.py`, `src/editing/selector.py`, `src/editing/renderer.py`, `src/postprocess/engine.py`, `src/clipbank/a2v_images.py`, `src/clipbank/integrate.py`, `src/lipsync/a2v.py`, `src/gui/editing_tab.py`, `src/gui/production_view.py`, `src/__init__.py` (1.0.20), `README.md`, testy 1.0.15 / 1.0.16.
