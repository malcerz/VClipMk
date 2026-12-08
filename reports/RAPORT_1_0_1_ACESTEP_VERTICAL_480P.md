# VClipMk 1.0.1 — import ACE-Step, tryb społecznościowy 9:16 i 480p

Data: 2026-12-08 · Etap: 1.0.1 · Sprzęt: RTX 5070 Ti 16 GB · Wszystkie dane na `J:\VClipMk` (bez nowych modeli i komponentów).

## 1. Zakres zmian

| Obszar | Zmiana | Pliki |
|---|---|---|
| ACE-Step | Istniejący importer P7 rozszerzony (bez duplikowania logiki): automatyczne parowanie `utwór.mp3` → `utwór.json` (tylko JSON z polami ACE-Step), parowanie plików przeciągniętych razem, import `lyrics, caption, bpm, keyscale, timesignature, vocal_language, duration` + sekcje; `audio_codes` i 44 techniczne parametry generowania są pomijane. Porównanie deklaracji z pomiarem P1 zapisywane w `acestep_metadata.json` (BPM z dopuszczeniem odczytu w połowie/podwojonego tempa, tonacja, metrum, długość); wskazówki dla Reżysera zawierają `caption` i informację, że obowiązuje pomiar. Tekst z JSON trafia do pola tekstu i pozostaje edytowalny. | `src/production/acestep.py`, `orchestrator.py` |
| Format | Nowy moduł `src/production/formats.py` (format projektu, tabele rozdzielczości, instrukcje kompozycji). Format zapisany w projekcie i w ustawieniach Reżysera (jedno źródło dla trybu prostego i zakładki „Reżyser”). | `formats.py`, `state.py`, `orchestrator.py` |
| P3 Reżyser | Dla 9:16 instrukcja kompozycji pionowej w etapach Visual Bible, historia/sceny, plan ujęć i prompty (dla 16:9 treść promptów bez zmian — cache LLM projektów 1.0.0 ważny). Budżet 720×1280. Odciski etapów historia/plan ujęć uwzględniają format tylko gdy ≠ 16:9. | `director/engine.py`, `director/stages.py` |
| P4 / P5 | Klatki kluczowe i ruch generowane natywnie pionowo (dopisek „Vertical 9:16 portrait composition” tylko dla 9:16). Klatki i klipy w innej orientacji niż projekt stają się nieaktualne (nowa wersja, stara zachowana; zablokowane tylko oznaczone). Rozdzielczość generowania 480p/720p przekazywana do P5 (`resolution_tier`), wymiary wg wielokrotności modelu. | `imagegen/plan.py`, `imagegen/runner.py`, `videogen/plan.py`, `videogen/assets.py`, `videogen/runner.py` |
| P6 / P7 | Renderer, `prepare_plan` i `postprocess.produce` zawsze eksportują w orientacji projektu (także z zakładek zaawansowanych). 480p (854×480 / 480×854) w profilach i interfejsie. Eksport nie większy niż materiał AI → FFmpeg Lanczos bez skalowania AI. Napisy 9:16: bezpieczny obszar Shorts/Reels/TikTok (dół 20 %, prawa 15 %, lewa 7 %, góra 11 %), rozmiar czcionki względem szerokości; 16:9 bez zmian. | `editing/renderer.py`, `editing/auto.py`, `editing/subtitles.py`, `postprocess/engine.py`, `postprocess/profiles.py` |
| Interfejs prosty | Etap „Scenariusz”: plik muzyczny, JSON ACE-Step Music (Wybierz… / Usuń, autowyszukiwanie), tekst piosenki, Format, Rozdzielczość generowania, Rozdzielczość końcowa (z podglądem dokładnych wymiarów), Profil jakości. Przeciąganie MP3 + JSON na okno. Podglądy (galerie, miniatury, odtwarzacz storyboardu) w proporcjach projektu. Rozdzielczość w „Montażu” = rozdzielczość końcowa; 480p domyślnie bez skalowania AI. | `gui/production_view.py` |
| Interfejs zaawansowany | Zakładka „Reżyser” nie nadpisuje już ustawień zmienionych w trybie prostym (wczytuje je ponownie); zakładka „Montaż” pokazuje rozdzielczości w orientacji projektu (z 480p). | `gui/director_tab.py`, `gui/editing_tab.py` |

Zmiana formatu: scenariusz, storyboard i ujęcia dostają status „wymaga aktualizacji”; Reżyser przelicza tylko etapy Visual Bible → prompty (interpretacja i koncepcje zostają), nic nie jest usuwane, analiza muzyki (P1/P2) nie jest powtarzana. Klipów w złej orientacji nie da się zaakceptować. Zmiana tylko rozdzielczości końcowej nie dotyka obrazów ani klipów. Tryb społecznościowy nie skraca utworu (fragment wyłącznie z budżetu „Testowy”).

## 2. Testy

