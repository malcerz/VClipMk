# VClipMk 0.3.0 — P3: AI Director, scenariusz i storyboard

Data: 2026-12-06. Sprzęt: jedna karta NVIDIA 16 GB (RTX 5070 Ti), Windows 11, dane wyłącznie w `J:\VClipMk`.

**Wynik:** P3 jest zaimplementowany i przetestowany. Wszystkie 16 kontroli z §14 specyfikacji: **PASS**. Uwagi do trzech z nich są w sekcji 9.

P3 kończy się na planie i promptach. Obrazy i wideo nie są generowane (`generation_enabled: false` w `generation_queue.json`).

## 1. Zakres i architektura

Moduł `src/director/` (≈ 2,9 tys. linii) oraz zakładka GUI `src/gui/director_tab.py` (≈ 1,2 tys. linii).

| Plik | Rola |
|---|---|
| `context.py` | Wczytanie wejść: P1 `analysis.json`, P2 `lyrics_alignment.json`, tekst, wskazówki. Kontrola SHA audio. Przesunięcie P2 stosowane raz. Poziomy wersów: `anchor` (zsynchronizowane / ręczne), `approximate` (niepewne), `meaning_only` (niedopasowane, zmieniony tekst albo brak P2). Odcisk wejść decyduje o nieaktualności. |
| `schemas.py` | JSON Schema każdej odpowiedzi modelu (wymuszane przez Ollama `format`). |
| `llm.py` | Wymienny backend (`LLMBackend`). Domyślnie `OllamaBackend`: dedykowany serwer VClipMk na porcie 11435; model nigdy nie jest pobierany automatycznie. `CachedLLM` zapewnia: cache wywołań (wznowienie), statystyki (tokeny, tok/s, czas), próbkowanie VRAM, anulowanie, ponowienie uciętego JSON i automatyczny rozmiar kontekstu. |
| `stages.py` | Siedem etapów LLM z walidacją. Ponowienia obejmują tylko błędny fragment: jedną koncepcję, jeden element Visual Bible, jedną scenę albo jeden klip. |
| `validate.py` | Deterministyczne kontrole treści (sekcja 4). |
| `planner.py` | Deterministyczny montaż: kandydaci cięć, programowanie dynamiczne, przydział klipów, ponowne użycie, konflikty budżetu, walidacja osi czasu. |
| `budget.py` | Profile: testowy, ekonomiczny, standardowy, wysoki, własny. Zakres fragmentu, szacunek czasu. |
| `engine.py` | `Director`: stan etapów, zależności i nieaktualność, blokady i zatwierdzenia, edycje, regeneracje, eksport. Blokuje uśpienie systemu (`SetThreadExecutionState`). |
| `adapters.py` | Format neutralny oraz adaptery Wan 2.2 TI2V-5B, Wan 2.2 I2V-A14B i LTX-Video, oznaczone `verified: false`. |
| `export.py` | Wersje `versions/v###/` z 9 plikami i nagłówkami. Stare wersje nie są usuwane. |

Etapy:

1. Interpretacja treści.
2. Trzy koncepcje.
3. Visual Bible.
4. Historia i sceny.
5. **Montaż (deterministyczny, bez LLM).**
6. Plan ujęć.
7. Prompty klipów.
8. Kontrola spójności.

LLM nie podaje żadnych czasów. Sceny są przypisane do segmentów P1 i ewentualnie do wersu-kotwicy. Czasy wynikają tylko z P1 i P2.

Reguły czasu sceny:

- Scena zaczyna się na pierwszym segmencie.
- Wers-kotwica przesuwa początek sceny tylko wtedy, gdy leży co najmniej 2 s wewnątrz segmentu.
- Kolidujące sceny są scalane z notą.
- Scena przycięta krawędzią fragmentu do mniej niż 1 s dołącza do sąsiedniej.

Montaż:

- Kandydaci cięć z P1 (`cut_candidates`) oraz wersy:
  - kotwica: waga 0,7;
  - wers przybliżony: waga 0,25 (tylko słaba wskazówka).
