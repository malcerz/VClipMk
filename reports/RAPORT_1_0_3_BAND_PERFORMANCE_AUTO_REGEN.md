# VClipMk 1.0.3 — automatyczna regeneracja odrzuconych i ujęcia zespołu

Data: 2026-12-08 · wersja `1.0.3` · gałąź `main`

Wydanie obejmuje również niezacommitowane wcześniej poprawki interfejsu 1.0.2: zawijane karty koncepcji, automatyczny zapis ustawień, akceptację wyłącznie kompletnego scenariusza i storyboardu oraz limit klipów AI w każdym budżecie. Testy 1.0.2 przechodzą: 16/16.

## 1. Automatyczna regeneracja odrzuconych

- **Odrzucenie obrazu (Storyboard → „Odrzuć”):**
  - Obraz dostaje status `rejected` i zostaje w historii wersji (`versions`). W historii zapisuje się też wpis `rejected`.
  - Zablokowane (`locked`) obrazy nie są odrzucane.
  - Następnie powstaje jedno zadanie `regen_image`: ten sam slot, prompt i referencje, nowe ziarno (`seed_for(project, slot, attempt)`).
  - Nowa wersja trafia do akceptacji.
- **Odrzucenie klipu (Ujęcia → „Odrzuć”):**
  - Działa tak samo, z jedną różnicą: zadanie `regen_clip` dostaje nowe ziarno w `override.seed`, deterministyczne `sha256(projekt, klip, n)`.
  - Prompt, klatka startowa i model się nie zmieniają.
- **Jedna kolejka:**
  - Gdy działa już generator danego etapu, element trafia do jego skrzynki: `assets/image_queue.append.json` / `assets/videos/video_queue.append.json`, zapis atomowy z deduplikacją.
  - Runner P4/P5 dobiera elementy ze skrzynki w pętli i nie uruchamia drugiego generatora.
  - Gdy nic nie działa, GUI startuje jedno zadanie `regen_images` / `regen_clips`.
- **Bez duplikatów i pętli:**
  - Ponowne „Odrzuć” na elemencie z otwartym zadaniem zwraca istniejące zadanie (`duplicate`).
  - Jedno ręczne odrzucenie daje dokładnie jedną regenerację; jeśli się nie powiedzie, zadanie dostaje status `failed`, a nie kolejną próbę.
  - QC nie tworzy zadań regeneracji.
  - Zaakceptowany lub usunięty element zamyka zadanie jako `superseded`.
- **Opcja:** „Automatycznie regeneruj odrzucone” jest domyślnie włączona i ma checkbox w widoku prostym. Po jej wyłączeniu „Odrzuć” tylko odrzuca.
- **Kod:**
  - `src/production/regen.py` (skrzynka, ziarna).
  - `ProductionOrchestrator.reject_and_regenerate / request_regen / run_regen / settle_regen`.
  - Pętle runnerów w `src/imagegen/runner.py` i `src/videogen/runner.py`.

## 2. Ujęcia zespołu

**Ustawienia** (widok prosty, pod „Styl”, przed generowaniem scenariusza; widok zaawansowany: AI Director → Produkcja):

| Ustawienie | Zakres / domyślnie |
|---|---|
| Udział ujęć zespołu | 0–100 %, suwak co 5 % plus pole liczbowe (dokładna wartość); domyślnie 0 % |
| Miejsce | Koncert / Studio–sala prób / Mieszane |
| Proporcja koncert/studio | tylko w trybie „Mieszane”, domyślnie 50/50 |
| A2V (eksperymentalnie) | wyłączone; opcja „wokal z P2 dla wokalisty” |

- Przy 0 % kontrolki są nieaktywne.
- Przy 0 % odciski zależności etapów są identyczne jak w 1.0.2, więc stare projekty się nie przeliczają.
- Udział oznacza czas ekranowy w gotowym teledysku.

