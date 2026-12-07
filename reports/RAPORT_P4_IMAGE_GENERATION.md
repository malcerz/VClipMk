# VClipMk 0.4.0 — P4: Image Generation & Visual Consistency

Data: 2026-12-07. Sprzęt: RTX 5070 Ti 16 GB (Blackwell, SM 12.0), sterownik 610.88, Windows 11.
Status: **P4 zrealizowane** (z ograniczeniami opisanymi w §14). P5 nie rozpoczęto; nie instalowano modeli wideo.

Dowody: `reports/p4_evidence/` (bez danych prywatnych; obrazy z prywatnego utworu ACE-Step leżą w `p4_evidence/private/`, wykluczone z Git).

## 1. Przebieg prac

Implementacja powstała w dwóch sesjach. Pierwsza (2026-12-06) zainstalowała ComfyUI i modele, napisała moduł `src/imagegen`, zakładkę „Obrazy”, poprawki P3 oraz wykonała benchmark, test spójności i test storyboardu (część pod monitorem C:). Druga (ta) zweryfikowała wszystko niezależnie, uzupełniła brakujące testy (GUI z realnym odtwarzaniem, monitor C:, regresje P1–P3, wyłączność VRAM, porównanie środowisk), obejrzała wszystkie plansze i storyboardy i na tej podstawie naprawiła 4 błędy (§10).

## 2. Zainstalowane komponenty i workflow

| Komponent | Wersja / plik | Rozmiar |
|---|---|---|
| ComfyUI (`engines\ComfyUI`) | v0.47.3 (e99239b), bez custom nodes | 66 MB |
| Środowisko `environments\comfyui` | Python 3.13.18 (uv, standalone w `environments\_python`) | 4,68 GB |
| Python standalone + uv | `environments\_python`, `engines\tools\uv` | 64 MB + 34 MB |
| Dane robocze ComfyUI (`cache\comfyui`) | input/output/temp/user | 21 MB |
| QC: DINOv2-small, SigLIP base (HF cache) | Apache-2.0 | 88 MB + 816 MB |
| QC: YuNet + SFace (`models\qc`) | MIT / Apache-2.0 | 39 MB |
| **Modele `models\comfyui` razem** | | **80,21 GB** |

Pliki modeli (bajty dokładne):

| Plik | Rola | Bajty |
|---|---|---|
| `z_image_turbo_bf16.safetensors` | Z-Image Turbo BF16 | 12 309 866 400 |
| `z_image_turbo_int8_convrot.safetensors` | Z-Image Turbo INT8 | 6 201 001 296 |
| `z_image_turbo_nvfp4.safetensors` | Z-Image Turbo NVFP4 | 4 509 509 600 |
| `flux-2-klein-4b.safetensors` | FLUX.2 Klein 4B distilled BF16 | 7 751 105 712 |
| `flux-2-klein-4b-fp8.safetensors` | FLUX.2 Klein 4B distilled FP8 | 4 070 624 520 |
| `qwen_image_edit_2511_fp8mixed.safetensors` | Qwen-Image-Edit-2511 FP8 mixed | 20 533 762 817 |
| `Qwen-Image-Edit-2511-Lightning-4steps-V1.0-bf16.safetensors` | LoRA 4 kroki | 849 608 296 |
| `qwen_3_4b.safetensors` | koder tekstu Z-Image / Klein (BF16) | 8 044 982 048 |
| `qwen_3_4b_fp8_mixed.safetensors` | koder tekstu FP8 | 5 631 994 051 |
| `qwen_2.5_vl_7b_fp8_scaled.safetensors` | koder tekstu Qwen-Image-Edit | 9 384 670 680 |
| `ae.safetensors` / `flux2-vae.safetensors` / `qwen_image_vae.safetensors` | VAE | 335 304 388 / 336 211 292 / 253 806 246 |

Qwen-Image-Edit zainstalowano po testach A i B (wolne miejsce na J: wystarczało); pobrano jeden wariant (FP8 mixed z odciążaniem + LoRA Lightning), nie wszystkie.