- Beaty w `rhythm_unreliable_regions` są pomijane.
- Programowanie dynamiczne działa w obrębie każdej sceny według tempa sceny (spokojne 3–8 s, standardowe 2–5 s, dynamiczne 1–3 s) i długości klipu.
- Cięcia są wyrównane do siatki klatek.
- Przydział klipów:
  - naprzemienność klipów w scenie;
  - ponowne użycie materiału (refreny, łańcuchy powtórzeń sprowadzane do sceny źródłowej);
  - zamiana scen-powtórzeń na własny materiał, gdy pozwala budżet.

GUI („Reżyser”, 7 podzakładek):

- Interpretacja, Koncepcja, Postacie i świat, Scenariusz, Storyboard, Prompty, Produkcja.
- Oś czasu: fala, beaty, segmenty, wersy, sceny, ujęcia.
  - Kliknięcie zaznacza ujęcie i przewija audio.
  - Przeciągnięcie przesuwa cięcie (ujęcie zostaje zablokowane).
  - Kółko powiększa.
- Blokady i zatwierdzenia. Edycja oraz regeneracja pojedynczej koncepcji, postaci, lokalizacji, sceny i klipu (opcjonalnie z poleceniem).
- Elementy zależne są oznaczane „wymaga aktualizacji”.
- Postęp etapu, tokeny, tok/s, czas i VRAM. Anulowanie i wznowienie, „Do etapu”, „Zwolnij model (VRAM)”.
- Praca w wątku roboczym; GUI pozostaje responsywne.

## 2. Wyniki (9 plików na wersję)

Folder wyników: `projects/<nazwa>_<sha8>/director/versions/v###/`.

| Plik | Zawartość |
|---|---|
| `interpretation.json` | Interpretacja: temat, przesłanie, narrator, konflikt, emocje z dowodami (ID wersów), fakty z tekstu oddzielone od interpretacji modelu, motywy, fragmenty. |
| `concepts.json` | Trzy koncepcje, podobieństwo par (Jaccard), wybrana koncepcja. |
| `visual_bible.json` | Postacie z niezmiennymi cechami, lokalizacje (epoka, pora dnia, pogoda, światło), rekwizyty, paleta, zdjęcia, zasady ciągłości, prompty referencyjne. |
| `screenplay.json` / `screenplay.md` | Sceny z czasem, segmentami, wersami, akcją, emocją, tempem, rolą partii instrumentalnej i ujęciami. |
| `storyboard.json` | Ujęcia z klatkami i timecode, rodzajem cięcia, klipem i zakresem źródła, typem planu, ruchem kamery. |
| `generation_queue.json` | Klipy w formacie neutralnym, adaptery, wymagane obrazy referencyjne i keyframe'y, ziarno, status, blokady i flagi. |
| `editing_plan.json` | Plan montażu dla przyszłego składania (klatki, źródła, przejścia). |
| `prompts.csv` | Prompty do arkusza. |

Każdy plik ma nagłówek z polami:

- `project_id`, `version`;
- `inputs` (SHA audio i tekstu, identyfikator analizy P1, odcisk P2 z informacją o przesunięciu, poziomy wersów);
- `model`, `config`;
- `status`: `valid` / `has_errors` / `needs_update` oraz listy nieaktualnych etapów i elementów;
- stan etapów.

Poprawka w trakcie testów: eksport po zmianie zależności miał status `valid`, a powinien mieć `needs_update`. Naprawione i objęte testem.

## 3. Przykład (utwór CC BY: Rxbyn — „Bad Side”, Jamendo / JamendoLyrics, licencja CC BY)

Pełny przykład: `p3_evidence/example_cc_by.json` (bez wersów tekstu piosenki). Wynik Qwen3.5 9B, profil testowy (fragment 30 s), wskazówka użytkownika „Bez tłumów; jedna główna postać”.

**Interpretacja (skrót):** pewna siebie narratorka, odrzucenie „gier” na rzecz bezpośredniej bliskości, akceptacja „ciemnej strony”. Model zaznaczył w uwadze o gatunku, że obraz nie powinien powielać stereotypów EDM (neony, geometria, industrial), tylko wynikać z treści.

**Trzy koncepcje** (podobieństwo par 0,05–0,09):

