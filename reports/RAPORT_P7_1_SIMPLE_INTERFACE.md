# RAPORT P7.1 — Prosty interfejs produkcyjny, odzyskiwanie zadań, test końcowy

Data: 2026-12-08 · Wersja: 1.0.0 · Sprzęt: RTX 5070 Ti 16 GB, 64 GB RAM, Windows 11

Dowody: `reports/p7_1_evidence/` (`e2e.json`, zrzuty ekranu `screenshots/` — wyłącznie materiał CC BY-SA z JamendoLyrics,
`recovery_test.json`, przebiegi nieudane `e2e_run*.json`), monitor zapisów na C: `reports/p7_evidence/monitor/p71_e2e_gui.json`.

## 0. Podsumowanie

**Wynik: aplikacja gotowa do użytku — test końcowy prostego interfejsu 27/27 PASS (597 s), regresja bez błędów, wersja 1.0.0.**

- Nieudany test nocny nie był zawieszeniem aplikacji: komputer został ręcznie uśpiony o 21:47:59 i wybudzony o 05:50:28;
  limit testu liczony zegarem ściennym zadziałał w chwili wybudzenia, a zamknięcie okna z działającym wątkiem spowodowało awarię
  Qt (zrzut na C:, usunięty) i osierocone zadanie `running` w projekcie.
- Odzyskiwanie osieroconych zadań przebudowane: PID + czas utworzenia procesu + stan wątku/workera, kontrola wszystkich projektów
  przy starcie, martwe zadania → „przerwane” z powodem i „Dokończ”, zatrzymanie osieroconego workera.
- Test E2E znalazł i pozwolił naprawić 4 rzeczywiste błędy prostego interfejsu: nieistniejące klasy magazynów (wszystkie
  akceptacje obrazów/klipów w trybie prostym kończyły się wyjątkiem), blokada pliku klipu przez podgląd przy „Generuj ponownie”,
  mylący komunikat i status storyboardu czekającego na akceptację referencji, awaria przy zamknięciu w trakcie zadania.
- C: sprawdzony; jedyna pozostałość VClipMk (raport WER awarii) zarchiwizowana na J: i usunięta.

## 1. Prosty interfejs (P7.1)

- Tryb prosty jest domyślny; przełącznik „Prosty / Zaawansowany” w nagłówku okna. W trybie zaawansowanym ten sam widok
  jest pierwszą kartą obok wszystkich kart P1–P7 — oba tryby czytają i zapisują ten sam stan projektu
  (`production/production.json` + magazyny P3–P6), więc akceptacje są spójne (sprawdzone w teście E2E).
- Cztery etapy z bramkami: **Scenariusz → Storyboard → Ujęcia → Montaż**. Statusy etapu: nie rozpoczęto, generowanie,
  wstrzymano, do akceptacji, zaakceptowany, wymaga aktualizacji, błąd. Etap następny nie startuje przed akceptacją
  poprzedniego (orchestrator odmawia — sprawdzone dla storyboardu i wideo).
- Powrót do wcześniejszego etapu niczego nie usuwa ani nie przelicza; zmiana źródła oznacza tylko „wymaga aktualizacji”.
- Anulowanie, pauza (P4/P5), wznowienie przerwanego zadania („Dokończ”), regeneracja pojedynczego obrazu / klipu,
  własny prompt, wybór wersji, podgląd storyboardu i montażu, eksport.

## 2. Analiza nieudanego testu `e2e.json` (2026-12-07 21:41 → 2026-12-08 05:50)