**AI Director (P3):**
- Rodzaje ujęć: `narrative`, `performance_concert`, `performance_studio`.
- Qwen pisze spójną fabułę z wplecionymi występami.
- Skład zespołu wynika z analizy muzyki (wokal, instrumenty, gatunek). Dla muzyki elektronicznej, instrumentalnej lub solowej nie powstaje zespół rockowy (test „electronic line-up”).
- Solówki nie dostają wymyślonych znaczników czasu.
- Deterministyczny planer rozkłada ujęcia zespołu na cały utwór metodą dyfuzji błędu i pilnuje tolerancji: ±max(30 kl., 1/(2·N)).
- Scenariusz pokazuje udział docelowy i planowany.

**Visual Bible i P4:**
- Muzycy mają stałe identyfikatory (np. `CHAR_81`–`CHAR_84`). Ci sami muzycy występują w obu miejscach.
- Referencje (full body, three quarter) i klatki startowe tworzą istniejące modele P4. Kadrowanie się zmienia: cały zespół, pojedynczy muzyk, instrument, sylwetka, profil.
- Poprawka: dobór zależności P4 jest teraz przechodni (klatka → full body → master portrait). Wcześniej był jednopoziomowy i blokował klatki kluczowe.

**Wideo (P5):**
- Generuje istniejący LTX-2.5; nie zainstalowano nowych modeli.
- A2V (opcjonalne, eksperymentalne):
  - Do LTX trafia wycinek utworu z pozycji ujęcia albo, dla kadru wokalisty, wokal z Demucs (P2), z `include_model_audio=False`.
  - Synchronizacja ust nie jest deklarowana (`lipsync_claimed: false`), a frontalne zbliżenia śpiewu są ograniczone.
  - Ujęcia zsynchronizowane (`audio_locked`) nie są przenoszone w inne miejsce utworu: P6 zostawia je w pozycji źródłowej (offset w klatkach).
  - Jedynym audio teledysku pozostaje oryginalny utwór.

**Budżet:**
- Ujęcia zespołu mieszczą się w limicie klipów: przy 20 klipach i 50 % powstaje 10 + 10, a nie 20 + 20.
- Ujęcia występu są wielokrotnie wykorzystywane jako różne okna tego samego klipu.
- Zmiana udziału używa ponownie pasujących materiałów i nie usuwa zaakceptowanych.

**GUI:**
- Storyboard i Ujęcia mają etykiety Fabuła / Koncert / Studio oraz filtr rodzaju.
- Montaż pokazuje rzeczywisty udział każdego rodzaju.
- Okno nadal się skaluje, a wszystkie przyciski są osiągalne. Sprawdzono formaty 16:9, 9:16 i 480p.

## 3. Testy

| Zestaw | Wynik |
|---|---|
| `scripts/test_1_0_3_units.py`: planowanie 0/25/50/75/100 %, koncert/studio/mieszane, budżet, reużycie, A2V, eksport, referencje P4, zależności P4, skład elektroniczny, tryby P6, selektor | 83/83 PASS |
| `scripts/test_1_0_3_regen.py`: odrzucenie obrazu i klipu, kolejka i skrzynka, duplikaty, brak pętli, zachowanie zaakceptowanych | 23/23 PASS |
| `scripts/run_1_0_3_gui_checks.py`: offscreen; suwak, pole, tryb mieszany, wyłączanie przy 0 %, prosty ↔ zaawansowany, filtry, etykiety, 16:9 / 9:16 / 480p | 25/25 PASS |
| Regresje: 1.0.2 (16), director (34), 1.0.1 (26), P5 (8), P4 (92), P7.1 recovery (15) | wszystkie PASS |

- Udziały planowane przy 25/50/75/100 % mieszczą się w ±0,7 pp celu.
- Tryby P6 `script` / `dynamic` / `calm` trzymają udział w ±5 pp.

### Krótki test generowania (dwa klipy 480p)

- **Materiał:** utwór CC BY z JamendoLyrics (Lower Loveday – „Is It Right”), kopia projektu `_p103band`, wycinek 20 s, budżet 6 klipów, zespół 50 %, tryb mieszany 50/50, A2V włączone.
- **Plan:**
  - Fabuła 50,6 %, koncert 24,8 %, studio 24,6 %.
  - Budżet: 3 fabularne + 3 występy, 5 klipów użytych.
  - Skład: wokalista, gitarzysta, basista, perkusista.
