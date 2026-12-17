# VClipMk 1.0.17 — naprawa wyboru koncepcji scenariusza

Data: 2026-12-17 · gałąź `main` · poprzednia wersja 1.0.16

## Błąd

Użytkownik zaznaczał pierwszą koncepcję „1. Dosłowny — 100%” i klikał „Użyj zaznaczonej”, a widok wracał do trzeciej koncepcji, „3. Artystyczny — 20%”. Była to koncepcja wybrana wcześniej automatycznie, bo ma najniższą trudność generowania.

## Przyczyny

| # | Miejsce | Przyczyna |
|---|---|---|
| 1 | `production_view._refresh_scenario()` | Każde odświeżenie widoku, np. co 2 s przy zdarzeniach zadania storyboardu albo po `refresh_all()`, budowało przyciski koncepcji od nowa. Zaznaczenie brało z **ostatniego eksportu** (`concepts.json`, wcześniej C3), więc kliknięcie C1 znikało przed „Użyj zaznaczonej”, a przycisk uruchamiał scenariusz dla C3. W czasie generowania widok też pokazywał starą koncepcję. |
| 2 | `production_view._use_concept()` | Indeks brany był z pętli po `isChecked()` po przebudowie widoku, a nie z `QButtonGroup.checkedId()` ani ze zapamiętanego kliknięcia. |
| 3 | `engine._stage_concepts()` | Po ponownym wygenerowaniu koncepcji tryb `manual` zerował wybór (`None`, etap Visual Bible czekał na użytkownika). Tryb `auto` nadpisywał go automatycznym C3. |
| 4 | `orchestrator._p3()` | `chosen_concept` i `concept_mode=manual` zapisywano w dwóch krokach: `choose_concept()` → `save()`, a tryb tylko w pamięci. |
| 5 | `orchestrator.run_scenario()` | Zmiana koncepcji wywoływała `_p1()` i `_p2()`, które mogły ponownie uruchomić analizę i synchronizację tekstu. `_repair_prompts()` mogło uruchomić `d.run()` od interpretacji, a więc także ponowne generowanie koncepcji. |
| 6 | `Director.save()` / `_write()` | Podmiana `state.tmp → state.json` bez ponawiania. Na Windows, gdy wątek GUI czyta plik w tej samej chwili, kończy się to błędem `[WinError 5] Odmowa dostępu` (zarejestrowane w pierwszym przebiegu testu GUI, kroki C2 i C3). |
| 7 | `export.export_version()` | Wersja `v###` była zapisywana plik po pliku do docelowego katalogu. GUI mogło odczytać niekompletną wersję. |
| 8 | Dwa obiekty `Director` | Zakładka Reżyser i orkiestrator trzymały osobne kopie stanu. Starsza kopia mogła nadpisać nowszy wybór. |

## Zmiany

- **`src/director/engine.py`**
  - `choose_concept(idx, mode="manual")` sprawdza zakres indeksu. **Indeks 0 jest poprawnym wyborem**; tylko `None` lub zła wartość oznacza brak wyboru (`_concept_index`).
  - `chosen_concept` i `concept_mode` zapisują się **jednym atomowym zapisem**. Do historii trafia zdarzenie `concept_chosen` (indeks, ID, tryb, dosłowność, poprzedni wybór), a do logu wpis.
  - `concept_choice()` zwraca jeden rekord aktywnej koncepcji: indeks, ID, tytuł, tryb, `literalism_mode`, `target_literal_pct`, etykietę.
  - `_stage_concepts()`: w trybie `manual` wybór oznacza **slot dosłowności** C1/C2/C3 i zostaje zachowany po ponownym wygenerowaniu koncepcji. Wybór automatyczny działa tylko w trybie `auto`.
  - Przed Visual Bible log pokazuje koncepcję używaną we wszystkich zależnych etapach.
  - `_atomic_text()`: blokada, plik tymczasowy na wątek, `os.replace` z ponawianiem do ok. 5 s przy `PermissionError`. Mechanizm jest taki sam jak w `production.state.atomic_write`.
  - `reload_if_changed()` wczytuje nowszy `state.json` zapisany przez inny obiekt `Director`.
- **`src/director/export.py`**: wersja jest zapisywana do `.v###.part` i na końcu przemianowana. Nagłówek każdego pliku eksportu ma blok `concept`. `concepts.json` dostał `concept_mode` i `chosen_concept_id`, a wpis `exports[]` w stanie reżysera dostał `concept_index`, `concept_id` i `concept_mode`.
- **`src/production/state.py`**: `director_dir()` bierze tylko katalogi `v\d{3,}`, więc pomija wersje w trakcie zapisu.
- **`src/production/orchestrator.py`**
  - Przy zmianie koncepcji `run_scenario(concept=…)` **pomija P1 i P2**, a `_p3` uruchamia reżysera od `bible`. Interpretacja i koncepcje się nie powtarzają; `_repair_prompts(min_stage="bible")` także ich nie cofa.
  - Nowa funkcja `concept_selection()` czyta wybór ze `state.json` reżysera. `scenario_summary()` zwraca go w polu `selection`.
  - `get_director()` odświeża stan obiektu, gdy nie działa zadanie scenariusza.