| Test | Wynik | Dowód |
|---|---|---|
| `scripts/test_1_0_1_units.py` (bez GPU) | **26/26 PASS** | `reports/1_0_1_evidence/units.json` |
| `scripts/run_1_0_1_gui_checks.py` (Qt offscreen) | **17/17 PASS** | `gui.json`, `screenshots/scenario_9x16_480p.png` |
| `scripts/run_1_0_1_vertical_test.py` (GPU) | **11/11 PASS** | `vertical.json`, klatki `v916_480p_*.png`, `h480_frame.png` |
| Regresja: Reżyser 34/34, P4 92/92, P5 8/8, tekst P2 37/37, odzyskiwanie P7.1 15/15 | PASS | — |

Sprawdzone wymagania:

- **Automatyczny import pary MP3 + JSON** — wybór MP3 znajduje JSON o tej samej nazwie; przeciągnięcie MP3 + JSON razem tworzy projekt, wypełnia pole JSON i tekst; rozbieżność długości (JSON 84 s, audio 5 s) zgłoszona, używany pomiar.
- **Ręczny wybór JSON** — przypięty do bieżącej muzyki (inna nazwa: pytanie o potwierdzenie); odłączenie zostawia tekst.
- **Sam MP3** — bez JSON, pusty tekst, podpowiedź o ręcznym wyborze; JSON o tej samej nazwie, ale nie z ACE-Step, jest ignorowany.
- **1–2 pionowe klipy AI** — duplikat (twarde dowiązania) gotowego projektu CC BY „Rxbyn — Bad Side” (instrumental 75 s, fragment 20–30 s), format 9:16, profil Szybki, generowanie 480p: P3 81 s (wersja v002, budżet 720×1280, oba prompty opisują kompozycję pionową), P4 99 s (klatki 752×1328), P5 108 s — **2 klipy LTX-2.5 INT8 480×832, 24 kl./s**, generowane bezpośrednio pionowo. P1 nie był powtarzany (`analysis.json` bez zmian).
- **Eksport 480p w obu orientacjach** — 9:16: 480×854, H.264 NVENC, 10,0 s, 2,8 s eksportu; 16:9: 854×480 z niezmienionego materiału 1.0.0 (`image_assets.json` / `video_assets.json` identyczne, etapy dalej zaakceptowane), 4,0 s. Oba bez skalowania AI (Lanczos).
- **Proporcje, napisy, synchronizacja** — ffprobe: wymiary zgodne, długość wideo = audio = 10,0 s, weryfikacja synchronizacji renderera PASS w obu eksportach. Napis z polskimi znakami („Zażółć gęślą jaźń…”) zmierzony różnicą klatek z eksportem bez napisów: x 57–382, y 662–684 przy granicach strefy x 33–408, y 93–683 (dolna krawędź obrysu na granicy 20 %).
- **Zgodność interfejsów** — format wybrany w trybie prostym widoczny w zakładce „Reżyser” (9:16, wysokość > szerokość); zmiana w „Reżyserze” na 16:9 widoczna w trybie prostym; ustawienia odtwarzane po ponownym otwarciu projektu.

Pełny teledysk i dodatkowe benchmarki nie były wykonywane (zgodnie z zakresem). Nie instalowano modeli ani pakietów.

## 3. Uwagi i ograniczenia

- Rozdzielczość generowania AI: 480p i 720p (progi z P5, zweryfikowane na 16 GB VRAM); 1080p i wyżej powstaje w eksporcie (skalowanie AI wg profilu). Dokładne wymiary zależą od modelu, np. LTX 480p: 480×832 (1 etap) / 448×832 (2 etapy), 720p: 704×1280; dopasowanie do eksportu przez przycięcie do proporcji, bez rozciągania.
- Zmiana samej rozdzielczości generowania nie unieważnia już wygenerowanych klipów (nowe klipy powstają w nowym progu); regenerację wymusza „Generuj ponownie”.
- `caption` nie trafia do promptów Music Flamingo/Qwen w P1 — zmieniłoby to klucze cache i mogło wpływać na pomiary; jest używany w porównaniu `acestep_metadata.json` i w P3.
- Test GUI ACE-Step używał syntetycznych plików MP3 (sinus) z JSON zbioru testowego `datasets/acestep_postpunk`; pełny tekst tej piosenki nie jest publikowany w raporcie.
- Przerwany ręcznie (zbyt ciężki dla tego etapu) `scripts/test_p5_regressions.py` zostawił w projekcie testowym P5 `Rxbyn_-_Bad_Side_24090af9` jedno zadanie kolejki w stanie „running”; runner przywraca je jako „pending” przy następnym uruchomieniu (mechanizm wznowienia P5). Drzewo procesów testu zostało zatrzymane; globalny Ollama użytkownika nie był dotykany.
- Projekty testowe `…_v916` (9:16) i `…_h480` (16:9, 480p) pozostawiono w `projects\` do obejrzenia (twarde dowiązania — niewielkie zużycie dysku).
- Zapisy na C:: nie dodano komponentów natywnych; nowy kod działa w ramach strażnika zapisu (`import src`). Monitor C: nie był uruchamiany.