Wersje bibliotek (`environments\comfyui`): torch 2.14.1+cu130, torchvision 0.29.1+cu130, torchaudio 2.11.0+cu130, CUDA 13.0, cuDNN 9.24, comfy-kitchen 0.2.42, comfyui-frontend-package 1.59.15, comfyui-workflow-templates 0.11.126, numpy 2.5.4, safetensors 0.8.0, transformers 5.26.0, pillow 13.0.0, aiohttp 3.14.5, websocket-client 1.9.2, opencv-python-headless 5.1.0.95, nvidia-ml-py 13.615.71, psutil 7.2.2.

Workflow: grafy budowane w `src/imagegen/workflows.py` według oficjalnych szablonów ComfyUI (Z-Image Turbo t2i; FLUX.2 Klein t2i i edycja z `ReferenceLatent` dla każdej referencji; Qwen-Image-Edit-2511 z LoRA Lightning). Każdy obraz zapisuje hash szablonu (niezależny od promptu/seeda) i hash grafu. Węzły i modele są sprawdzane przez `/object_info` przed startem kolejki. Serwer: tylko `127.0.0.1:8189`, katalogi input/output/temp/user w `cache\comfyui`, uruchamiany przez `src.imagegen.comfy_boot` (strażnik zapisu P3.0 w procesie ComfyUI), zatrzymywany po kolejce.

## 3. Porównanie precyzji

Plansze: `p4_evidence/benchmark/board_precision_{zimage,klein,edit1,edit3}.jpg`, dane: `precision_compare.json`. Ocena wizualna (moja, nie tylko metryki):

- **Z-Image Turbo**: BF16, INT8 i NVFP4 dają porównywalną jakość (ostrość, skóra, światło). Przy tym samym seedzie INT8 i NVFP4 czasem zmieniają kompozycję (np. schody w prompcie 2), więc seed nie przenosi się między precyzjami. Artefaktów kwantyzacji nie zauważono. Wybór: **INT8** (2,6× szybciej niż BF16, mieści się w VRAM bez odciążania); NVFP4 jest jeszcze szybszy, ale dalej od BF16.
- **FLUX.2 Klein 4B**: FP8 i BF16 dają praktycznie identyczne obrazy (t2i i edycja). Wybór: **FP8**.
- **Edycja z 3 referencjami (osoba + park + kompas)**: Klein BF16/FP8 zachowuje osobę i miejsce, ale **pomija rekwizyt w 5/5 obrazów**. Qwen-Image-Edit umieszcza kompas w 5/5 i lepiej odwzorowuje twarz, za to jest 3–4× wolniejszy.

Kodery tekstu: Z-Image i Klein korzystają ze wspólnego Qwen3-4B (BF16; FP8 mixed dostępny), Qwen-Image-Edit z Qwen2.5-VL-7B FP8. VAE w BF16.

## 4. Benchmark (RTX 5070 Ti)

`scripts/benchmark_images.py`, dane `p4_evidence/benchmark/benchmark.json`. Dla każdej konfiguracji: zimny start serwera, pierwszy obraz na zimno, potem **5 obrazów na każdą rozdzielczość** bez ponownego ładowania (1280×720, 1280×704, 1024×576), 8 kroków Z-Image / 4 kroki Klein i Qwen-Lightning.