| Fakt | Źródło |
|---|---|
| Test wystartował 21:41:06; Music Flamingo zakończył pracę ~21:44 | `logs/worker_music_flamingo_368722e97c46.log` |
| **21:47:59 komputer uśpiony ręcznie** (Kernel-Power 42 „Application API”, zdarzenie 187 `SetSuspendState` z menu Start) | dziennik System |
| **05:50:28 wybudzenie** — zegar systemowy przeskoczył o 28 941 s | Kernel-General 1, Power-Troubleshooter 1 |
| Ollama VClipMk: brak żądań między 21:40 a 05:50 | `logs/ollama_server.log` |
| 05:50:3x `TimeoutError('Generuj scenariusz (P1+P2+P3)')` — limit 7200 s testu liczył czas zegarowy, więc zadziałał w sekundzie wybudzenia | `e2e.json` (1/2 PASS) |
| 05:50:50 proces zakończył się `0xC0000409` w `Qt6Core.dll` — okno zamknięte przy wciąż działającym `QThread` (Qt fatal) + raport WER i zrzut na C: | monitor `p71_e2e_gui.json`, WER |

**Rzeczywista przyczyna:** nie zawieszenie aplikacji, lecz ręczne uśpienie systemu w trakcie testu w połączeniu z limitem
czasu liczonym zegarem ściennym. Aplikacja blokuje uśpienie bezczynne (`SetThreadExecutionState`), ale jawnego „Uśpij”
z menu Start nie da się (i nie należy) blokować. Skutki uboczne, które były prawdziwymi błędami:
1. limit testu liczony z czasem uśpienia;
2. zamknięcie okna z działającym wątkiem zadania → awaria Qt i zrzut na C:;
3. zadanie etapu 1 pozostało w `production.json` jako `running` z PID martwego procesu (pkt 3).

Sprawdzone elementy (punkt 5 zlecenia): uruchamianie workerów (każdy etap E2E kończy się zdarzeniem `done`, procesy robocze
kończą się i zwalniają VRAM — VRAM przed każdym etapem ~1,2 GB), przekazywanie
postępu (wątek zadania → GUI przez sygnał Qt, maks. opóźnienie zmierzone w E2E w tabeli 6), blokady (zapis
`production.json` pod wspólną blokadą z ponawianiem przy WinError 5/32; brak zakleszczeń — każdy etap kończy się
zdarzeniem `done`), dostępność GPU (VRAM przed każdym etapem w `e2e.json`; globalny Ollama użytkownika bez załadowanych
modeli), komunikacja z GUI (watchdog „brak postępu 20 min” nie zadziałał w żadnym przebiegu; brak wykrytych przerw uśpienia).

## 3. Osierocone zadania — przyczyna i naprawa

Projekt `Lower_Loveday_-_Is_It_Right__84e34482_p71_e2e` miał zadanie etapu 1 ze statusem `running` (PID 28292, a po
kolejnym przerwanym uruchomieniu PID 17376), mimo że procesy nie istniały. Dotychczasowe `recover_after_crash()`:
- sprawdzało tylko `psutil.pid_exists(pid)` — PID ponownie użyty przez inny program dawał fałszywe „żyje”;
- uruchamiało się tylko przy otwieraniu projektu (nie przy starcie aplikacji ani dla innych projektów);
- nie rozpoznawało zadania własnego procesu, którego wątek już nie działa;
- nie zajmowało się procesem roboczym (P4/P5), który przeżył właściciela.

Naprawa (`src/production/state.py`, `projects.py`, `orchestrator.py`, `gui/app.py`, `gui/production_view.py`):
- każdy rekord `running` i zadanie kolejki zapisuje **PID + czas utworzenia procesu**; P4/P5 dodatkowo
  `worker_pid` + `worker_create_time`;
- `owner_alive()`: ten sam PID **i** ten sam czas utworzenia (±1 s); rekordy sprzed poprawki — proces musi być starszy
  niż start zadania; zadania własnego procesu — tylko gdy wątek zadania jest zarejestrowany jako działający;