| ID | Tytuł | Typ / estetyka | Trudność |
|---|---|---|---|
| C1 | Architektura Namiętności | abstrakcyjny / filmowa | średnia |
| C2 | Galeria Lustrzanego Błędu | fabularny / surrealizm | wysoka |
| C3 | Cyfrowa Tętnica | abstrakcyjny / cyberpunk | średnia |

**Visual Bible (fragment):**

- CHAR_01 „Ewa”, 25–30 lat. Niezmienne cechy: *fitted black dress, dark wavy hair, smoky eye makeup*.
- LOC_01: brutalistyczne wnętrze z betonu, ciężkie żaluzje rzucające pasy cienia, chłodne światło studyjne.
- Paleta: #0A0A0A, #2C3E50, #95A5A6, #FFFFFF.
- Zdjęcia: obiektyw 35 mm, mała głębia ostrości.

**Przykładowy klip** (CLIP_002, 5 s, 24 kl./s, 120 klatek):

- *Obraz (stan początkowy):* „Cinematic medium shot of a confident 27-year-old woman with long dark wavy hair … fitted black matte evening gown … minimalist brutalist interior … heavy metal shutters … harsh cool-toned studio lighting … Empty wall space for text overlay.”
- *Wideo (ruch):* „The woman slowly raises both arms upwards towards an invisible structure … the camera performs a smooth backward dolly out movement …”
- *Negatywny:* „extra fingers, deformed face, blurry, low resolution, watermark, text, caption, flicker…”
- Wymagane obrazy referencyjne: `ref_CHAR_01.png`, `ref_LOC_01.png`; keyframe `keyframes/CLIP_002.png`.
- Adaptery (niezweryfikowane):

| Adapter | Rozdzielczość | fps | Klatki | Wejście |
|---|---|---|---|---|
| Wan 2.2 TI2V-5B | 1280×704 | 24 | 121 | — |
| Wan 2.2 I2V-A14B | 1280×720 | 16 | 81 | keyframe |
| LTX-Video | wymiary podzielne przez 32 | — | 8n+1 | — |

Koncepcja C1 przewiduje napisy (kinetyczna typografia). Prompty zostawiają na nie „wolne miejsce w kadrze”, a same napisy dodaje montaż. To reguła dodana w P3 po wykryciu, że Qwen wpisywał cytaty tekstu do promptów generatora (sekcja 4).

Scenariusz utworów prywatnych nie jest publikowany: tylko liczby w `p3_evidence/private_runs_summary.json`.

Zrzuty ekranu (CC BY) w `p3_evidence/`:

- `gui_director_interpretation.png`
- `gui_director_concepts.png`
- `gui_director_world.png`
- `gui_director_screenplay.png`
- `gui_director_storyboard.png`
- `gui_director_storyboard_selected.png`
- `gui_director_prompts.png`
- `gui_director_production.png`
- `gui_director_production_replan.png`

## 4. Walidacja i poprawki deterministyczne

Kontrole w `validate.py`:

**Interpretacja i koncepcje**

- Interpretacja: fakty z tekstu muszą mieć ID wersów; ID wersów muszą istnieć; zwrotki są interpretowane.
- Koncepcje:
  - trzy koncepcje o podobieństwie poniżej 0,45;
  - zgodność z wybranym typem i estetyką;
  - zakaz „kliszy industrialnej”, gdy nie wynika z tekstu ani wskazówek;
  - brak nazw lub wartości innych pól w listach.

**Visual Bible i scenariusz**

- Visual Bible: liczba postaci i lokalizacji w budżecie; prompty referencyjne po angielsku; paleta #RRGGBB; zasady ciągłości.
- Scenariusz:
  - pełne pokrycie segmentów P1 w kolejności;
  - wers tylko w scenie swojego segmentu;
  - kotwica tylko z wersu zsynchronizowanego.

**Prompty klipów**

- Pola `_en` po angielsku (komunikat wskazuje polskie słowa).
- Obraz bez ruchu; wideo z ruchem.
- Jedno ujęcie bez cięć (z obsługą negacji i „fade to black”).
- Niezmienne cechy postaci (zbliżenie lub insert: 1 cecha, inne plany: 2).
- Brak cytowanych napisów.
- Spójność pory dnia z lokalizacją.