| Konfiguracja | Ref. | Pliki [GB] | Start serwera [s] | Zimny 1. obraz [s] | Ciepły 1280×720 [s] | 1280×704 [s] | 1024×576 [s] | VRAM szczyt [GiB] | RSS serwera [GiB] | Moc śr. [W] | Energia/obraz [J] | Zwolnienie VRAM free/stop [s] |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Z-Image Turbo BF16 | 0 | 20.69 | 18.13 | 10.67 | 7.11 | 6.79 | 5.38 | 15.6 | 2.5 | 188.3 | 1224 | 0.26 / 0.61 |
| Z-Image Turbo INT8 (convrot) | 0 | 12.17 | 18.09 | 10.16 | 2.78 | 2.73 | 1.82 | 15.3 | 2.6 | 234.4 | 589 | 0.26 / 0.6 |
| Z-Image Turbo NVFP4 | 0 | 10.48 | 17.05 | 7.15 | 2.37 | 2.33 | 1.56 | 14.2 | 3.2 | 222.2 | 480 | 0.26 / 0.62 |
| FLUX.2 Klein 4B BF16 | 0 | 16.13 | 17.06 | 10.42 | 2.56 | 2.71 | 2.15 | 15.6 | 2.6 | 183.4 | 475 | 0.26 / 0.6 |
| FLUX.2 Klein 4B FP8 | 0 | 12.45 | 17.07 | 5.62 | 1.53 | 1.56 | 1.17 | 14.3 | 2.6 | 216.7 | 322 | 0.26 / 0.57 |
| FLUX.2 Klein 4B BF16 | 1 | 16.13 | 17.06 | 10.57 | 3.69 | 3.65 | 2.96 | 15.1 | 2.7 | 255.8 | 903 | 0.28 / 0.6 |
| FLUX.2 Klein 4B BF16 | 3 | 16.13 | 18.58 | 13.24 | 8.72 | 8.72 | 7.79 | 14.8 | 2.7 | 262.1 | 2222 | 0.27 / 0.61 |
| FLUX.2 Klein 4B FP8 | 1 | 12.45 | 18.59 | 7.82 | 2.73 | 2.69 | 2.14 | 14.7 | 2.7 | 242.2 | 627 | 0.27 / 0.64 |
| FLUX.2 Klein 4B FP8 | 3 | 12.45 | 17.58 | 11.01 | 6.72 | 6.73 | 5.93 | 14.5 | 2.8 | 247.4 | 1630 | 0.26 / 0.61 |
| Qwen-Image-Edit-2511 FP8 + Lightning | 1 | 31.02 | 17.08 | 24.99 | 9.47 | 9.31 | 7.78 | 15.6 | 10.8 | 263.5 | 2358 | 0.29 / 0.54 |
| Qwen-Image-Edit-2511 FP8 + Lightning | 3 | 31.02 | 18.08 | 39.38 | 22.59 | 22.45 | 20.21 | 15.6 | 12.2 | 275.5 | 6018 | 0.26 / 0.53 |

Uwagi: „VRAM szczyt” to całe GPU (≈2 GiB zajmują inne programy; ComfyUI zajmuje resztę na cache modeli). Energia na obraz liczona z poboru GPU (NVML) w czasie obrazu. „free” = `/free` ComfyUI (zwolnienie modeli), „stop” = zatrzymanie serwera; po stopie VRAM wraca do stanu bazowego (~1,9–2,6 GiB). Czas zimny zawiera ładowanie modelu (start serwera i pierwszy obraz). Testowane rozdzielczości: wszystkie trzy obsługiwane przez wszystkie modele (wielokrotności 16); w produkcji rozmiar roboczy ≈1 MP (1328×752 dla 16:9) z osobną kopią 1280×720 dla generatora wideo (skalowanie + kadrowanie, bez rozciągania). Kolejka grupuje zadania według backendu i etapów zależności (referencja nadrzędna → widoki → klatki), bez przeładowywania modeli między obrazami.

## 5. Test spójności postaci (§14)

`scripts/consistency_test.py`, dwie fikcyjne postacie (Ida, Bruno), 10 kadrów każda: portret, zbliżenie, pełna sylwetka, profil, tył, inna lokalizacja, inne oświetlenie, siedząca, idąca, obie postacie razem. Plansze: `p4_evidence/consistency/board_IDA.jpg`, `board_BRUNO.jpg`, `board_references.jpg`.

