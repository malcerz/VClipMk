# VClipMk 1.0.9 — uzupełnianie banku i referencje zespołów

10 grudnia 2026 · gałąź `main`

## Diagnoza (storyboard 30/40, 75%)

Projekt użytkownika (`…_fdb0067d`, 16:9, koncert, zespół `malcerzpostwave_41508f`, limit banku 80%) ma 40 ujęć zespołu, wszystkie `gear_detail` / `no_vocals`. Bank zawiera 6 zaakceptowanych klipów koncertowych 16:9 tego zespołu, każdy pasuje do każdego z 40 ujęć.

Zablokowanie nie wynikało z braku pasujących klipów. Powodem był limit udziału banku:

- 30 ujęć wypełniło limit dokładnie (3513 z 3513,6 dozwolonych klatek).
- Pozostałe 10 ujęć (CLIP_022, 027, 032 i 034–040) trafiło do „generuj brakujące”.
- Definicja zespołu MalcerzPostWave z importu Google Flow ma pusty skład, więc generowanie było niemożliwe i ujęcia dostały status `bank_unavailable`.
- Planer wykrywał ten problem, ale scenariusz nadal dało się zaakceptować. Storyboard zatrzymywał się dopiero na 75%.

## Zmiany

1. **Dobór klipów** (`src/clipbank/integrate.py`)
   - Jeśli ujęcia nie da się wygenerować z definicją zespołu, dostaje zgodny klip **tego samego zespołu** także ponad limit. Takie ujęcie ma oznaczenie `bank_over_cap` i komunikat.
   - Kolejność wyboru rozkłada użycia na dostępne nagrania.
   - Warunki twarde się nie zmieniły: zespół, orientacja, miejsce występu, tryb wokalny i długość źródła.
   - Instrumentalista i kąt kamery wpływają tylko na ranking.
   - Zespołów nie mieszamy.
   - Gdy zespół ma definicję, limit obowiązuje jak w 1.0.8, a ujęcia ponad limit są generowane.
2. **Definicja zespołu w ClipBank**
   - Zakładka Bank klipów ma nowy przycisk **Edytuj zespół** z dziewięcioma rodzajami referencji: wokalista, wokalistka, gitarzysta, basista, perkusista, inni muzycy, cały zespół, scena koncertowa i studio nagraniowe.
   - Referencje można dodawać pojedynczo, z katalogu albo z ZIP. Nazwy takie jak `01_female_vocalist.png` … `07_recording_studio.png` (także polskie, np. `wokalistka`, `perkusista`) są rozpoznawane automatycznie. Nierozpoznane pliki są wypisywane do ręcznego przypisania.
   - Żadna referencja nie jest wymagana.
   - Pliki są zapisywane globalnie w `ClipBank/bands/<zespół>/refs/`, wspólnie dla 16:9 i 9:16. Uszkodzony obraz zostaje odrzucony od razu.
   - Na podstawie referencji powstaje skład `CHAR_8x`. Istniejący muzycy zachowują opisy, a referencja zastępuje tylko ich zdjęcie. Wokaliści nie mają instrumentu.
3. **Generowanie brakujących klipów**
   - Ujęcia ponad limit dostają muzyków zdefiniowanych w referencjach.
   - P4 używa zdjęć z banku jako referencji (`external_reference`), bez generowania nowych postaci.
   - Po akceptacji ujęć prosty interfejs proponuje zapis nowych klipów instrumentalnych do banku zespołu z projektu, nigdy do innego zespołu.
4. **Walidacja przed storyboardem**
   - `bank_coverage()` liczy ujęcia pokryte przez bank, ujęcia do wygenerowania, ujęcia nierozwiązane i brakujące referencje. Do tego dodaje propozycje: uzupełnienie brakujących ujęć, import referencji, większe wykorzystanie istniejących klipów albo zmianę rodzaju lub miejsca ujęcia.
   - Nierozwiązane ujęcia blokują akceptację scenariusza.
   - Start storyboardu z takim planem zatrzymuje się przed wygenerowaniem pierwszego obrazu.
