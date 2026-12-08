# VClipMk 1.0.5 — Reżyser: zespół niezależny od fabuły, kontrola definicji, różnorodność ujęć

Data: 2026-12-08 · wersja `1.0.5` · gałąź `main`.

**Status: PASS z jednym zastrzeżeniem** — obraz sceny koncertowej z pierwszego przebiegu pokazywał muzyków (pkt 5).

Testy wykonano wyłącznie na **kopii** projektu użytkownika w `temp/1_0_5/copy/` (9:16, 480p, metal z wokalem, udział zespołu 50 %, limit 5 klipów AI). Nazwa projektu jest pominięta, bo ujawnia prywatny utwór. Odcisk oryginału (analiza, tekst, etapy reżysera, zaakceptowane obrazy) jest identyczny przed i po testach.

Ograniczenia testów:
- Nie powtarzano P1/P2.
- Nie generowano klipów wideo ani teledysku.
- Nie instalowano modeli i nie robiono benchmarków.
- Nic nie zostało zaakceptowane za użytkownika.

## 1. Przyczyny w projekcie użytkownika (stan 1.0.4)

Kontrola wykryła 11 błędów zespołu:

| Element | Błąd |
|---|---|
| Skład | Tylko wokalista i gitarzysta. Dla metalu opis instrumentacji był pusty, więc nie dodano basu ani perkusji. |
| CHAR_81 (wokalista) | Wygląd skopiowany z narratora fabuły (nakładanie 0,45). Prompt nie pokazywał śpiewu ani mikrofonu. Przyczyna: prompt etapu 3b zawierał postacie i miejsca koncepcji fabularnej. |
| CHAR_82 (gitarzysta) | Opisany jako „niewidoczny”. Prompt referencyjny nie opisywał osoby. |
| LOC_81 (koncert) | Miejsce z fabuły z osobą starszą, bez sceny, nagłośnienia i świateł. |
| LOC_82 (studio) | Abstrakcyjne, z dłonią, bez wyposażenia studia. |
| Instrumenty | Brak definicji. |
| Walidacja | `merge_llm` sprawdzał tylko język i liczbę cech, więc te błędy przechodziły. |

Powtarzalność: CLIP_005 (Koncert) był użyty 10× (jeden kadr „single_musician”), a CLIP_004 (Studio) 8×.

## 2. Zmiany

**Visual Bible w sześciu niezależnych sekcjach** (`bible.band.sections`):
- postacie fabularne, muzycy, lokalizacje fabularne, scena koncertowa, studio i instrumenty (`INSTR_81…`);
- domyślnie `vocalist_is_story_character = false`;
- ci sami muzycy (`CHAR_8x`) występują na koncercie i w studiu;
- prompt 3b nie dostaje już postaci ani miejsc historii, tylko tytuł, estetykę i epokę oraz twarde zasady zespołu;
- etap fabuły nie używa muzyków ani scen występu;
- skład wynika z gatunku: rock i metal mają zawsze gitarę, bas i perkusję, a wokalistę tylko gdy utwór ma śpiew.

**Kontrola** (`src/director/bandcheck.py`). Sprawdzane są:
- rola i widoczność muzyka;
- instrument zgodny z rolą (gitarzysta gitara, basista bas, perkusista perkusja, wokalista mikrofon lub śpiew);
- czy muzyk nie kopiuje postaci fabularnej;
- czy scena i studio są rzeczywistymi, pustymi miejscami, nie abstrakcją ani miejscem z fabuły — także bez wykonawców w opisie;
- sprzeczności w promptach („no people” przy muzykach, „niewidoczny”);
- obce referencje postaci i miejsc;
- plan perkusji bez perkusisty.

Błędna pozycja jest regenerowana **pojedynczo** (`ETAP 3b — POPRAWA`, do 2 rund, potem definicja deterministyczna), razem z zależnymi promptami. Błędy trafiają też do `validate_all`, więc blokują akceptację.