- przy **każdym starcie aplikacji** `PRJ.recover_all()` sprawdza wszystkie projekty; martwe zadania → `interrupted`
  z `interrupted_reason` i `interrupted_at` (widoczne w pasku „Przerwane zadanie … Dokończ”), rekord `running` czyszczony,
  osierocony worker zatrzymywany (tylko po zgodności PID + czasu utworzenia — nigdy obcy proces); wpis w
  `logs/task_recovery.log`;
- zamknięcie aplikacji w trakcie zadania: anulowanie, 120 s na zatrzymanie, potem zatrzymanie drzewa procesu roboczego
  i 30 s; wątek, który nadal działa, nie jest niszczony (brak awarii Qt i zrzutu na C:) — zadanie zostaje `running`
  i przy następnym starcie staje się `interrupted`;
- `TaskThread` blokuje uśpienie bezczynne przez cały czas zadania (wcześniej P4 i P7 nie miały własnej blokady).

Test `scripts/test_p71_recovery.py` (bez GPU, kilka sekund): **15/15 PASS** — martwy PID, PID ponownie użyty (inny czas
utworzenia), stary rekord z PID młodszego procesu, zadanie własnego procesu bez wątku, zadanie wstrzymane martwego procesu,
żywy właściciel w innym procesie (pozostaje `running`), zatrzymanie osieroconego workera, obcy proces nietknięty, wpis
w logu, zadanie żywego wątku nienaruszone, idempotencja. Rzeczywisty projekt: oba osierocone zadania oznaczone
`interrupted` („proces 17376 nie istnieje”), wznowienie przyciskiem „Dokończ” zadziałało.

## 4. Błędy znalezione przez test E2E i naprawione

| # | Objaw | Przyczyna | Naprawa |
|---|---|---|---|
| 1 | Limit czasu po wybudzeniu | limit liczony zegarem ściennym | limit liczy tylko czas aktywny (przerwy > 30 s między iteracjami = uśpienie, raportowane w `suspend_gaps`); osobny watchdog „brak postępu 20 min” zapisuje stosy wątków, procesy potomne i VRAM (`hang_*.txt`) |
| 2 | Awaria `0xC0000409` przy zamknięciu | niszczenie działającego `QThread` | pkt 3 (zatrzymanie workera, wątek nie jest niszczony) |
| 3 | Storyboard „gotowy do akceptacji”, a klatek brak (status „nie rozpoczęto”) | tryb ręczny P4 czeka na akceptację referencji; komunikat i status tego nie uwzględniały | komunikat „Referencje gotowe (n) — wybierz i zaakceptuj, potem «Generuj brakujące»”, referencje liczą się jako wynik etapu (status „do akceptacji”) |
| 4 | „Akceptuj”, „Akceptuj wszystkie poprawne”, akceptacja storyboardu/ujęć, wybór wersji, własny obraz — wyjątek `ImportError` | `orchestrator` importował nieistniejące `ImageStore` / `VideoStore` | poprawne klasy `AssetStore` / `VideoAssetStore`; dodatkowo sprawdzenie AST wszystkich importów `from src.* import …` (0 błędów) |
| 5 | „Generuj ponownie” klipu: `WinError 32` | podgląd klipu (`QMediaPlayer`) trzymał plik otwarty; `stop()` nie zwalnia uchwytu, a odświeżanie strony w trakcie generowania otwierało go ponownie | przed zadaniem ujęć/montażu źródła odtwarzaczy są czyszczone; w trakcie generowania ujęć podgląd nie otwiera klipów |
| 6 | Sprawdzenie cache P7 po zmianie napisów | profil „Szybki” nie ma etapu AI (Lanczos → renderer P6) | rekord eksportu zapisuje `postprocess.skipped`; test akceptuje brak etapu AI albo 100 % trafień cache |

## 5. Test końcowy prostego interfejsu (E2E)