| Podejście | Postać | twarze wykryte/oczekiwane | SFace: pary „ta sama osoba” | cos. do referencji (śr.) | ΔE ubioru (śr.) | czas/obraz [s] | energia/obraz [J] |
|---|---|---|---|---|---|---|---|
| A: Z-Image BF16, sam prompt | IDA | 7/7 | 16/21 | 0.539 | 19.0 | 7.91 | 1463 |
| A | BRUNO | 7/7 | 20/21 | 0.572 | 7.1 | 7.91 | 1463 |
| B: Klein BF16 + referencje | IDA | 7/7 | 18/21 | 0.628 | 19.7 | 6.31 | 1405 |
| B | BRUNO | 6/7 | 15/15 | 0.643 | 11.3 | 6.31 | 1405 |
| B8: Klein FP8 + referencje | IDA | 7/7 | 18/21 | 0.645 | 19.5 | 4.12 | 982 |
| B8 | BRUNO | 6/7 | 15/15 | 0.649 | 11.1 | 4.12 | 982 |
| C: Qwen-Image-Edit + referencje | IDA | 7/7 | 21/21 | 0.772 | 18.2 | 21.64 | 4105 |
| C | BRUNO | 6/7 | 15/15 | 0.768 | 8.0 | 21.64 | 4105 |

Ocena wizualna plansz (decydująca; metryki embeddingów są tylko pomocnicze):

- **A (sam prompt)**: ubiór i ogólny typ postaci się powtarzają (żółta kurtka, rude włosy; granatowy płaszcz, czerwony szalik), ale **twarz zmienia się między kadrami**. Kadr „widok od tyłu” Bruna pokazuje go **przodem** (niezgodność z promptem), a w portrecie Bruna pojawia się zbędny fragment innej osoby. Tożsamość niezachowana.
- **B / B8 (Klein z referencjami)**: twarz, fryzura, okulary i ubiór zachowane we wszystkich kadrach, także w nowym świetle (neon) i nowych miejscach. Widok od tyłu poprawny. Kadr wspólny trafnie łączy obie postacie. B i B8 praktycznie identyczne.
- **C (Qwen)**: najwierniejsze twarze (najwyższe podobieństwo i SFace 21/21), naturalniejsze pozy. Zbliżenie Idy wygląda nieco starzej niż referencja. Około 3,4× wolniej niż B8.

Wniosek: zachowanie tożsamości wymaga referencji. Klein FP8 daje wystarczającą spójność przy najniższym koszcie, Qwen zostaje opcjonalnym backendem jakościowym. Twierdzenia opieram na obejrzeniu plansz, nie na wyniku walidatora.

## 6. Referencje i storyboard — test na prawdziwych scenariuszach (§15)

**Utwór post-punk ACE-Step (prywatny; obrazy tylko w `p4_evidence/private/`):**
- Fragment 30 s (profil testowy): 7 unikalnych klipów (≤10) — referencje, klatki, anulowanie po 5 obrazach (wyjście 1,6 s po poleceniu), wznowienie bez powtarzania gotowych obrazów, regeneracja jednego obrazu, ochrona zablokowanej referencji: PASS (`private/storyboard_30s/storyboard_test.json`).
- Pełny storyboard, profil ekonomiczny: 24 ujęcia, 19 unikalnych klipów, 9 referencji, 2 klipy proceduralne (czarny ekran): komplet PASS jak wyżej, zwalnianie VRAM po każdym przebiegu 0,53–0,56 s (`private/storyboard_economy/storyboard_test.json`).
- **Przegląd wizualny arkusza ujęć ujawnił problemy, których automatyczna kontrola nie wyłapała:** (1) CLIP_004 pokazywał inną postać (styl anime), bo prompt opisywał „young adult…” bez `character_ids`, więc klatka powstała bez referencji; (2) CLIP_008 zawierał napis wygenerowany przez model z literówkami („wszytkie oddehry”), bo prompt żądał tekstu w cudzysłowie. Oba naprawiono (§10.3–10.4). Ponowny przebieg auto oznaczył jako nieaktualne i wygenerował **wyłącznie te 2 klipy** (pozostałe 17 bez zmian, stare wersje w `alternatives/`). Wynik: CLIP_004 pokazuje Narratora zgodnego z resztą, CLIP_008 to czysta strona notesu, a napis zapisano jako `text_overlay` do nałożenia w montażu. Pozostałe kadry zachowują świat (akwarela, notes, park) i fabułę. Rozmyte litery w CLIP_016/017 są zamierzone (prompt: „faint ghostly text”, „remnants of text lines”).

