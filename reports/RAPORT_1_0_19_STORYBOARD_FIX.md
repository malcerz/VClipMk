# VClipMk 1.0.19 — naprawa blokady storyboardu na 56%

Data: 2026-12-17 · gałąź `main` · poprzednia wersja 1.0.18

## Zgłoszenie

Projekt `02 Kiedy umrę_ kochanie_2026-06-05_01_fdb0067d_20261217_1036`. Log z 10:47:55–10:49:48 pokazuje, że worker storyboardu zakończył się kodem 0. Powstały po 3 warianty CHAR_01, CHAR_02, LOC_01, PROP_01 i PROP_02, wszystkie z QC PASS. GUI stało na 56% i pokazywało „Brak obrazu”, a w komunikacie czekało na akceptację pięciu referencji.

## Rzeczywisty stan projektu (przed naprawą, tylko odczyt)

| Element | Stan |
|---|---|
| `assets/image_assets.json` | 30 slotów. 8 zaakceptowanych: CHAR_81, LOC_81 i 6 klatek A2V z banku. 5 referencji głównych ma status `generated`, `chosen = *_v001` (wstępny wybór „najwyższy wynik QC (do akceptacji)”) i `versions = [v001, v002, v003]`, wszystkie z QC `pass: true` i wynikiem 1.0. 4 widoki pochodne i 13 klatek fabularnych: `missing`. |
| PNG | `v001` w `characters/`, `locations/` i `props/`; `v002` i `v003` w `alternatives/<slot>/`. Wszystkie 15 plików istnieje, każdy ma miniaturę. |
| `assets/image_queue.json` | `run.state = finished`, `done` = 5 referencji, `blocked` = 17 elementów (widoki i klatki) z powodem „Oczekuje na zaakceptowanie referencji …”. |
| Graf zależności (`storyboard_overview`) | Referencje: wygenerowane 7/11, zaakceptowane 2/11. Klatki: 15/28 (bank i A2V). **56,4% = 22/39**. `runnable = []`, `references_to_accept` = 5 referencji. |
| `production.json` | `gates.storyboard = null`, `x_storyboard_auto.active = true`, zadanie storyboardu `done` po 111,5 s. |

Dane były spójne. Nic nie zginęło, indeks i pliki się zgadzały, a 56% było poprawnym wynikiem. **Błąd dotyczył tylko widoku GUI.** Kolejka czekała na decyzję użytkownika, ale GUI tego nie pokazywało.

## Przyczyny

Błąd odtworzyłem dokładnie. Uruchomiłem symulację sesji na żywo (`reports/1_0_19_evidence/live_session_sim.py`): prawdziwy `ProductionView` offscreen, kopia projektu sprzed przebiegu i atrapa workera, która zapisuje rzeczywisty stan końcowy.

| # | Miejsce | Przyczyna |
|---|---|---|
| 1 | `production_view._refresh_storyboard()` | Przed startem przebiegu żadna referencja nie miała jeszcze obrazu, więc lista „do akceptacji” była pusta. Widok przełączał się wtedy raz na zakładkę **„Storyboard”** (`_sb_switched`). Po przebiegu nie wracał na **„Referencje”**. Zaznaczona była klatka CLIP_001 bez obrazu, więc podgląd pokazywał **„Brak obrazu”**. Pięć gotowych referencji leżało na niewidocznej zakładce. Symulacja przed naprawą: `tab 1`, zaznaczony `clip:CLIP_001:start`, podgląd `'Brak obrazu'`. |
| 2 | `production_view._sb_selected()` | Podgląd i lista wersji brały ścieżkę z danych elementu galerii zapisanych przy ostatnim odświeżeniu, a nie z bieżącego `image_assets.json`. Worker przenosi niewybrane warianty do `alternatives/`, a w zdarzeniu `image` podaje ścieżkę sprzed przeniesienia. Dane w GUI mogły więc być nieaktualne. |
| 3 | `production_view._page_storyboard()` | Podgląd miał politykę rozmiaru `QSizePolicy.Ignored`. `FitScrollArea` liczy wysokość panelu z układu i pomijała minimum podglądu (240/360 px). Obraz nakładał się na status, listę „Wersja” i prompt, a pole promptu było zgniecione. Pomiar: podgląd y 9–369, opis od y 94. |
| 4 | `orchestrator.accept_images()` / przyciski | „Akceptuj” i „Odrzuć” były aktywne także dla klatki **bez obrazu**. `accept_images()` oznaczało taki slot jako `accepted` bez obrazu. Graf uznawał go wtedy za gotowy i element znikał z kolejki na stałe. |
| 5 | `images_tab.py` (tryb zaawansowany) | Zakładka „Obrazy” trzymała własną kopię `AssetStore`, odświeżaną tylko przy własnym procesie. Po przebiegu z widoku prostego pokazywała „Brak obrazu.”, a „Akceptuj” nic nie robiło, bo `chosen_image()` zwracało `None` na starych danych. |
| 6 | Pasek postępu i status | Po przebiegu pasek stał na 56% bez informacji, że nic się nie generuje. Komunikat w zakładce „Referencje” był niewidoczny, więc oczekiwanie na użytkownika wyglądało jak trwające albo zawieszone generowanie. |