5. **Naprawa bieżącego projektu**
   - Przycisk **Uzupełnij brakujące ujęcia** (`rematch_missing_bank`) dobiera ponownie tylko nierozwiązane ujęcia. Dotychczasowe przypisania zostają zablokowane.
   - Gdy zespół ma referencje, można wybrać ponowne użycie klipów z banku albo generowanie z referencji.
   - Nie są powtarzane: analiza muzyki, synchronizacja tekstu, scenariusz ani gotowe generacje.
   - Kolejka storyboardu wznawia się automatycznie.
6. **Zgodność wstecz:** odcisk zależności Visual Bible pomija pole `references`. Istniejące scenariusze nie wymagają aktualizacji po przejściu na 1.0.9.

## Weryfikacja

Weryfikację wykonano na kopiach projektu w `J:\VClipMk\projects\`. Oryginał nie był modyfikowany. Wyniki: [verify.json](1_0_9_evidence/verify.json) (skrypt `scripts/run_1_0_9_verify.py`).

| Sprawdzenie | Wynik |
|---|---|
| Pokrycie przed naprawą | z banku 30, nierozwiązane 10, propozycja „Uzupełnij brakujące ujęcia (10 z 10)” |
| Akceptacja scenariusza z 10 nierozwiązanymi | zablokowana, z opisem i propozycjami |
| Start storyboardu z takim planem | zatrzymany przed wygenerowaniem obrazów |
| **A. Uzupełnienie z banku** (bez referencji) | 40/40 z banku (30 w limicie, 10 ponad limit), 6 nagrań, jeden zespół, czas 7,9 s |
| Storyboard po naprawie | 40/40 klatek, 100%, kolejka wznowiona, nic do generowania |
| Zachowane klatki | 30/30 bez zmian, wszystkie wcześniejsze wersje zachowane |
| Analiza, mapa wokalna, tekst, interpretacja, fabuła, plan ujęć | SHA-256 bez zmian, wszystkie etapy Reżysera `done` |
| **B. Referencje** (tymczasowa kopia banku, syntetyczny ZIP 7 plików) | rozpoznane 7/7 rodzajów, skład: wokalistka (bez instrumentu), gitara, bas, perkusja, scena i studio z referencją |
| Plan po imporcie referencji | 30 z banku, 10 do wygenerowania, każde z muzykami zespołu, 0 nierozwiązanych |
| Kolejka P4 | 5 referencji z banku (4 muzyków + scena), 10 klatek startowych, 0 nowych postaci, 30 klatek bez zmian |

Testy jednostkowe zaliczono **9/9** (`scripts/test_1_0_9_clipbank_refs.py`). Regresja: 1.0.8 6/6, 1.0.7 5/5, 1.0.6 8/8, 1.0.5 57/57. Testy 1.0.4 dały 45/48. Trzy nieudane sprawdzenia oczekują `PLAN_VERSION 1.0.4`, a od 1.0.8 planer ma wersję `1.0.8`. To wcześniejsza rozbieżność niezwiązana z tą zmianą.

Test dymny GUI offscreen: przycisk „Edytuj zespół”, import ZIP w oknie, zapis i ponowne otwarcie okna, przyciski etapu Scenariusz.

Nie generowano obrazów, wideo ani teledysku. Nie uruchamiano modeli, nie instalowano ich i nie wykonywano benchmarków. Referencje testowe to jednokolorowe obrazy syntetyczne.

Zmiana dotyczy wyłącznie kodu Python i nie dodaje komponentu natywnego. Strażnik zapisu nie zarejestrował nowych wpisów (`logs/write_guard.log`). Pliki tymczasowe (kopia banku z dowiązaniami, rozpakowany ZIP) powstały w `J:\VClipMk\temp` i zostały usunięte.

Kopie projektu `…_109verify` i `…_109refs` zostają na `J:` jako dowód. Dobór w kopii A zapisał w globalnym banku historię użycia klipów dla projektu `…_109verify`.

## W istniejącym projekcie

1. Otwórz projekt i kliknij **Uzupełnij brakujące ujęcia** (Scenariusz → Bank klipów). Brakujące 10 ujęć dostanie klipy MalcerzPostWave, a storyboard wznowi się od 30/40.
2. Opcjonalnie: Bank klipów → **Edytuj zespół** → zaimportuj katalog lub ZIP referencji. Kolejne braki zostaną wtedy wygenerowane z muzykami tego zespołu.