**Normalizacja:** litery cyrylicy wewnątrz słów łacińskich (artefakt Qwen) są transliterowane i liczone.

Poprawki deterministyczne (bez ponownego pytania modelu, z ostrzeżeniem):

- wers niepewny jako `start_line_id` → usunięty; scena zaczyna się na granicy segmentu;
- wers wpisany do sceny spoza jego segmentu → przeniesiony do sceny swojego segmentu;
- zakres „L001-L006” → rozwinięty do istniejących ID.

Błędy znalezione w przebiegach rzeczywistych i naprawione w tym etapie (każdy ma test jednostkowy):

1. **Ucięty JSON przerywał cały przebieg** (limit `num_predict`).
   - Teraz: jedno ponowienie fragmentu ze zmienioną treścią i dłuższym limitem; w etapie promptów ucięty pakiet przechodzi do poprawek per klip.
   - Seed jest stały (7), więc ponowienie musi się różnić treścią.
2. **Kontekst 8192 za mały dla scenariusza** (prompt 4839 tok + odpowiedź → `truncated = 1` w logu serwera).
   - Teraz: `num_ctx` rośnie automatycznie do 24 576, gdy prompt i odpowiedź się nie mieszczą.
3. **Wznowienie po anulowaniu w trakcie generowania nie działało w GUI** (`URLError`, serwer zatrzymany anulowaniem). Teraz serwer jest uruchamiany ponownie.
4. **Sugestie konfliktu budżetu były bezsensowne** (np. „zwiększ do 32” przy budżecie 50) i zaokrąglenie dawało „30% > 30%”. Poprawione.
5. **Ujęcie-okruch 0,46 s na końcu fragmentu testowego.** Poprawione.
6. **Pusty `character_motion_en` bez postaci w klipie zgłaszany jako „nie po angielsku”.** Teraz dozwolony.
7. **Utwór bez tekstu: pusty narrator lub konflikt był błędem.** Teraz to ostrzeżenie.
8. **Ręczna regeneracja klipu nie przekazywała modelowi bieżących błędów.** Teraz przekazuje.
9. **Statystyka cięć łączyła wersy-kotwice z przybliżonymi.** Teraz rozdzielone (`lyric_line` / `lyric_line_approx`).

## 5. Testy

| Test | Wynik |
|---|---|
| `scripts/test_director_units.py` (atrapa LLM, bez GPU; synteza + pipeline na utworze referencyjnym) | **60/60 PASS** (`p3_evidence/unit_checks.json`) |
| `scripts/run_director_gui_checks.py`, utwór CC BY, prawdziwy Qwen, profil testowy, offscreen | **18/18 PASS** (`p3_evidence/director_gui_checks.json`), opis pod tabelą |
| Regeneracja i blokady na prawdziwym LLM (utwór referencyjny, standard; `temp/p3/regen_check.py`) | **6/6 PASS** (`p3_evidence/regeneration_lock_check.json`), opis pod tabelą |
| 8 przebiegów prawdziwego LLM: 5 utworów prywatnych, 3 budżety dodatkowe | wszystkie zakończone (exit 0), sekcje 6–7 |
| Monitor zapisów na C: podczas pracy Reżysera (`monitor_c_writes.py`, 145 s) | 0 zapisów podejrzanych; 48 niesklasyfikowanych = GoogleUpdater (niezwiązany); strażnik zapisu: 0 wpisów |

Test GUI (18/18) obejmuje:

- anulowanie w trakcie generowania i wznowienie;
- przebieg 213,8 s;
- responsywność GUI: p95 opóźnienia pętli zdarzeń 13,7 ms, maks. 371 ms, 3406 próbek;
- tabelę scen, listę promptów i 3 koncepcje;
- profil testowy: ≤ 10 klipów, 30 s;
- kliknięcie ujęcia → przewinięcie audio (6,208 s wobec 6,2083 s);
- przesunięcie cięcia;
- edycję promptu;
- regenerację jednego klipu;
- odmowę dla klipu zablokowanego;
- edycję postaci (oznacza tylko elementy zależne);
- przeliczenie budżetu bez LLM;
- eksport 9 plików;
- zwolnienie VRAM: 8,99 → 1,96 GB.