`scripts/run_p71_e2e_gui.py` — automatycznie klika te same przyciski co użytkownik (Qt offscreen, systemowe fonty), wyłącznie
interfejs prosty. Utwór: Lower Loveday — „Is It Right?” (JamendoLyrics, CC BY-SA 3.0). Świeży projekt `…_p71_e2e` przy każdym
przebiegu; cache P1/P2 (`cache/analysis`, `cache/lyrics`) wykorzystany. Fragment 20–30 s, maks. 5 unikalnych klipów, profil
„Szybki” (LTX-2.5 INT8, 480p). Pod monitorem zapisów na C:.

| Krok (przycisk) | Czas [s] | Zdarzeń postępu | Maks. opóźnienie wątek→GUI [s] | VRAM przed [MiB] |
|---|---:|---:|---:|---:|
| Generuj scenariusz (P1 z cache 9,5 s, P2 0,8 s, P3 153,7 s) | 165,1 | 31 | 0,10 | 1217 |
| Storyboard przed akceptacją scenariusza → odmowa | 1,5 | 0 | — | — |
| Akceptuj i generuj storyboard (referencje, 3 warianty) | 64,6 | 163 | 0,10 | 1217 |
| Akceptuj wszystkie poprawne + Generuj brakujące (runda 1: pozy + 2 klatki) | 55,6 | 46 | 0,18 | 1219 |
| Akceptuj wszystkie poprawne + Generuj brakujące (runda 2: klatka z pozą) | 33,0 | 15 | 0,18 | 1216 |
| Ujęcia przed akceptacją storyboardu → odmowa | 1,6 | 0 | — | — |
| Generuj ponownie (1 obraz) | 32,4 | 16 | 0,18 | 1216 |
| Akceptuj i generuj ujęcia (3 klipy AI, 480p) | 137,5 | 113 | 0,18 | 1215 |
| Generuj ponownie (1 klip) | 69,7 | 47 | 0,18 | 1216 |
| Przelicz montaż (podgląd 720p) | 5,7 | 3 | 0,42 | 1258 |
| Eksportuj teledysk 1080p24 (H.264 NVENC, 11,5 MB) | 5,1 | 3 | 0,42 | 1290 |
| Eksport po zmianie napisów | 5,1 | 3 | 0,42 | 1217 |

**27/27 PASS, 597 s** (`reports/p7_1_evidence/e2e.json`). Sprawdzone m.in.: tryb prosty domyślny; kontrola przerwanych zadań przy
starcie; bramki (storyboard i wideo odmówione przed akceptacją); fragment 20–30 s i ≤ 5 klipów w planie Reżysera; komunikat
„Referencje gotowe” i status „do akceptacji”; regeneracja jednego obrazu i jednego klipu dodaje wersję, reszta bez zmian; powrót do
etapu 1 nic nie usuwa; klipy AI 480p; eksport nie-roboczy (wszystkie bramki ręczne), zsynchronizowany, 240 klatek = 10,000 s, audio
10,016 s (wypełnienie AAC); zmiana napisów bez ponownego przetwarzania AI; zgodność akceptacji trybu prostego i zaawansowanego (P4, P5);
czasy etapów P1–P7; opóźnienie wątek→GUI < 2 s (maks. 0,42 s, 440 zdarzeń); brak przerw uśpienia; **żadne zadanie nie zostało
w stanie `running`** po teście. Zrzuty ekranu: `reports/p7_1_evidence/screenshots/` (01–08).

Przebiegi nieudane (zachowane jako dowód naprawy): run1 — storyboard „gotowy” bez klatek (`e2e_run1_…`), run2 — projekt z poprzedniego
przebiegu (już zaakceptowany scenariusz; od tej pory świeży projekt), run3 — `ImportError ImageStore` (`e2e_run3_…`), run4/run5 —
`WinError 32` przy regeneracji klipu (`e2e_run4_…`, `e2e_run5_…`); run6 i run7 (końcowy, wersja 1.0.0) — 27/27.

## 6. Regresja