**Budżet klipów** (`bandcheck.repetition`, GUI „Powtarzalność materiału”):
- dla każdego rodzaju (Fabuła, Koncert, Studio, Razem): unikalne klipy, ujęcia montażowe, średnia i maksimum wykorzystań, rekomendowany budżet;
- ostrzeżenie przy ≥ 5 wykorzystaniach jednego klipu;
- budżet nie jest zwiększany automatycznie.

**Różnorodność** (`performance.coverage_plan`). Kolejność:
- cały zespół → wokalista → każdy instrumentalista (perkusista przy zestawie) → zbliżenia instrumentów → publiczność lub reżyserka → widok ze sceny → kontrżur, dłonie, detal;
- plan wynika z faktycznego składu;
- kąty kamery są różne w obrębie miejsca;
- klip używany ≥ 3× dostaje ruch kamery wokół wykonawców (`orbit`), więc kolejne fragmenty pokazują inny kąt, a nie tylko inne przycięcie;
- przy jednym klipie na miejsce drugi klip pokazuje muzyka, a nie drugi raz cały zespół.

**„Popraw zespół”** (`Director.repair_band`, `Orchestrator.repair_band`, przycisk w etapie Scenariusz):
- regeneruje tylko muzyków, scenę, studio, instrumenty, ujęcia i prompty zespołu;
- fabuła, analiza, prompty fabularne, zaakceptowane obrazy fabularne i wersje scenariusza zostają;
- powstaje nowa wersja, a scenariusz wymaga ponownej akceptacji;
- zaakceptowane referencje zespołu, które nie pasują do nowej definicji, wracają do kolejki jako nieaktualne; poprzednie wersje zostają w historii.

**Stan projektu** (`ProductionState`):
- blokada per plik i scalenie trójstronne (`merge3`, listy zadań scalane po `id`);
- `reload()` scala w miejscu, więc lokalne zmiany nie giną;
- `save()` nakłada zmiany instancji na aktualny stan z dysku;
- `transaction()` i `update(fn)`;
- wszystkie zapisy orkiestratora, projektów i GUI przechodzą przez `state.update`.

## 3. Testy

| Test | Wynik |
|---|---|
| `scripts/test_1_0_5_units.py` | **57/57 PASS**. Obejmuje: skład, kontrolę, różnorodność, powtarzalność, wyścig stanu, Reżysera 50 % i 100 % (atrapa LLM), naprawę na kopii. |
| Wyścig stanu | 150 zapisów wątku + `reload()` GUI + druga instancja: 0 utraconych. Stary mechanizm w tym samym teście: utracone (counter 144/150). |
| Regresja: test_1_0_4 / 1_0_3 / 1_0_2 / 1_0_1 / director / p4 / p71_recovery | 48/48 · 83/83 · 11/11 · 26/26 · 34/34 · 92/92 · 15/15 PASS |
| Rzeczywiste GUI (Qt `windows`, kopia) — `band_check_gui.json` | **12/12 PASS** |
| Weryfikacja kopii po naprawie (Qwen, :11435) — `band_check_verify.json` | **25/25 PASS** |
| Udział zespołu 100 % (kopia) — `band_check_full100.json` | **10/10 PASS** |
| Obrazy (koncert + studio, kopia) — `band_check_images.json` | 3/3 PASS, z zastrzeżeniem z pkt 5 |
| Zapis na C: (`monitor_c_writes`, GUI / obrazy / 100 %) | Strażnik zapisów: 0 wpisów. Zmiany na C: to wyłącznie tło systemu (MSI Center, Tailscale). |

Szczegóły rzeczywistego GUI (12/12):
- przycisk „Popraw zespół” jest widoczny;
- przed naprawą widać sekcje Muzycy / Scena koncertowa / Studio, czerwone błędy kontroli i tabelę powtarzalności;
- kliknięcie uruchamia jedno zadanie `band_repair` (Qwen), które kończy się po 44–66 s;
- po naprawie: zielona kontrola, scenariusz do akceptacji, nic nie zaakceptowano.