Test regeneracji i blokad (6/6):

- Pierwszy przebieg: 8 błędów walidacji → 6 klipów wygenerowanych ponownie w 34,7 s → 0 błędów. Pozostałe klipy pozostały identyczne.
- Zablokowany klip i zablokowana scena bez zmian.
- Regeneracja jednej sceny: inne sceny bez zmian. Klipy tej sceny i dalsze etapy oznaczone `needs_update`.
- Nowa wersja eksportu; poprzednie (v001–v003) zachowane.

Wszystkie przebiegi końcowe zwalidowano ponownie tym samym, końcowym walidatorem (`temp/p3/revalidate.py`).

## 6. Przebiegi na prawdziwych utworach (Qwen3.5 9B Q4_K_M)

Nazwy utworów zanonimizowane. Tekstów ani scenariuszy prywatnych nie publikuję.

| Przebieg | Zakres [s] | Sceny | Ujęcia | Klipy | Ponowne użycie | Cięcia muzyczne | Śr. ujęcie [s] | Konflikty | Błędy / ostrzeżenia |
|---|---|---|---|---|---|---|---|---|---|
| Polski punk (ref.), standard | 164,6 | 11 | 85 | 50 | 29,4 % | 97,6 % | 1,94 | — | 0 / 0 ¹ |
| Polski punk (ref.), testowy | 30,0 | 1 | 9 | 9 | 0,0 % | 100,0 % | 3,33 | — | 0 / 3 |
| Polski punk (ref.), ekonomiczny | 164,6 | 11 | 87 | 30 | 35,8 % | 98,8 % | 1,89 | — | 0 / 6 |
| Polski punk (ref.), wysoki | 164,6 | 10 | 92 | 80 | 2,2 % | 97,8 % | 1,79 | — | 0 / 4 |
| Post-punk, ekonomiczny | 263,1 | 8 | 137 | 28 | 58,6 % | 92,6 % | 1,92 | reuse_above_limit | 3 / 1 |
| Akustyczny, standardowy | 197,2 | 10 | 108 | 50 | 32,8 % | 98,1 % | 1,83 | reuse_above_limit | 1 / 4 |
| Hardcore — nieudana synchronizacja P2, ekonomiczny | 112,8 | 4 | 51 | 30 | 15,2 % | 62,0 % ² | 2,21 | — | 0 / 3 |
| Elektroniczny bez tekstu, ekonomiczny | 142,7 | 8 | 71 | 30 | 27,0 % | 100,0 % | 2,01 | — | 0 / 0 |

¹ Po regeneracji błędnych klipów (sekcja 5); przed nią 8 błędów w 6 klipach.

² W końcowej, najszybszej części utworu P1 (Beat This!) nie wykrył beatów (po 70 s tylko 21 kandydatów cięć). Montaż nie wymyśla beatów, więc 13 cięć w tym miejscu jest neutralnych. 6 cięć leży przy wersach przybliżonych (słaba wskazówka). To ograniczenie danych P1, nie P3.

Pozostałe błędy (4 w dwóch utworach) to realne niespójności modelu, które walidator zgłasza do ręcznej poprawki (przycisk „Regeneruj ten klip”):

- postać w `character_ids`, choć w kadrze jest tylko jej cień;
- klip „czarny ekran” bez lokalizacji i ruchu;
- zbliżenie rysunku zamiast postaci.

Konflikty budżetu nie są ukrywane. Przykład (akustyczny): „Budżet 50 klipów × 5 s nie pokrywa osi czasu bez nadmiernego powtarzania materiału (32,8% > dozwolone 30%)”. Sugestie: co najmniej 52 klipy albo ponowne użycie do 35%.

## 7. Porównanie trzech budżetów (ten sam utwór: polski punk, 164,6 s)