**Utwór CC BY (Rxbyn — „Bad Side”, Jamendo, CC BY 3.0), scenariusz P3 v001 (profil testowy):** pełny przebieg trybu automatycznego pod monitorem C: — 9 zadań, 11 obrazów, 0 błędów, 158,7 s, VRAM zwolniony w 0,54 s. Postać (czarna suknia, długie czarne włosy) i lokalizacja (betonowy loft z żaluzjami) są spójne we wszystkich 5 klatkach. Widok 3/4 ma nieco inną twarz niż portret nadrzędny (do decyzji użytkownika w trybie ręcznym). Ten projekt posłużył do zrzutów GUI.

## 7. GUI (zakładka „Obrazy”)

`scripts/run_images_gui_checks.py` (offscreen Qt, prawdziwy worker i ComfyUI): **17/17 PASS** (`p4_evidence/gui/gui_images_checks.json`). Sprawdzono: 5 podzakładek, tabelę modeli z wynikami benchmarku, listę postaci (nieużywane oznaczone), storyboard 11 ujęć z miniaturami, kliknięcie ujęcia ustawiające odtwarzacz (9,208 s wobec 9,2083 s), mapowanie pokazu na czasy ujęć (33/33 próbek), **rzeczywiste odtwarzanie pokazu z muzyką** (7,99 s odtwarzania, 2 zmiany slajdu, opóźnienie 34–36 ms względem początku ujęcia), regenerację zaznaczonego klipu z GUI (+1 wersja), nienaruszone zablokowane referencje (4), odrzucenie wymuszonej regeneracji zablokowanej referencji, zatrzymanie serwera, zdarzenie zwolnienia VRAM, zamknięcie okna bez osieroconych procesów.

Zrzuty (utwór CC BY): `p4_evidence/gui/gui_images_{models,characters,world,storyboard,queue,queue_after_run,slideshow}.png`.

## 8. Walidacja i poprawki P3 (§2)

Testy jednostkowe P4 (`scripts/test_p4_units.py`): **94/94 PASS** (Pillow, `environments\comfyui`) i **92/92 PASS** (wariant Qt, `.venv310`) — `p4_units_final.json`, `p4_units_qt_final.json`. Pokrywają poprawki P3: zgodność `camera_movement` z promptem wideo, rozróżnienie osoby, cienia, odbicia, zdjęcia i rysunku, materiały proceduralne (czarny ekran, kolor, plansza, napis), wykrywanie postaci opisanej w prompcie, a także geometrię (≈1 MP, wielokrotność 16, kadrowanie bez rozciągania), magazyn zasobów (wersje, SHA-256, nieaktualność tylko zależnych, blokady), plan (referencja nadrzędna → widoki, wybór widoku wg kadru, jedna klatka na CLIP_ID), workflow i kolejkę. Limit klipów jako górna granica, niezależna intensywność montażu, tempo nie tylko z BPM, profil spokojny i ochrona zaakceptowanych scenariuszy: testy P3 (60/60) i test kontrolek Reżysera (`regression/director_controls_0_4_0.json`, 8/8).

## 9. Regresje i środowiska

| Test | Wynik |
|---|---|
| P1 testy techniczne (`run_technical_checks.py`) | PASS |
| P1 GUI z prawdziwymi modelami (`run_gui_checks.py`, Music Flamingo, anulowanie inferencji) | 20/20 PASS (`regression/p1_gui_checks.json`) — po poprawce §10.2 |
| P2 testy jednostkowe w `.venv310` i `environments\lyrics` | 37/37 i 37/37 |
| P3 testy Reżysera (atrapa LLM + dane Rxbyn) | 60/60 (`regression/p3_director_units_final.json`) |
| Środowiska P1–P3 po instalacji ComfyUI | `pip freeze` `.venv310` i `environments\lyrics` **identyczne** z migawką sprzed instalacji (`regression/freeze_*_{start,end}.txt`); w `environments\songformer` brak plików nowszych niż utworzenie `environments\comfyui` |
| Wyłączność VRAM Qwen (P3) ↔ generatory obrazów (`scripts/test_vram_exclusive.py`) | PASS: Qwen3.5 9B załadowany na serwerze VClipMk (11435) przed startem, 79 próbek co 0,5 s, 72 z działającym ComfyUI, **0 próbek z oboma modelami**; po przebiegu Qwen niezaładowany (`regression/vram_exclusive.json`) |

