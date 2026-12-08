# VClipMk 1.0.4 — naprawa kolejki storyboardu i udziału zespołu

Data: 2026-12-08 · wersja `1.0.4` · gałąź `main`.

Testy objęły istniejący projekt użytkownika (9:16, 480p, tryb półautomatyczny, udział zespołu 50 %, miejsce: mieszane). Nazwa projektu jest pominięta, bo ujawnia prywatny utwór. Nie powtarzano analizy muzyki ani etapów P1–P3. Nie zainstalowano żadnych modeli, nie uruchomiono etapu wideo ani benchmarków. Nic nie zostało zaakceptowane za użytkownika.

## 1. Rzeczywista przyczyna (dane projektu, kolejka P4, graf)

**Stan wejściowy (wersja 1.0.3):**

- Wszystkie 7 referencji głównych jest zaakceptowanych.
- 6 widoków pochodnych (pełna sylwetka i 3/4 dla CHAR_01, CHAR_81 i CHAR_82) jest wygenerowanych, ale niezaakceptowanych.
- CLIP_001–003 mają obrazy; CLIP_004 (Studio) i CLIP_005 (Koncert) nie mają obrazu.
- GUI pokazywało 100 %.

| Obraz | Konkretna przyczyna blokady |
|---|---|
| **CLIP_004** (Studio) | Zależał od `char:CHAR_81:full_body`, `char:CHAR_82:full_body`, `char:CHAR_01:full_body` i `loc:LOC_82:master`. Runner 1.0.3 w trybie innym niż automatyczny wymagał **zaakceptowanej** referencji, także dla widoku pochodnego. Widoki powstały w tym samym przebiegu i nikt ich nie zaakceptował, więc zadanie dostało status `blocked` („czeka na akceptację referencji char:CHAR_81:full_body”, 5 prób). |
| **CLIP_005** (Koncert) | Tak samo: `char:CHAR_82:three_quarter`, `char:CHAR_01:three_quarter`, `char:CHAR_81:three_quarter` i `loc:LOC_81:master` → `blocked`. |
| Zależności od CHAR_01 w klipach zespołu oraz CHAR_81/CHAR_82 w klipach fabuły | Fałszywe. `implied_characters` uznawał za „opis postaci” wspólne zdanie formatu („Vertical 9:16 composition, subject centred, full figure fits the tall frame.”), obecne w każdym prompcie i każdej referencji. Każda postać trafiała więc do każdej klatki, z dodatkowymi zależnościami i referencjami. |
| „Generuj brakujące” nic nie robi | Przycisk wybierał tylko brakujące klatki. Każde zadanie kończyło się natychmiast blokadą, bez żadnej informacji, co zaakceptować. |
| 100 % przy brakujących klatkach | `_on_finished` ustawiał pasek na 100 % na końcu zadania („zadanie skończone” = 100 %), niezależnie od istniejących obrazów. |
| Mylące komunikaty | Na slotach zostawały stare `blocked_pl` („czeka na akceptację referencji char:CHAR_01:master”), choć referencja główna była już zaakceptowana. |

## 2. Poprawki

- **Graf zależności** (`src/production/sbgraph.py`, nowy):
  - jedno źródło statusów dla runnera i GUI;
  - zależności wielopoziomowe: referencja główna → sylwetka / 3/4 / pozy → klatka startowa;
  - statusy z konkretnym powodem, np. „Oczekuje na zaakceptowanie referencji gitarzysty CHAR_82 (referencja główna)” — powód wskazuje najwcześniejszy element, na który trzeba zareagować;
  - osobne liczniki referencji i klatek, lista zadań gotowych do uruchomienia i wymagane działanie użytkownika.
- **Referencje tymczasowe:**
  - widok pochodny zaakceptowanej referencji głównej może być od razu użyty jako referencja (oznaczenie `provisional` w metadanych obrazu);
  - nadal czeka na decyzję użytkownika; jego odrzucenie regeneruje widok i unieważnia klatki z nim wykonane;
  - referencja główna i klatki wymagają akceptacji jak dotąd.
- **Automatyczna kolejka:**
  - jedno uruchomienie storyboardu włącza sesję `x_storyboard_auto`;
  - po każdej akceptacji, odrzuceniu, wyborze wersji i zakończonym przebiegu GUI sprawdza graf i uruchamia odblokowane obrazy w **jednym** procesie (`storyboard_auto`);
  - działa ochrona przed pętlą;
  - anulowanie zatrzymuje kontynuację, a akceptacja storyboardu kończy sesję;
  - „Generuj brakujące” pozostaje funkcją awaryjną;
  - „Akceptuj wszystkie poprawne” sama uruchamia odblokowane zadania.