### Wielokrotne dopasowanie ClipBank

Wpis „Dopasowanie Banku klipów … dopasowane=9 (unikalne=5), do_generacji=6” pojawił się 6 razy bez zmiany ustawień:

| Czas | Wywołanie |
|---|---|
| 10:45:39.8 i 10:45:40.7 | Koniec zadania scenariusza: `_set_running(False)` → `_update_scenario_check()` → `scenario_check()` → `bank_coverage()`, potem jeszcze raz przez `refresh_all()` → `_refresh_scenario()`. |
| 10:47:49.3, 10:47:50.1, 10:47:51.5 | „Akceptuj scenariusz”: `accept_scenario()` w GUI → `bank_coverage()`, potem `orch.accept_scenario()` → `scenario_check()` → `bank_coverage()`, potem odświeżenie strony scenariusza. |
| 10:49:48.0 | Koniec zadania **storyboardu**: `_set_running(False)` uruchamiał sprawdzenie scenariusza, chociaż strona scenariusza nie była widoczna. |

Każde wywołanie to pełny próbny przebieg dopasowania (`coverage_report` → `apply_bank_to_performance`), ok. 0,4 s w wątku GUI, plus blok logu. Wynik zależy tylko od klipów zespołu, ujęć, budżetu, katalogu banku i `prefer_reuse`, a te się nie zmieniały.

### SyntaxWarning

Worker obrazów działa na Pythonie 3.13 (`environments/comfyui`). Ostrzegał `invalid escape sequence '\D'` przy `src/paths.py:22` i `:291`: ścieżka `H:\Dysk512\…` w docstringach z wersji 1.0.18. Skan wszystkich plików `.py` z ostrzeżeniami jako błędami znalazł to samo w `src/gui/app.py:1426` (`J:\VClipMk`) i `scripts/run_p7_pipeline_test.py:3`.

## Zmiany

- **`src/gui/production_view.py`**
  - Gdy referencje czekają na akceptację i nic nie działa, widok **przełącza się na „Referencje”** i zaznacza pierwszą z nich. Dzieje się to raz dla danego zestawu, więc ręczne przejście na „Storyboard” zostaje uszanowane. Stan widoku zeruje się przy otwarciu projektu.
  - `_sb_selected()` czyta wybrany obraz, wersje i QC z **bieżącego indeksu**. Jest wywoływane po każdym odświeżeniu, więc podgląd nadąża za workerem. Lista „Wersja” pokazuje QC każdego wariantu i „(wybrana)”.
  - Element bez obrazu pokazuje „Brak obrazu — *powód*” (np. „Oczekuje na zaakceptowanie referencji … Zaakceptuj referencje w zakładce „Referencje”.”). „Akceptuj”, „Odrzuć” i „Powiększ” są wtedy wyłączone. „Cofnij akceptację” jest aktywne tylko dla elementu zaakceptowanego.
  - **Stan oczekiwania:** pasek „Czeka na Ciebie · 56%” w kolorze bursztynowym z podpowiedzią, nagłówek „Generowanie wstrzymane — czeka na Twoją decyzję” oraz instrukcja wyboru wariantu i akceptacji bez generowania. Komunikat „Generowanie wstrzymane — kolejka czeka na Ciebie …” pojawia się po każdym przebiegu, także bez sesji automatycznej. W czasie pracy pasek wraca do zwykłego „%p%”.
  - Podgląd ma pionową politykę `Minimum` zamiast `Ignored`, więc nic się nie nakłada. Skala obrazu jest dopasowana do wysokości podglądu (360 px przy 9:16). Pole promptu referencji pokazuje prompt obrazu.
  - „Akceptuj wszystkie poprawne” informuje: „Zaakceptowano N … — bez ponownego generowania” albo „Brak gotowych obrazów oczekujących na akceptację”.
  - Sprawdzenie scenariusza po zakończonym zadaniu działa tylko na stronie scenariusza. Strona sama je uruchamia przy otwarciu.