Globalny Ollama użytkownika (11434) nie był używany ani zmieniany.

## 10. Błędy znalezione i naprawione w tej sesji

1. **Status „generowanie” zostawał po zadaniu zablokowanym/anulowanym** (`runner.py`): przywracany był bieżący status slotu, czyli znowu „generating”. Teraz runner zapamiętuje status sprzed zadania. Dodano test.
2. **Surowy słownik Pythona w GUI Reżysera** (`director_tab.py`, „rodzaje {'beat': …}”): błąd z P3 wykryty przez test GUI P1. Naprawiony formatowaniem.
3. **Napis żądany w prompcie rysował model AI** (z literówkami). `clipcheck.without_requested_text` usuwa takie zdania z promptu modelu, dodaje „no text, no letters”, a treść zapisuje jako `text_overlay` w kolejce i metadanych obrazu (do nałożenia proceduralnego w montażu, P5+). Dodano 2 testy.
4. **Osoba opisana w prompcie bez `character_ids` dostawała obcą twarz.** Gdy Visual Bible ma dokładnie jedną postać, anonimowa osoba w prompcie jest nią (z referencją); cień, odbicie, zdjęcie, „no people” się nie liczą. Przy kilku postaciach: ostrzeżenie w planie i w walidatorze P3. Dodano 3 testy.
5. Test GUI pokazu przechodził bez faktycznego odtwarzania (`played < 1` liczone jako PASS). Teraz wymaga ≥5 s odtwarzania i poprawnych zmian slajdów. Test regeneracji z GUI akceptuje i blokuje referencje jak użytkownik i sprawdza odrzucenie wymuszonej regeneracji zablokowanej referencji.

## 11. Monitorowanie zapisów na C:

`scripts/monitor_c_writes.py` (ReadDirectoryChangesW na całym C:, porównanie z oknem bazowym) + strażnik zapisu Pythona. Zestawienie 19 przebiegów: `p4_evidence/monitor_c_summary.json`. Objęto: instalację ComfyUI, pobieranie modeli A/B i Qwen, instalację zależności QC, benchmarki, porównanie precyzji, test spójności A/B i C, storyboardy 30 s i ekonomiczny, pełny przebieg auto Rxbyn, GUI „Obrazy”, ponowne generowanie po poprawkach, regresje P1 GUI, P2 i P3.

- **Strażnik zapisu: 0 naruszeń we wszystkich przebiegach.**
- Wszystkie zmiany na C: spoza szumu bazowego przypisano innym programom: FortiClient (`Program Files\Fortinet\FortiClient\SoftwareInventory`, inwentaryzacja ikon nowych plików .exe przez antywirus podczas instalacji — 15 810 zdarzeń), GoogleUpdater, Tailscale, Garmin Express, MSI Center, aktualizacja aplikacji Codex (`WindowsApps`), `regid…swidtag` Windows, cache shaderów sterownika NVIDIA (`%LOCALAPPDATA%\NVIDIA\DXCache`, plik tworzony i usuwany, znany z P3.0).
- `%USERPROFILE%\AppData\Local\Temp\<GUID>\swap.vhdx` (sklasyfikowany jako „suspect” podczas instalacji ComfyUI i pobierania modeli, które biegły równocześnie — ten sam zapis w obu): to plik wymiany maszyny wirtualnej WSL2. Kod P4 nie wywołuje WSL (sprawdzone w `setup_comfyui.ps1` i `src/imagegen`), plik usunął sam WSL (katalog już nie istnieje). Nie pochodzi z VClipMk P4; nic nie usuwano.
- Zmiany metadanych samego katalogu `%USERPROFILE%` (bez plików) — nieprzypisane; nie powstał tam żaden plik VClipMk.