| | Testowy | Ekonomiczny | Standardowy | Wysoki |
|---|---|---|---|---|
| Limit klipów / użyte | 10 / 9 (30 s) | 30 / 30 | 50 / 50 | 80 / 80 |
| Postacie / lokalizacje w Bible | 1 / 2 | 2 / 3 | 3 / 4 | 4 / 6 |
| Lokalizacje użyte w klipach | 1 | 3 | 3 | 5 |
| Typy planów w klipach | 6 | 6 | 8 | 9 |
| Ponowne użycie materiału | 0 % | 35,8 % (limit 45 %) | 29,4 % (limit 30 %) | 2,2 % (limit 15 %) |
| Ujęcia / średnie ujęcie | 9 / 3,33 s | 87 / 1,89 s | 85 / 1,94 s | 92 / 1,79 s |
| Szacowany czas generowania ³ | 0,95 h | 3,08 h | 5,12 h | 8,17 h — ostrzeżenie `time_budget_exceeded` (budżet 8 h, sugestia: ok. 78 klipów) |
| Błędy techniczne (końcowe) | 0 | 0 | 0 ¹ | 0 |
| Czas pracy Reżysera | 137 s | 388 s | 554 s ⁴ | 599 s |

³ Założenie użytkownika: 6 min na klip i 1 min na obraz referencyjny. Generator nie był mierzony w P3.

⁴ Pierwszy pełny przebieg.

**Poprawność techniczna** (pokrycie osi, brak luk i nakładek, budżet, ponowne użycie w limicie, kontrola promptów) jest jednakowa dla wszystkich budżetów.

**Jakość artystyczna** różni się skalą, nie poprawnością:

- Wysoki budżet: więcej postaci i miejsc, prawie brak powtórzeń, większa różnorodność planów.
- Ekonomiczny: ta sama historia opowiedziana mniejszą liczbą klipów, refreny korzystają z materiału zwrotek.
- Testowy: pokazuje fragment 30 s i służy do szybkiej oceny koncepcji.

Koncepcje są takie same we wszystkich budżetach: stały seed i te same wejścia. „Regeneruj wszystkie 3” w GUI losuje nowe warianty. Ocena estetyczna wymaga oglądu człowieka; w P3 nie da się jej zmierzyć bez generatora.

## 8. Benchmark Qwen3.5 9B (Q4_K_M, Ollama 0.40.21, dedykowany serwer, port 11435)

| Przebieg | Czas całkowity [s] | Wywołania LLM | Tokeny wyjścia | tok/s (mediana) | Szczyt VRAM [GB] ⁵ | VRAM po zatrzymaniu [GB] | Interpretacja | Koncepcje | Bible | Scenariusz | Plan ujęć | Prompty | Spójność |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Polski punk, standard (pierwszy pełny) | 554 | 65 (3 z cache) | 56816 | 115,3 | 9,04 | 1,94 | 54 | 14 | 23 | 35 | 76 | 344 | 8 |
| Polski punk, testowy | 137 | 10 | 14179 | 114,9 | 8,99 | 1,95 | 32 | 12 | 14 | 30 | 11 | 37 | 0 |
| Polski punk, ekonomiczny | 388 | 43 | 41760 | 114,5 | 9,00 | 1,95 | 32 | 12 | 19 | 31 | 48 | 226 | 19 |
| Polski punk, wysoki | 599 | 53 | 65944 | 114,6 | 9,00 | 1,94 | 32 | 12 | 25 | 26 | 97 | 370 | 37 |
| Post-punk, ekonomiczny | 262 | 31 | 27566 | 113,5 | 9,00 | 1,95 | 30 | 15 | 18 | 22 | 40 | 127 | 10 |
| Akustyczny, standardowy | 410 | 42 | 44622 | 116,2 | 9,00 | 1,95 | 28 | 20 | 16 | 29 | 71 | 206 | 39 |
| Hardcore (nieudana synchronizacja), ekonomiczny | 413 | 42 | 44476 | 117,1 | 9,13 | 1,95 | 21 | 74 | 16 | 19 | 41 | 197 | 45 |
| Elektroniczny bez tekstu, ekonomiczny | 336 | 29 | 36318 | 114,1 | 9,01 | 1,95 | 31 | 18 | 15 | 23 | 46 | 199 | 4 |