- **Postęp i sekcje:**
  - zakładki „Referencje” i „Storyboard” (klatki w kolejności montażu), każda z licznikiem akceptacji;
  - postęp liczony z istniejących obrazów, nigdy „koniec zadania = 100 %”;
  - gdy nic nie może ruszyć, widoczne jest „Wymagane działanie: …”;
  - po zaakceptowaniu referencji widok przechodzi do storyboardu.
- **Różnorodność kadrów:**
  - referencje przenoszą tylko wygląd: „take only the identity from image i, not its pose, framing or background”; dla miejsca: „seen from the camera position described above”;
  - prawie identyczne kolejne ujęcia tej samej grupy (te same postacie, to samo miejsce, ten sam plan, podobieństwo promptu ≥ 0,5) dostają nieużyty w grupie plan;
  - plany fabuły: szeroki, średni, zbliżenie, profil, od tyłu, detal;
  - plany zespołu: cały zespół, muzyk, instrument z dłońmi, wokalista z profilu, kontrżur.
- **Wersja planera kolejki:**
  - `PLAN_VERSION = 1.0.4`; kolejka zaplanowana starszym kodem jest przebudowywana przy otwarciu projektu, bez generowania;
  - niezaakceptowane klatki ze zmienionym promptem dostają powód „nowy plan kadrów 1.0.4”;
  - stare wersje zostają w historii (`alternatives/`).
- **`implied_characters`** liczy tylko 10-wyrazowe fragmenty specyficzne dla jednej postaci. Pomija wspólne zdania formatu, opisy innych postaci oraz opisy miejsc i rekwizytów.
- **Udział zespołu:**
  - `band_report()` w etapie „Scenariusz” pokazuje tabelę: zadane / zaplanowane / czas [s] / unikalne klipy AI / ujęcia montażowe;
  - pokazuje też rozmieszczenie w tercjach utworu i limit klipów;
  - przy odchyleniu > 5 pkt proc. podaje konkretny konflikt budżetu. Budżet nie jest zmieniany.

**Błędy znalezione dopiero w teście rzeczywistego okna i naprawione:**

1. **Awaria workera P4 w trakcie przebiegu** (kod 2 po CLIP_003):
   - `save_queue()` podmieniał `image_queue.json` przez `os.replace` bez ponawiania;
   - GUI 1.0.4 czyta kolejkę przy każdym odświeżeniu, a na Windows otwarty czytelnik powoduje `PermissionError`;
   - poprawka: ponawianie zapisu, jak w `AssetStore.save()`.
2. **Utrata zapisów stanu z wątku zadania:**
   - flaga sesji automatycznej i `clear_error()` ustawiane w wątku zadania ginęły;
   - `refresh_status()` w wątku GUI wykonuje `state.reload()` i podmienia słownik przed zapisem wątku;
   - skutek: sesja się nie włączała, a po udanym przebiegu dalej widniało „Storyboard — błąd”;
   - poprawka: oba zapisy w wątku GUI przed startem zadania.
3. **Pozostałość `stale_reason_pl`:**
   - po wygenerowaniu nowej wersji slot miał status `generated`, ale zachowywał powód „nieaktualny”;
   - Storyboard pokazywał wtedy klatkę jako nieaktualną, a „Akceptuj wszystkie poprawne” ją pomijało;
   - poprawka: powód kasowany po udanym wygenerowaniu i przy przebudowie kolejki. „Nieaktualny” oznacza teraz wyłącznie status `stale`.
4. **QC „niedostępne” dla wszystkich obrazów projektu:**
   - `cv2.imread` nie otwiera ścieżek z polskimi znakami w nazwie projektu;
   - poprawka: `cv2.imdecode(np.fromfile(...))` w QC obrazów i wideo;
   - od CLIP_004 QC naprawdę działa (patrz ograniczenia).

## 3. Naprawa istniejącego projektu (rzeczywiste okno Qt)

Kopie zapasowe:

- przed zmianami: `temp/1_0_4_backup/` (`image_assets.json`, `image_queue.json`, `production.json`), odczyt sprawdzony;
- przed każdą korektą stanu: osobne kopie w `temp/1_0_4/`.

Test działał na prawdziwym, widocznym oknie aplikacji (platforma Qt `windows`, nie offscreen), z monitorem zapisów na C:. Sterowanie odbywało się przez widżety okna (`scripts/run_1_0_4_gui_repair.py`), a zrzuty okna są w `temp/1_0_4/screens/` (prywatne obrazy, poza git). Prośba o sterowanie myszą (computer use) wygasła bez odpowiedzi, więc kliknięcia wykonywał skrypt w procesie GUI.

