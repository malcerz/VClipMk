# VClipMk 1.0.8 — pierwszeństwo Banku klipów

9 grudnia 2026 · gałąź `main`

## Diagnoza projektu 1.0.7

Aktywny bank zawierał 19 filmów Google Flow przypisanych do `malcerzpostwave_41508f`. Wszystkie miały status `pending` i `accepted=0`. Import 1.0.7 zostawiał decyzję użytkownikowi, a wyszukiwanie produkcyjne wymagało akceptacji. W formacie 9:16 było osiem klipów koncertowych i cztery studyjne. W 16:9 było sześć koncertowych i jeden studyjny. Wszystkie miały `no_vocals` i trwały około 7,92 s.

Zapis prostego interfejsu i budżet Reżysera zgadzały się co do formatu 9:16, koncertu, identyfikatora zespołu, limitu banku 100% i włączonego generowania braków. Scenariusz zaplanował 14 klipów koncertowych `no_vocals` oraz siedem fabularnych. BPM był pusty w całym banku i służył wyłącznie do punktacji. Format, miejsce i tryb wokalny dawały osiem potencjalnych źródeł przed sprawdzeniem akceptacji. Wykluczenie wcześniej użytego źródła uniemożliwiało pokrycie 14 miejsc nawet po zaakceptowaniu ośmiu klipów.

W 1.0.7 dobór już następował w montażu P3 przed P4 i P5, po zbudowaniu Visual Bible i po przydzieleniu slotów występu do budżetu AI. Zapis zespołu MalcerzPostWave zawierał nazwę i styl, z pustym składem, wykazem instrumentów, miejscami i referencjami. Metadane filmów zawierały m.in. gitarę, bas oraz identyfikatory mediów Flow. Reżyser tworzył osobny skład CHAR_81–85. Identyfikatory mediów Flow nie odsyłały do lokalnych plików referencyjnych. Funkcja rejestracji gotowego filmu istniała w kodzie, lecz przebieg produkcji jej nie wywoływał. P4 i P5 nadal traktowały oznaczone ujęcia jako zadania do wygenerowania.

## Zmiana

P3 wczytuje definicję wybranego zespołu i katalog filmów przed tworzeniem storyboardu. Planer maksymalizuje czas pasujących slotów w ramach limitu występu, preferuje różne nagrania i może ponownie użyć dostępnego źródła. Akceptacja, tożsamość zespołu, format, miejsce, tryb wokalny i wymagany zakres źródła pozostają warunkami dopasowania. Instrument, kadr i tempo pomagają ocenić kandydatów przy dostępnych metadanych. Klipy instrumentalne mogą być przebitkami podczas śpiewu. Ujęcia związane z konkretnym wokalem pozostają poza doborem. Gdy wybrany zespół nie ma zapisanej definicji, brakujące ujęcia otrzymują komunikat zamiast zastępczej obsady.

Storyboard pokazuje miniaturę z istniejącego MP4, oznaczenie **BANK — Google Flow**, odtwarzanie i wybór zgodnej alternatywy. Dopasowania omijają kolejki P4 i P5. Do projektu trafia dowiązanie lub kopia roboczego MP4, a bank zachowuje oryginalny plik. P4 wykorzystuje dostępne widoki referencyjne z definicji zespołu. Scenariusz pokazuje liczbę źródeł, miejsc w planie, nowych klipów AI i ujęć fabularnych, udział czasowy oraz szacowany czas zaoszczędzony na P4 i P5.

Przycisk **Dobierz ponownie klipy z banku** zapisuje kolejną wersję planu występu. Zachowuje fabułę, cięcia, analizę muzyki, mapę wokalną, synchronizację tekstu i wcześniejsze pliki. W istniejącym projekcie zaakceptuj odpowiednie materiały w Banku klipów, a następnie użyj tego przycisku.

## Weryfikacja

Bank i projekt skopiowano na `J:`. Wyłącznie w kopii bazy zaakceptowano 19 filmów. Każdy przeszedł sprawdzenie dostępności w swoim formacie i miejscu. W próbach ekranowych zachowano ustawione w projekcie miejsce koncertowe.

| Format | Limit banku | Miejsca w planie / unikalne MP4 | Czas występu z banku | Czas całego teledysku z banku |
|---|---:|---:|---:|---:|
| 9:16 | 0% | 0 / 0 | 0% | 0% |
| 9:16 | 50% | 6 / 6 | 49,96% | 34,92% |
| 9:16 | 100% | 14 / 8 | 100% | 69,89% |
| 16:9 | 0% | 0 / 0 | 0% | 0% |
| 16:9 | 50% | 6 / 6 | 49,96% | 34,92% |
| 16:9 | 100% | 14 / 6 | 100% | 69,89% |

Testy jednostkowe i regresyjne zaliczono **14/14**. Na kopii potwierdzono wybór i zamianę klipu, miniatury zgodne z bankiem, odtworzenie pionowego MP4 w Qt, pominięcie banku także w wymuszonych kolejkach P4/P5, odmowę dopasowania klipu do ujęcia związanego z wokalem oraz zgodność SHA-256 fabuły, analizy, mapy wokalnej i synchronizacji tekstu. Eksport lokalny P6 trwa 4,29 s, ma rozdzielczość 480 × 854 i dźwięk z utworu. Test wykorzystał istniejące nagrania i obył się bez uruchamiania modeli generatywnych, instalacji modeli oraz benchmarków. Aktywny bank nadal zawiera 19 materiałów do akceptacji. Pliki projektu i nagrania z testu pozostają lokalne. [Wyniki weryfikacji](1_0_8_evidence/verification.json)

Pierwszy przebieg Qt z domyślną konfiguracją sprzętową pokazał aktywność w katalogu NVIDIA na C:. Podgląd Qt skonfigurowano do dekodowania programowego w środowisku procesu VClipMk. Końcowy odczyt monitora C: nie wykazał zapisów danych VClipMk poza J: ani wpisów strażnika zapisu. [Ustawienia dekodowania Qt Multimedia](https://doc.qt.io/qtforpython-6.11/overviews/qtmultimedia-advanced-ffmpeg-configuration.html#configure-hardware-acceleration-in-backends)
