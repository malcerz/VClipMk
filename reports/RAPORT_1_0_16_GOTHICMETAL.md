# VClipMk 1.0.16 — GothicMetal

16 grudnia 2026 r. · Import lokalny i planowanie zakończone.

## Zawartość banku

| Miejsce | Klipy 16:9 | Klipy 9:16 | A2V 16:9 | A2V 9:16 |
|---|---:|---:|---:|---:|
| Studio | 1 | 2 | 2 | 2 |
| Koncert łącznie | 3 | 5 | 2 | 2 |
| ↳ klub | 0 | 4 | wspólne | wspólne |
| ↳ stadion | 3 | 1 | wspólne | wspólne |
| Razem | 4 | 7 | 4 | 4 |

Identyfikator zespołu to `gothicmetal`, wokalistki `CHAR_81` w obrębie tego zespołu. Archiwum opisuje scenę jako Stage, więc koncertowe obrazy są wspólne. Plan z podtypem club w 16:9 zwraca zero dopasowań. Zwykły wybór koncertu obejmuje oba podtypy. Studio 16:9 ma jeden klip, więc powtórki są tam nieuniknione.

Źródła pozostały w `ClipBank/Incoming/GothicMetal`. Skrypt `python -m scripts.import_gothicmetal` z projektowego venv archiwizuje manifest w `ClipBank/bands/gothicmetal/flow`. Do banku trafiło 11 klipów po 8 s, w tym 7 planów całego zespołu, 2 od tyłu i 2 z widowni. Zaakceptowano je na podstawie manifestu no_vocals i kontroli technicznej, bez oceny wizualnej. Import nie tworzył miniatur. FFmpeg skopiował strumienie wideo bez rekompresji. Sondowanie potwierdziło brak audio w 11 kopiach roboczych.

Sprawdzono SHA-256 oryginałów, 8 plików JPEG z ZIP i kompletu 11 referencji. Wspólne zdjęcie gitarzysty i perkusisty przypisano do obu ról. Referencje tożsamości pozostają poza pulą startową. Pliki prywatne i baza pozostają na J:.

## Planowanie i weryfikacja

Importer zachowuje venueSubtype, aspectRatio, sourceReferenceName, vocalMode oraz shotType. Sprawdza orientację filmu i pomija zakazy w opisie. Materiały bez identyfikacji wymagają wskazania zespołu. Plan bankowy omija detale instrumentalne, preferuje rzadziej używane klipy i przy remisie unika ostatnio wybranego. Gotowe obrazy wokalistki trafiają do projektu jako kopie identyczne bajtowo.

Przeszło 6 testów z następującego zestawu unittest uruchomionego po imporcie src.

- `tests.test_1_0_16_gothicmetal`
- `tests.test_1_0_15_ltx_a2v.TestA2VRules`
- `tests.test_1_0_13_lipsync_pipeline.TestLipSyncPipeline1013.test_vocal_planning_and_instrumental_protection`

Dla każdego z czterech wariantów sprawdzono plan 24 s, następnie 10 przypisań klipów i 4 przypisania A2V w kolejności A–B–A–B. Zweryfikowano izolację zespołu i wokalistki, podtyp klubu, zgodność metadanych, SHA-256 wejścia wideo, ponowne wczytanie oraz pustą kolejkę P4 dla gotowych klatek również przy wymuszeniu. Logikę liczników GUI sprawdzono na zastępczych kontrolkach bez otwierania okna. Test integracyjny wymaga lokalnej paczki i jest pomijany bez zespołu.

Nie generowano obrazów ani filmów, nie pobierano modeli. Nie sprawdzano jakości renderingu ani synchronizacji ust. Nie dodano nowego silnika ani zależności. Nie prowadzono pomiaru natywnych zapisów na C:.