| Krok | Wynik |
|---|---|
| Otwarcie projektu | Kolejka przebudowana planerem 1.0.4, bez generowania. CLIP_001–003 nieaktualne (nowy plan kadrów). Postęp 72 %, zakładki „Referencje — zaakceptowane 7/13”, „Storyboard — gotowe 0/5”. |
| Jedno kliknięcie „start” (przycisk etapu Storyboard) | Sesja automatyczna włączona, jeden proces P4. |
| Przebieg | CLIP_001–003: nowe wersje v002 (v001 zachowane w `alternatives/`). **CLIP_004 i CLIP_005: wygenerowane (v001)** z tymczasowymi widokami pochodnymi i zaakceptowanymi miejscami. |
| Stan końcowy | Storyboard 5/5 gotowe, 0/5 zaakceptowane, referencje 7/13 zaakceptowane, status etapu „do akceptacji”, brak błędu. Wymagane działanie: „Wszystkie klatki są gotowe — obejrzyj je i zaakceptuj”. Postęp 100 % dopiero przy komplecie klatek. |
| Kontrole | Akceptacje przed i po: 7 = 7 (nic nie zaakceptowano za użytkownika). Maksymalnie 1 generator naraz. Etap wideo nie uruchomiony. Bramka storyboardu niezaakceptowana. |
| Automatyczny start po akceptacji (kopia projektu w `temp/`) | Referencja główna CHAR_82 cofnięta do „oczekuje”. Klatki pokazały „Oczekuje na zaakceptowanie referencji gitarzysty CHAR_82 (referencja główna)” i „Wymagane działanie: Zaakceptuj referencje (3) …”. Akceptacja przyciskiem „Akceptuj” w GUI sama uruchomiła `storyboard_auto` („2 obrazów odblokowanych”); następnie anulowano, bez generowania kopii. Start przyciskiem zapisuje sesję i usuwa błąd poprzedniego przebiegu (sprawdzone po przeładowaniu stanu). |

Klatki po naprawie (referencje; „tymczasowa” = widok pochodny jeszcze niezaakceptowany przez użytkownika):

| Klatka | Plan | Referencje |
|---|---|---|
| CLIP_001 Fabuła | plan reżysera (średni) | CHAR_01 główna, LOC_01, PROP_01 |
| CLIP_002 Fabuła | **szeroki** (różnorodność) | CHAR_01 pełna sylwetka (tymczasowa), LOC_01, PROP_01 |
| CLIP_003 Fabuła | **średni, kąt 3/4** (różnorodność) | CHAR_01 portret 3/4 (tymczasowa), LOC_01, PROP_01 |
| CLIP_004 Studio | plan reżysera (szeroki) | CHAR_81 i CHAR_82 pełna sylwetka (tymczasowe), LOC_82 |
| CLIP_005 Koncert | plan reżysera (średni) | CHAR_82 portret 3/4 (tymczasowy), LOC_81 |

Wcześniej każda klatka fabuły używała referencji głównych wszystkich trzech postaci (fałszywe zależności).

**Korekty stanu projektu wykonane w trakcie testów** (każda z kopią przed zmianą):

- **Data akceptacji scenariusza.** Stary test `test_1_0_2_units.py` wywołał `accept_scenario()` na tym prawdziwym projekcie: test zakładał niekompletną analizę, którą użytkownik później uzupełnił. Zmieniła się tylko data akceptacji scenariusza; przywrócono pierwotną (`13:23:25 UTC`, ten sam odcisk `7c98e0ce…`). Test odtąd pomija projekt, który nie jest w stanie z raportu 1.0.2, i nigdy nie akceptuje prawdziwego scenariusza.
- **Wpis zadania `shots` w historii.** Pierwsza wersja skryptu testowego kliknęła „Generuj brakujące” etapu **Ujęcia** (dwa przyciski o tej samej nazwie). Aplikacja odmówiła („Nie rozpoczynam generowania wideo przed akceptacją storyboardu”, 0,0 s), wideo nie powstało. Wpis tego zadania usunięto z historii.
- **Nieaktualny błąd etapu.** Po przebiegu przerwanym błędem nr 1 w stanie został wpis `errors.storyboard`, którego wątek GUI nie skasował (błąd nr 2). Został usunięty.

## 4. Udział zespołu — rzeczywiste proporcje (zadane 50 %)

| Rodzaj | Zadane | Zaplanowane | Czas | Unikalne klipy AI | Ujęcia montażowe |
|---|---|---|---|---|---|
| Fabuła | 50 % | **50,0 %** | 35,50 s | 3 | 16 |
| Koncert | 25 % | **26,1 %** | 18,54 s | 1 | 10 |
| Studio | 25 % | **23,9 %** | 16,96 s | 1 | 8 |
| Zespół razem | 50 % | **50,0 %** | 35,50 s | 2 | 18 |