⁵ VRAM całej karty, próbkowany przed i po każdym wywołaniu. Obejmuje ≈ 1,9 GB pulpitu i innych programów, więc sam Qwen zajmuje ≈ 7,1 GB. Po zakończeniu serwer jest zatrzymywany, a VRAM wraca do poziomu wyjściowego.

Wnioski:

- Przepustowość jest stabilna: 113–117 tok/s.
- Czas zależy głównie od liczby klipów: etap promptów zajmuje 50–60 % całości (pakiety po 4 klipy, ≈ 450–550 tokenów na klip).
- Wznowienie korzysta z cache: wznowienie standardu po awarii trwało 136 s zamiast powtarzania całości.
- Utwór bez tekstu i nieudana synchronizacja nie spowalniają pracy.
- Etap koncepcji w hardcore (74 s) to 4 rundy poprawek: ponawiane były tylko koncepcje 2 i 3; koncepcja 1 została zachowana. Końcowe podobieństwo par wynosi 0,07–0,10.

## 9. Kontrole §14

| # | Kontrola | Wynik | Dowód |
|---|---|---|---|
| 1 | Interpretacja treści, nie tylko gatunku | PASS | Pola tematu, przesłania, narratora i konfliktu; fakty z ID wersów oddzielone od interpretacji modelu; `genre_note_pl`; prompt systemowy zakazuje wywodzenia estetyki z gatunku (przykład CC BY w sekcji 3). |
| 2 | Trzy różne koncepcje | PASS | Podobieństwo par < 0,45 wymuszane; CC BY 0,05–0,09; kontrola kliszy industrialnej. |
| 3 | Spójność postaci między scenami | PASS ⁶ | Niezmienne cechy z Bible są sprawdzane w każdym prompcie obrazu. Na 8 przebiegach (307 klipów) pozostały 2 zgłoszone klipy do ręcznej poprawki. |
| 4 | Spójność lokalizacji i epoki | PASS | `location_id` musi istnieć; pora dnia sprzeczna z lokalizacją daje ostrzeżenie; lokalizacja inna niż w scenie daje ostrzeżenie; epoka w Bible. |
| 5 | Pełne pokrycie osi czasu | PASS | `validate_timeline`: 0 błędów we wszystkich przebiegach; suma klatek = zakres. |
| 6 | Brak luk i nieplanowanych nakładek | PASS | Jw. Ujęcia ciągłe na siatce klatek; zakres źródła mieści się w klipie. |
| 7 | Cięcia zgodne z rytmem | PASS ⁶ | 92,6–100 % cięć na kandydatach muzycznych; hardcore 62 % z powodu luki beatów w P1 (sekcja 6). |
| 8 | Budżet przestrzegany | PASS | Klipy ≤ limit we wszystkich przebiegach. Przeliczenie budżetu w GUI bez LLM. |
| 9 | Ponowne użycie klipów | PASS | Refreny korzystają z materiału sceny źródłowej, łańcuchy powtórzeń są rozwiązywane. Przekroczenie limitu jest raportowane z sugestiami (sekcja 6). |
| 10 | Niepewne znaczniki P2 | PASS | Hardcore: 0 kotwic, 24 wersy przybliżone, 5 tylko znaczeniowych. Wersy przybliżone nie przesuwają scen (3 ostrzeżenia), są tylko słabymi kandydatami cięć. 0 błędów. |
| 11 | Brak wymyślonych czasów tekstu | PASS | LLM nie zwraca czasów (schematy). Wersy niedopasowane, ze zmienionym tekstem lub bez P2 nie mają czasu (testy jednostkowe). Przesunięcie P2 stosowane raz, SHA sprawdzane. |
| 12 | Regeneracja jednej sceny | PASS | Prawdziwy LLM: inne sceny bez zmian, zależne klipy `needs_update`. GUI: regeneracja jednego klipu. |
| 13 | Zachowanie zablokowanych elementów | PASS | Zablokowany klip lub scena: odmowa regeneracji i brak zmian (GUI, prawdziwy LLM, testy jednostkowe). |
| 14 | Eksport wszystkich formatów | PASS | 9 plików z nagłówkami. Wersje v001…v004 bez usuwania starych. Status `valid` / `has_errors` / `needs_update`. |
| 15 | Anulowanie i wznowienie | PASS | GUI z prawdziwym LLM: anulowanie w trakcie generowania, wznowienie z cache (naprawiony błąd 3 z sekcji 4). |
| 16 | Pełna regresja P1 i P2 | PASS | Sekcja 10. |