- **`src/gui/production_view.py`**: zaznaczenie ma priorytet: koncepcja właśnie generowana → kliknięcie użytkownika jeszcze niezastosowane → wybór w stanie reżysera → eksport. Odświeżanie nie kasuje kliknięcia. `_use_concept()` używa `checkedId()` i loguje wybór. Przycisk jest wyłączony w czasie zadania. Etykiety: „(wybrana)”, „(generowanie…)” oraz „(wybrana — scenariusz nieprzebudowany)” po przerwanym przebiegu. Przyciski mają nazwy obiektów `concept_radio_N` i `concept_use_button`.
- **`src/gui/director_tab.py`**: `_d()` wczytuje stan zmieniony w widoku prostym.

Bez zmian: integracja GothicMetal, ClipBank i LTX A2V. Nic nie zostało pobrane, nie wygenerowano obrazów ani wideo.

## Testy

### Jednostkowe — `tests/test_1_0_17_concept_selection.py` (8 testów, bez LLM)

Sprawdzają: indeks 0 jako wybór i atomowy zapis; odrzucenie złego indeksu; sekwencję C3→C1→C2→C3→C1 z ponownym otwarciem po każdym kroku; zachowanie ręcznego slotu po regeneracji koncepcji; zachowanie trybu auto; zmianę zależności `bible`; brak nadpisania przez nieaktualną kopię; pominięcie `.v###.part` przez `director_dir()`.
Cały zestaw: `python -m unittest discover -s tests` → **55 testów, OK** (1 pominięty, wymaga lokalnego pakietu).

### Rzeczywisty test GUI — `reports/1_0_17_evidence/_gui_concept_test.py`

Test działa w prawdziwym `MainWindow` (widok prosty, etap „1. Scenariusz”) na **kopii** istniejącego projektu z bankiem GothicMetal i Lip-Sync LTX A2V. Oryginał pozostał bez zmian: `chosen_concept=0`, wersje v001–v002. QTest klika prawdziwe przyciski radiowe i „Użyj zaznaczonej”. Scenariusz był naprawdę przebudowywany przez lokalny LLM. Po każdym kliknięciu test wywoływał `refresh_page()` i `refresh_all()`, czyli scenariusz pierwotnego błędu. Tylko w procesie testu wyłączono automatyczną kolejkę storyboardu, żeby nie powstawały obrazy.

| Krok | Cel | Wersja | Czas | GUI: kliknięcie / po odświeżeniu / w trakcie / po | Stan reżysera | `concepts.json` | Nagłówki 7 plików | Dosłowność w `editing_plan` |
|---|---|---|---|---|---|---|---|---|
| 1 | C3 | v005 | 104 s | C3 / C3 / C3 / C3 „(wybrana)” | 2, manual | C3, manual | wszystkie = 2 | artistic, cel 20%, osiągnięto 29,2% |
| 2 | **C1** | v006 | 59 s | C1 / C1 / C1 / C1 „(wybrana)” | **0**, manual | C1, manual | wszystkie = 0 | literal, cel 100%, osiągnięto 65,2% |
| 3 | C2 | v007 | 280 s | C2 / C2 / C2 / C2 „(wybrana)” | 1, manual | C2, manual | wszystkie = 1 | mixed, cel 50%, osiągnięto 57,7% |
| 4 | C3 | v008 | 109 s | C3 / C3 / C3 / C3 „(wybrana)” | 2, manual | C3, manual | wszystkie = 2 | artistic, cel 20%, osiągnięto 29,2% |

- **Ponowne otwarcie** (zamknięte okno, nowe `MainWindow`, nowy `Orchestrator` i `Director`): zaznaczona C3 „3. Artystyczny — 20% (wybrana)”, `chosen_concept=2`, `concept_mode=manual`. **OK.**
- **P1, P2 i koncepcje nie były powtarzane:** SHA-256 plików `analysis.json`, `lyrics_alignment.json`, `interpretation.json` i `concepts.json` jest identyczny przed testem i po nim. W logu nie ma „Analiza muzyki” ani „Synchronizacja tekstu”.
- **Log** dla każdego kroku: `GUI: „Użyj zaznaczonej” → koncepcja C1 (indeks 0) …, dosłowność=100%`, `Wybrana koncepcja: C1 (indeks 0) … tryb=manual (poprzednio: indeks 2 …)`, `Ręczny wybór koncepcji … przebudowa tylko zależnych etapów P3`, `Koncepcja dla etapów P3 (Visual Bible → historia → plan ujęć → prompty): C1 …, dosłowność=100%`.
- Pierwszy przebieg testu (`gui_concept_test_run1_winerror5.json`) zaliczył C3 i C1. Przy C2 i C3 wystąpił `[WinError 5]` podczas podmiany `state.json` (przyczyna 6). Po dodaniu ponawiania drugi przebieg przeszedł w całości: `RESULT ok = True`.

Dowody: `reports/1_0_17_evidence/gui_concept_test.json` (zanonimizowany: bez tytułów koncepcji i nazwy utworu). Zrzuty ekranu prywatnego utworu zostały tylko lokalnie w `reports/1_0_17_evidence/screenshots_private/` i nie są publikowane.

## Izolacja danych (J:)

Wszystkie operacje dotyczyły `J:\VClipMk`: kopia projektu `projects\…_cfix1017`, katalog tymczasowy testów `temp\`, log `logs\vclipmk.log`. `logs\write_guard.log` nie ma nowych wpisów. Istniejące projekty pozostały bez zmian. Testowy stan interfejsu (`cache\ui_state.json`) przywrócono po teście.