- **`src/production/orchestrator.py`**
  - `accept_images()` akceptuje tylko **istniejący, wybrany** obraz i nigdy niczego nie generuje. Slot bez obrazu zgłasza błąd z czytelnym komunikatem. Każda akceptacja i jej cofnięcie trafiają do logu.
  - `bank_coverage()` zapamiętuje raport dla kluczy (klipy zespołu, ujęcia, budżet, katalog banku, `prefer_reuse`), do 4 wpisów na obiekt orkiestratora. Te same dane dają kopię zapisanego raportu, a każda zmiana ustawień lub planu oznacza nowe dopasowanie.
- **`src/gui/images_tab.py`**: `show_slot`, `accept` i `lock` przeładowują indeks. `_poll` odświeża zakładkę, gdy `image_assets.json` zmienił inny proces, z zachowaniem zaznaczonego widoku. „Akceptuj” bez obrazu pokazuje komunikat zamiast cichego braku działania.
- **`src/paths.py`, `src/gui/app.py`, `scripts/run_p7_pipeline_test.py`**: poprawione sekwencje `\\` w docstringach.
- **`src/__init__.py`**: wersja `1.0.19`. Zaktualizowany `README.md`.
- **`tests/test_1_0_19_storyboard_fix.py`** (nowy, 7 testów)
  - akceptacja wybranego wariantu bez generowania; wszystkie warianty zostają;
  - „Akceptuj wszystkie poprawne”;
  - slot bez obrazu nigdy nie jest akceptowany;
  - nazwany stan oczekiwania i wznowienie kolejki;
  - jedno dopasowanie banku dla tych samych danych i nowe po zmianie;
  - brak SyntaxWarning;
  - widok GUI offscreen: zakładka, zaznaczenie, obraz, stan oczekiwania, podgląd po zmianie wersji przez inny proces, wznowienie kolejki, brak nakładania. Na starym układzie test kończy się błędem `368 not less than 94`.

## Testy

### Jednostkowe

`.venv310`, `QT_QPA_PLATFORM=offscreen`: **77 testów OK, 2 pominięte** (wszystkie testy 1.0.10–1.0.19).

### Symulacja sesji na żywo (offscreen, kopia projektu)

| | Przed naprawą | Po naprawie |
|---|---|---|
| Zakładka po przebiegu | Storyboard | **Referencje** |
| Zaznaczenie | `clip:CLIP_001:start` | **`char:CHAR_01:master`** |
| Podgląd | `Brak obrazu` | **obraz v001** |
| Pasek | `56%` | **`Czeka na Ciebie · 56%`** |

Po naprawie wybór `CHAR_02_master_v002` przenosi pliki między `alternatives/` i `characters/` bez generowania. Pojedyncza akceptacja wznawia kolejkę (2 odblokowane obrazy). „Akceptuj wszystkie poprawne” akceptuje 4 pozostałe referencje i wznawia kolejkę z 16 obrazami. Akceptacja klatki bez obrazu jest odrzucana.

### Rzeczywisty test GUI (VClipMk 1.0.19, `pythonw`, kopia `…_20261217_1036_t1019`)

Kopia powstała przez `robocopy` oryginału: 127 plików.