⁶ Kontrola działa i wykrywa problemy. Pozostałe przypadki to ograniczenia modelu lub danych P1, opisane w sekcji 6.

## 10. Regresja P1 i P2 (po zmianach P3, w tym nowa zakładka w `src/gui/app.py`)

| Test | Wynik |
|---|---|
| P1 GUI (`run_gui_checks.py`, CC BY „Bad Side”) | **20/20 PASS** ⁷ |
| P2 GUI (`run_lyrics_gui_checks.py`, zimna synchronizacja `--fresh`) | **21/21 PASS** |
| P1 testy techniczne (`run_technical_checks.py`) | **PASS** (`reports/TECHNICAL_CHECKS.json`) |
| P2 testy jednostkowe (`test_lyrics_units.py`) | **37/37 PASS** |

⁷ Analiza z cache silników. Ponowna analiza jednego segmentu z prawdziwym Music Flamingo: 54,5 s. Anulowanie w trakcie inferencji Music Flamingo: 1,54 s. Zimny start pełnej analizy sprawdzono w P3.0.

## 11. Ograniczenia

**Jakość modelu (Qwen3.5 9B)**

Pomimo reguł model:

- wpisuje cytaty tekstu jako napisy w kadrze;
- dodaje postać do `character_ids`, gdy widać tylko jej cień;
- zostawia pole `camera_movement` niezgodne z opisem ruchu w prompcie wideo (np. `static` przy „dolly out”) — **niewalidowane**;
- czasem wybiera koncepcję lub Bible z elementami, przed którymi przestrzegała jego własna interpretacja (np. „industrial” w C1 przykładu CC BY). Reguła kliszy blokuje tylko sytuację, gdy dotyczy ona co najmniej dwóch koncepcji.

Walidatory to heurystyki: wyrażenia regularne, rdzenie 5-literowe, odsetek ASCII. Mogą przepuścić błąd albo zgłosić fałszywy.

**Ocena artystyczna** wymaga człowieka. Raport rozdziela poprawność techniczną (mierzalną) od jakości (opisowej).

**Generatory i czas**

- Adaptery Wan 2.2 i LTX-Video są zbudowane wg publicznej dokumentacji i **niezweryfikowane** (generatory nie są instalowane w P3).
- Szacunki czasu generowania to założenia użytkownika.

**Dane i determinizm**

- Stały seed (7) daje powtarzalność. Wariant uzyskuje się przyciskami regeneracji (losowy nonce).
- Jakość cięć zależy od P1: luka beatów obniża odsetek cięć muzycznych.

**Wydajność:** kontekst do 24 576 tokenów zwiększa VRAM tylko dla długich etapów; przy 16 GB jest zapas.

**Drobne:** część liczb w podzakładce „Produkcja” GUI ma kropkę dziesiętną.

## 12. Zmienione i nowe pliki

Nowe:

- `src/director/__init__.py`, `adapters.py`, `budget.py`, `context.py`, `engine.py`, `export.py`, `llm.py`, `planner.py`, `schemas.py`, `stages.py`, `validate.py`
- `src/gui/director_tab.py`
- `scripts/run_director.py`, `scripts/test_director_units.py`, `scripts/run_director_gui_checks.py`
- `reports/RAPORT_P3_AI_DIRECTOR_STORYBOARD.md`, `reports/p3_evidence/*`

Zmienione:

- `src/gui/app.py` (zakładka „Reżyser”)
- `src/__init__.py` (0.3.0)
- `README.md` (opis P3, skrypty, ograniczenia)
- `reports/TECHNICAL_CHECKS.json` (wynik regresji)

Dane prywatne (wyniki utworów, teksty, scenariusze) pozostają w `projects/` i `temp/` poza repozytorium.