- Oś czasu: 71,0 s.
- Klipy AI: 5 przy limicie 5 (limit dotrzymany); ujęcia montażowe: 34.
- Udział zespołu w tercjach utworu: 41 % / 55 % / 53 %.
- Odchylenie: 0,0 pkt (w tolerancji ±5 pkt), brak konfliktu budżetu.
- Unikalne klipy i ujęcia montażowe są liczone i pokazywane osobno.

## 5. Testy

| Test | Wynik |
|---|---|
| `scripts/test_1_0_4_units.py` (graf, statusy, powody, tymczasowe referencje, postęp, akcja użytkownika, różnorodność, referencja = wygląd, `implied_characters`, raport zespołu i konflikt, sesja i kontynuacja po akceptacji, przebudowa kolejki, zapis kolejki przy otwartym pliku, pozostałość `stale_reason_pl`) | **48/48 PASS** (`reports/1_0_4_evidence/test_1_0_4_units.json`) |
| Rzeczywiste okno, projekt użytkownika (`gui_repair.json`) | **12/12 PASS** |
| Rzeczywiste okno, kopia projektu: akceptacja → automatyczny start (`gui_accept_copy.json`) | **10/10 PASS** |
| Rzeczywiste okno, widok końcowy bez kliknięć (`gui_final_view.json`) | **4/4 PASS** |
| `test_p4_units.py` | PASS. Dwa oczekiwania zaktualizowano do nowych komunikatów („Oczekuje na referencję …” / „Oczekuje na zaakceptowanie referencji …”). |
| `test_1_0_3_units.py` (z `test_1_0_3_regen.py`) | 83/83 PASS |
| `run_1_0_3_gui_checks.py` (offscreen) | PASS. Oczekiwanie sekcji „Zespół” przyjmuje nową tabelę „Zadane / Zaplanowane”. |
| `test_1_0_2_units.py`, `test_1_0_1_units.py`, `test_director_units.py` | PASS. W 1.0.2 blok prawdziwego projektu jest pominięty (SKIP). |
| Monitor zapisów na C: (`scripts/monitor_c_writes.py`, wszystkie przebiegi GUI) | Brak zapisów VClipMk na C:; strażnik zapisu: 0 wpisów. Poza szumem systemowym tylko logi Tailscale. W jednym przebiegu wystąpił znany, opisany w README cache shaderów sterownika NVIDIA (`%USERPROFILE%\AppData\Local\NVIDIA`). |

Dowody (`reports/1_0_4_evidence/`) nie zawierają obrazów, promptów, tekstu piosenki ani nazw postaci i miejsc z prywatnego scenariusza.

## 6. Ograniczenia i ryzyko

- **Treść Visual Bible z P3** (nie zmieniana: P3 się nie powtarza):
  - gitarzysta CHAR_82 jest opisany jako „niewidoczny / tylko głos”, a jego referencja główna pokazuje innego mężczyznę;
  - wokalista CHAR_81 jest tą samą osobą co narrator;
  - LOC_81 („koncert”) opisuje starszego mężczyznę nad jeziorem.

  Dlatego klatki zespołu pokazują narratora z gitarą. QC, które teraz działa, oznacza w CLIP_005 „twarz wyraźnie inna (SFace 0.11)” względem referencji CHAR_82. To decyzja dla użytkownika: zaakceptować, odrzucić (automatyczna regeneracja) albo poprawić scenariusz.
- **Różnorodność ujęć zespołu ogranicza budżet:** 1 klip koncertowy i 1 studyjny obsługują 18 ujęć montażowych. Budżet nie został zwiększony. Na poziomie montażu różnicują je fragmenty klipów.
- **Tła zaakceptowanych referencji głównych:** CHAR_01 siedzi nad wodą. Nowe sformułowanie („tylko tożsamość”) ogranicza kopiowanie tła, ale go nie wyklucza; ocena wymaga oka użytkownika.
- **Widoki pochodne** (6) i wszystkie klatki **czekają na akceptację użytkownika**. Akceptacja, odrzucenie lub zmiana wersji uruchamia dalszą kolejkę automatycznie.
- **Wyścig `state.reload()`** dotyczy także innych zapisów stanu wykonywanych w wątkach zadań (np. czasy etapów). Poprawiono przypadki wpływające na storyboard: sesja i błąd etapu. Pozostałe są ryzykiem ogólnym, do osobnego przeglądu.
- **Sterowanie oknem** wykonywał skrypt w procesie GUI (kliknięcia widżetów, prawdziwe okno Windows), a nie mysz systemowa: prośba o dostęp computer use wygasła bez odpowiedzi.

**Status: naprawione i przetestowane w rzeczywistym oknie (PASS).**