Wniosek: nie stwierdzono zapisów danych projektowych P4 na C:.

## 12. Wolne miejsce

| Moment | C: [B] | J: [B] |
|---|---|---|
| Przed instalacją P4 (2026-12-06 18:57, `disk_before.json`) | 16 187 707 392 | 612 132 749 312 |
| Po realizacji (2026-12-07 06:34) | 17 549 565 952 | 520 616 796 160 |

Zajętość J: wzrosła o ≈91,5 GB (modele 80,2 GB, środowisko 4,7 GB, obrazy projektów, dowody). Na C: przybyło wolnego miejsca (zmiany innych programów), co zgadza się z brakiem zapisów P4 na C:.

## 13. Rekomendacja

- **Tekst→obraz (portrety nadrzędne, lokalizacje, rekwizyty, kadry bez postaci): Z-Image Turbo INT8** — ≈2,8 s / 1280×720, 589 J/obraz, jakość jak BF16.
- **Z referencjami (widoki postaci, klatki z postaciami): FLUX.2 Klein 4B FP8** — ≈2,7 s z 1 referencją, ≈6,7 s z 3, spójność tożsamości wystarczająca w teście 10 kadrów.
- **Qwen-Image-Edit-2511: opcjonalny backend jakościowy** — najlepsza tożsamość i zachowuje rekwizyty z referencji, ale 3–4× wolniejszy, 2,4–6 kJ/obraz, wysokie zużycie RAM.

## 14. Ograniczenia i niewykonane testy

- Automatyczna kontrola jakości przepuściła wszystkie wadliwe kadry z §6 (wynik QC 0,9–1,0). Wykrywa ciemne/puste obrazy, brak twarzy i dryf koloru, ale **nie potwierdza tożsamości, stylu ani braku napisów**. Akceptacja w trybie ręcznym i przegląd storyboardu przez człowieka pozostają konieczne. Referencje nadrzędne dostają QC 1,0 z braku punktu odniesienia.
- Klein pomija rekwizyt przy 3 referencjach; kluczowy rekwizyt trzeba opisać w prompcie albo użyć Qwen.
- Reguła „jedyna postać” rozwiązuje tylko projekty z jedną postacią. Przy kilku postaciach osoba bez `character_ids` daje ostrzeżenie, nie automatyczne przypisanie (wymaga poprawki w Reżyserze).
- `text_overlay` jest zapisywany, ale samo nałożenie napisu nastąpi w montażu (P5+). Nie ma jeszcze podglądu napisu w pokazie storyboardu.
- Z-Image BF16 z koderem BF16 przekracza 16 GB i działa z częściowym odciążaniem (stąd 7,1 s).
- Nie testowano GGUF Q4/Q5 Qwen-Image-Edit (wybrano sprawdzony wariant FP8 + odciążanie; brak potrzeby custom nodes GGUF).
- Pobór mocy i energia pochodzą z NVML (tylko GPU, bez CPU/RAM).
- Monitor C: nie przypisuje zapisów do procesów (brak uprawnień administratora do ETW/Procmon); przypisanie opiera się na ścieżkach i oknie bazowym.
- Zrzuty GUI pochodzą z utworu CC BY. Obrazy z prywatnego utworu ACE-Step nie są publikowane.

## 15. Podsumowanie

P4 (VClipMk 0.4.0): lokalny ComfyUI zarządzany przez VClipMk, trzy rodziny modeli z porównaniem precyzji i benchmarkiem, referencje postaci, lokalizacji i rekwizytów, klatki kluczowe wszystkich klipów, storyboard graficzny z pokazem zsynchronizowanym z muzyką, tryby ręczny i automatyczny, trwała kolejka z anulowaniem i wznowieniem. Testy: P4 94/94 + 92/92, GUI 17/17, P1 GUI 20/20, P2 37/37 ×2, P3 60/60, wyłączność VRAM PASS, środowiska P1–P3 bez zmian, 0 naruszeń strażnika i brak zapisów projektowych na C:. Etap zakończono na P4.