- **P4 (96,8 s):** referencje full body CHAR_81–84, master LOC_82 oraz klatki startowe CLIP_005 / CLIP_007 (1328×752) z referencjami muzyków.
- **Klipy:**

| Klip | Rodzaj | Kadr | Tryb | Rozdz. | Długość | Czas gen. | A2V |
|---|---|---|---|---|---|---|---|
| CLIP_005 | koncert | cały zespół | i2v, LTX-2.5 INT8 | 832×480 | 5,04 s | 46,1 s | miks 20,00–25,04 s |
| CLIP_007 | studio | gitarzysta (CHAR_82) | i2v, LTX-2.5 INT8 | 832×480 | 5,04 s | 34,0 s | miks 37,54 s |

  Oba klipy: bez ścieżki audio, QC pass.
- **Dowody:**
  - `reports/1_0_3_evidence/band_clips.json`.
  - `clips/*_start.jpg` / `*_mid.jpg`. Pliki MP4 leżą lokalnie i nie są w repozytorium.
  - Kadry pokazują scenę koncertową z całym zespołem oraz gitarzystę w studiu.
- Wokal z P2 nie został użyty, bo żaden z dwóch kadrów nie był ujęciem wokalisty. Ścieżka wokalu jest pokryta testem jednostkowym.

## 4. Błędy znalezione i naprawione w trakcie

1. **Sprawdzenie scenariusza:**
   - Pojedynczy prompt fabularny mógł być niespójny z ruchem kamery z listy ujęć. Problem istniał już wcześniej.
   - Etapy miały wtedy status „done”, więc „Generuj scenariusz” nic nie robiło.
   - Poprawka: `_repair_prompts` regeneruje tylko wadliwe prompty, z nowym nonce.
2. **Dobór zależności P4** był jednopoziomowy, więc klatki z muzykami pozostawały zablokowane, a P5 generował t2v. Teraz dobór jest przechodni.
3. **P6:** klip `audio_locked` resetował zakres źródła do 0. Teraz zachowuje `source_in` / `source_out`.
4. **Tryb `calm`** dawał 44 % zamiast 50 %. Wybór rodzaju po środku ujęcia zastąpiono dyfuzją błędu po czasie.
5. **`choose_framing`:** `KeyError 'role'` → poprawiono na `band_role`.

## 5. Ograniczenia

- A2V jest eksperymentalne. Ruch ust nie jest weryfikowany ani deklarowany jako lip-sync.
- Przy bardzo krótkim fragmencie (10 s / 5 klipów) tryb mieszany mieści tylko jedno ujęcie występu, więc jedno miejsce może się nie pojawić. Test użył 20 s.
- Z przebiegu testowego, w którym P4 blokował klatki, zostały wersje `v001` klipów (t2v). Pozostają w historii jako materiał niezaakceptowany, zgodnie z zasadą nieusuwania materiałów.

## 6. Zapisy na C:

- Krótki test generowania uruchomiono pod `scripts/monitor_c_writes.py` (205,8 s, exit 0, 0 przepełnień).
- Strażnik zapisu Pythona nie zgłosił żadnych naruszeń (pusty log).
- Monitor nie wykazał zapisów przypisanych do VClipMk:
  - „suspect” (6): pliki `__PSScriptPolicyTest_*` w `%USERPROFILE%\AppData\Local\Temp`. Utworzyła je powłoka PowerShell agenta; VClipMk nie uruchamia PowerShell.
  - „unclassified”: inne aplikacje (Antigravity, Tailscale, pamięć profilu PowerShell).
  - Reszta to szum systemowy.
- W tym przebiegu nie było zapisów NGX (nie używano VSR).
- Podsumowanie (zanonimizowane): `reports/1_0_3_evidence/c_monitor_band_clips.json`.
- Wszystkie dane projektu, cache i pliki tymczasowe testów są w `J:\VClipMk`.