| Czas | Krok | Wynik |
|---|---|---|
| 11:19 | Otwarcie kopii („Ostatnie”) | Zakładka „Referencje”, zaznaczony CHAR_01 z obrazem, pasek „Czeka na Ciebie · 56%”, komunikat oczekiwania. |
| 11:19 | CHAR_02 → „Wersja” → `v002` | Podgląd i miniatura zmienione, nic nie generowano. |
| 11:19:33 | „Akceptuj wszystkie poprawne” | Log: `Storyboard: zaakceptowano 5 obraz(ów) bez generowania`. |
| 11:19:34 | Automatyczne wznowienie | `Start zadania [storyboard/storyboard_auto]: … 16 obrazów odblokowanych`; galeria odświeżała się na żywo w trakcie. |
| 11:22:06 | Koniec workera (kod 0, 152,4 s) | 17 nowych obrazów: 4 widoki i 13 klatek (CLIP_008 dołączył po widoku CHAR_02). **Żadna z 5 referencji nie została wygenerowana ponownie.** Klatki 28/28, „Czeka na Ciebie · 100%”, „Akceptuj i generuj ujęcia” aktywne. |
| 11:22:26 | „Akceptuj wszystkie poprawne” | 17 obrazów zaakceptowanych bez generowania. Referencje 11/11, klatki 28/28, storyboard „zaakceptowany”. Ujęć wideo (P5) nie uruchamiałem. |

W logu tego testu: **0 wpisów „Dopasowanie Banku klipów”** (wcześniej po każdym zadaniu) i **0 SyntaxWarning**.

Zrzuty ekranu są w `reports/1_0_19_evidence/screenshots_private/`, poza repozytorium, bo pokazują wygenerowane obrazy prywatnego projektu.

### Integralność danych

- **Oryginał nie był zmieniany.** `image_assets.json` ma znacznik 10:49:45, `production.json` 10:58:21, 8 slotów jest zaakceptowanych, jak przed testem.
- **Kopia po teście:**
  - wszystkie 55 plików obrazów i wideo oryginału istnieją z identycznym SHA-256; zmienił się tylko podgląd na żywo `assets/.preview/current.jpg`;
  - `screenplay.json`, `editing_plan.json` i `director/work/state.json` są identyczne z oryginałem;
  - `production.json → inputs`, czyli bank klipów, ustawienia A2V i Lip-Sync, są identyczne;
  - `video_assets.json` różni się tylko polem `updated_at`;
  - 30/30 slotów jest zaakceptowanych, żaden bez obrazu.
- Kopia `…_t1019` zostaje do wglądu. Tymczasowy katalog symulacji `…_sim1019`, utworzony przeze mnie, został usunięty. `cache/ui_state.json` przywrócono z kopii sprzed testu.

## Izolacja danych

Wszystkie zapisy były na J:, w kopii projektu, `temp/` (testy, sprzątane), `logs/` i `reports/`. Nie pobierałem modeli: ComfyUI i modele obrazu pochodzą z istniejącej instalacji na J:, a `Fetching 7 files` to odczyt lokalnego cache HF. Nie powtarzałem P1–P3 ani nie uruchamiałem Ollamy. Wyjątek wspólnego magazynu Ollama nie był używany.

## Uwagi i rzeczy niewykonane

- **Oryginalny projekt nadal czeka na akceptację referencji.** Po otwarciu go w 1.0.19 widok pokaże 5 referencji do decyzji: wybór wariantu i „Akceptuj” lub „Akceptuj wszystkie poprawne”. Kolejka ruszy sama.
- **Obserwacja bez poprawki:** w oryginale i w kopii reżyser (P3) ma `needs_update` dla etapu „Interpretacja”. Zapisany odcisk wejść to `3aa6411b968dc1ba`, obecny to `869b0bfd538cafcb`. Plik `state.json` się nie zmienił, więc zmieniło się któreś wejście liczone przy wczytaniu (tekst, linie, analiza albo wskazówki z ACE-Step). Nie wpływa to na storyboard, który używa zaakceptowanej wersji `v001`, a akceptacja scenariusza jest zachowana. Wymaga osobnej analizy, bo przy regeneracji scenariusza reżyser powtórzyłby interpretację.
- Program nadal startuje bez projektu (`open_last()` nie jest wywoływane). To zachowanie sprzed 1.0.19, nie zmieniałem go.