| Zestaw | Środowisko | Wynik | Dowód |
|---|---|---|---|
| Odzyskiwanie osieroconych zadań (`test_p71_recovery.py`, nowy) | .venv310 | **15/15 PASS** | `p7_1_evidence/recovery_test.json` |
| Test końcowy prostego interfejsu (`run_p71_e2e_gui.py`) | .venv310 + workery | **27/27 PASS** | `p7_1_evidence/e2e.json` |
| P2 — jednostkowe tekstu | .venv310 | 37/37 PASS | `p7_1_evidence/regression/test_lyrics_units_venv310.txt` |
| P3 — jednostkowe Reżysera | .venv310 | 34/34 PASS | `…/test_director_units_venv310.txt` |
| P4 — jednostkowe obrazów | .venv310 / comfyui | 92/92 / 94/94 PASS | `…/test_p4_units_*.txt` |
| P5 — jednostkowe wideo | .venv310 / comfyui | 8/8 / 8/8 PASS | `…/test_p5_units_*.txt` |
| P5 — GUI „Wideo” (1 rzeczywisty klip, akceptacja, blokada, odtwarzacz storyboardu) | .venv310 | 12/12 PASS | `…/video_gui/gui_video_checks.json` |
| P6 — dokładność montażu na rzeczywistym renderze (po zmianie planera — oś bezwzględna fragmentu) | .venv310 | 15/15 PASS | `…/p6_accuracy_tests.json` |
| P6 — GUI „Montaż” | .venv310 | 11/11 PASS (po poprawce izolacji testu G04) | `…/gui_editing_checks.json` |
| P7 — dokładność (klatki, PTS, cięcia, cache, anulowanie, 4K ESRGAN) | .venv310 + comfyui | 18/18 PASS | `…/test_p7_accuracy.txt` |
| Kontrola techniczna (CUDA, bitsandbytes, FFmpeg, eksporty, GUI smoke, anulowanie analizy, Beat This!) | .venv310 | 9/9 PASS | `…/TECHNICAL_CHECKS.json` |

Wcześniej zaliczone (2026-12-07, przed zmianami tego etapu i bez związku z nimi): testy jednostkowe P2/P3 w środowisku lyrics.
**Nie powtarzano** benchmarków skalowania, interpolacji, kodeków i pełnego potoku ani eksportów ACE-Step (zaliczone w P7).
Pominięte: GUI P1–P4 (`run_gui_checks`, `run_lyrics_gui_checks`, `run_director_gui_checks`, `run_images_gui_checks`) — ich kod
nie zmienił się w P7.1, a wspólna powłoka okna jest objęta smoke-testem GUI i E2E (przełączenie na tryb zaawansowany, karty P4/P5,
menedżer modeli); `test_metronome_sync` wymaga nagrania pętli zwrotnej urządzenia audio.

**G04 (P6 GUI):** test przesuwał cięcie między ujęciami 1 i 2, a test G05 blokuje ujęcie 2 i plan zostaje zapisany w projekcie —
każde kolejne uruchomienie startowało z zablokowanym sąsiadem i aplikacja (poprawnie) odmawiała przesunięcia. Poprawka w teście
(start z odblokowanej pary); kod aplikacji bez zmian.

## 7. Zapisy na C: i porządki

Monitor `scripts/monitor_c_writes.py` (watcher C: + strażnik zapisu) podczas końcowego E2E (605 s):
**strażnik: 0 naruszeń**; zapisy niezwiązane z VClipMk: Tailscale (`C:\ProgramData\Tailscale`), aktualizator Google, MSI Center,
Antigravity. Jedyna klasa „suspect”: `%USERPROFILE%\AppData\Local\NVIDIA\DXCache` — współdzielony cache shaderów D3D sterownika
NVIDIA (plik `fc52a91cedec4fce.nvph` istnieje od 2026-10-02, zapisywany przez sterownik przy renderowaniu wideo w Qt). Lokalizację
ustala globalne ustawienie sterownika, nie da się jej przekierować dla jednego procesu; nie usuwano (plik współdzielony z innymi
aplikacjami). **Wymaga decyzji użytkownika**, czy dopisać go jako wyjątek sterownika obok NGX w `AGENTS.md`.