Szczegóły weryfikacji kopii (25/25):
- zachowane: interpretacja, koncepcje, fabuła, analiza, tekst, klipy i prompty fabularne, wersje v001–v002 (dodana v003) oraz pliki zaakceptowanych obrazów fabularnych;
- skład: wokal, gitara, bas, perkusja, każdy z instrumentem;
- 0 błędów definicji i promptów, walidacja Reżysera bez błędów;
- kadry: cały zespół i profil wokalisty;
- referencje CHAR_81, CHAR_82, LOC_81 i LOC_82 wróciły do kolejki, a fabularne są nadal zaakceptowane.

W ostatnim przebiegu Qwen popełnił 2 błędy:
- CHAR_81 bez mikrofonu — poprawiony regeneracją pojedynczej pozycji (1 runda);
- LOC_81 z perkusistą w opisie — 2 rundy bez skutku, więc użyto definicji deterministycznej (pustej sceny klubowej).

Przy udziale 100 % (limit 5 klipów, bez zwiększania):
- 2 klipy koncertowe i 3 studyjne;
- plany: cały zespół (koncert i studio), profil wokalisty, gitarzysta, basista;
- 5 różnych kątów kamery, 0 błędów promptów;
- maksymalnie 8 wykorzystań klipu, rekomendacja 12 klipów pokazana bez zmiany budżetu.

Powtarzalność przy 50 % po naprawie:
- Koncert: 1 klip na 10 ujęć, Studio: 1 klip na 8 ujęć;
- ostrzeżenie „mała różnorodność” i rekomendacja 13 klipów AI (obecnie 5) są widoczne w GUI;
- budżet nie został zmieniony.

## 4. Pliki

**Nowe:**
- `src/director/bandcheck.py`
- `scripts/test_1_0_5_units.py`
- `scripts/run_1_0_5_band_check.py`
- `reports/1_0_5_evidence/*.json` (bez nazw, tekstów i promptów)

**Zmienione:**
- `src/director/{performance,stages,engine}.py`
- `src/production/{state,orchestrator,projects}.py`
- `src/gui/production_view.py`
- `scripts/test_1_0_2_units.py` (blok projektu użytkownika działa teraz na kopii)
- `README.md`, `src/__init__.py`

## 5. Ograniczenia i ryzyko

**Obraz koncertu (pierwszy przebieg).** Definicja LOC_81 od Qwena wymieniała muzyków („Four musicians are visible…”), a kontrola sprawdzała wtedy tylko osoby w prompcie referencyjnym. Wygenerowany obraz pokazywał więc prawdziwą scenę (podest, kolumny, perkusja), ale z zespołem.
- Obraz studia był poprawny: konsola, panele akustyczne, mikrofon, bez ludzi.
- Kontrolę rozszerzono o wykonawców w całym opisie miejsca, a zasady 3b mówią to wprost.
- W powtórzonym przebiegu taka definicja została odrzucona i zastąpiona pustą sceną.
- Nowego obrazu nie wygenerowano z powodu limitu 2 obrazów. Status obrazu koncertu: **NOT PROVEN** dla nowej definicji.

**Inne ograniczenia:**
- Przy limicie 5 klipów nie każdy muzyk dostaje własne ujęcie (przy 100 % perkusista występuje tylko w ujęciach całego zespołu). Pokazuje to rekomendacja budżetu.
- Wykrywanie sprzeczności opiera się na słowach kluczowych (angielski + polski): możliwe są fałszywe alarmy. Kończą się one regeneracją albo definicją deterministyczną, nigdy blokadą bez wyjścia.
- `PLANNER_VERSION` i `PLAN_VERSION` nie zmieniły się, więc istniejące projekty nie są przeliczane przy otwarciu. Poprawa zespołu działa tylko na żądanie (przycisk) albo przy nowym scenariuszu.

Zrzuty i obrazy testowe są prywatne i zostały w `temp/1_0_5/` (poza git).