Porządki na C: (tylko pozostałości jednoznacznie z VClipMk):

| Pozostałość | Pochodzenie | Działanie |
|---|---|---|
| `C:\ProgramData\Microsoft\Windows\WER\ReportArchive\AppCrash_python.exe_556ce2…_720a1b00…` (`Report.wer`, 127 KB) | awaria 0xC0000409 w `Qt6Core.dll` przy zamknięciu E2E 2026-12-08 05:50; 236 odwołań do `J:\VClipMk\.venv310` | kopia do `logs\wer_archive\` (SHA-256 zgodne), usunięte z C: |
| `%LOCALAPPDATA%\CrashDumps\python.exe.52392.dmp` (777 MB) | ta sama awaria | usunięte wcześniej przez poprzednią sesję (stan sprawdzony: brak pliku) |
| `%LOCALAPPDATA%\CrashDumps\python.exe*.dmp` z 2026-12-01 i 2026-12-04 (9 plików, ~1,2 GB) | brak odwołań do VClipMk w zawartości, sprzed pierwszego commitu (2026-12-05) | **pozostawione** — pochodzenie niepewne |
| Raporty WER `AppCrash_python.exe_*` sprzed 2026-12-05 | inne programy Python | pozostawione |
| `%TEMP%`, `%USERPROFILE%\.cache`, `.nv`, `.triton`, `%LOCALAPPDATA%\pip`, `C:\Users\Public` | brak wpisów VClipMk (sprawdzone daty i nazwy) | — |
| `C:\ProgramData\NVIDIA\NGX\models\{vsr,truehdr}` | zatwierdzony wyjątek sterownika (P7) | bez zmian |
| Dystrybucja WSL `Ubuntu` | `H:\WSL\Ubuntu` (nie C:) | bez zmian |

Po wszystkich testach P7.1 (E2E ×6, regresja): brak nowych zrzutów w `CrashDumps`, brak nowych raportów WER, brak nowych wpisów
w `%TEMP%`. Proces `ollama.exe serve` (PID 47460, start 2026-12-07 08:05, bez nasłuchu na porcie) ma rodzica spoza VClipMk —
pochodzenie niepewne, pozostawiony.

## 8. Ograniczenia

- Test końcowy objął fragment 10 s, 3 klipy AI w 480p i profil „Szybki” (eksport bez skalowania AI — Lanczos); skalowanie VSR,
  interpolacja i 4K są pokryte testem dokładności P7 i benchmarkami P7, nie tym przebiegiem. Pełny utwór nie był w P7.1 produkowany.
- Jawne uśpienie komputera w trakcie zadania nie jest blokowane: zadanie po wybudzeniu może się zakończyć błędem usług
  (np. serwer Ollama) albo — jeśli aplikacja została zamknięta — przy następnym starcie jest oznaczane jako przerwane i wznawiane
  przyciskiem „Dokończ”. Wznawianie automatyczne po wybudzeniu nie zostało dodane (poza zakresem: bez rozszerzania funkcji).
- Storyboard w trybie prostym wymaga do trzech kliknięć „Akceptuj wszystkie poprawne” + „Generuj brakujące” (referencje → pozy →
  klatki), zgodnie z projektem P4 (referencje akceptuje człowiek).
- Oś czasu w etapie „Montaż” pokazuje cały zakres od 0 s także przy fragmencie testowym (ujęcia fragmentu na końcu osi).
- Wątek zadania, który nie zatrzyma się w 150 s po zamknięciu okna, nie jest niszczony; proces kończy się po jego zakończeniu.
- Cache shaderów sterownika NVIDIA na C: (sekcja 7).
