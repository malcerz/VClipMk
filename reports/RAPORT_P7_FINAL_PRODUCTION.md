# RAPORT P7 — Produkcja końcowa, skalowanie AI i pełna automatyzacja

Data: 2026-12-07 · Sprzęt: RTX 5070 Ti 16 GB (sterownik 610.88), 64 GB RAM, Windows 11 · FFmpeg 8.1.1 (NVENC H.264/H.265/AV1)
Wersja: 1.0.0 (2026-12-08)

Dowody: `reports/p7_evidence/` (benchmarki `benchmark/`, plansze jakości `quality/`, monitor C: `monitor/`, testy `accuracy/`, regresja `regression/`). Materiał prywatny (eksporty ACE-Step) pozostaje w folderze projektu i nie jest publikowany; do repozytorium trafiają wyłącznie liczby.

## 0. Podsumowanie

Wersja **1.0.0** (2026-12-08). Produkcja końcowa P7 i prosty interfejs P7.1 zakończone; szczegóły P7.1 (analiza nieudanego testu
nocnego, odzyskiwanie osieroconych zadań, test końcowy 27/27, regresja, porządki na C:) — `reports/RAPORT_P7_1_SIMPLE_INTERFACE.md`.

- Skalowanie: domyślnie NVIDIA RTX VSR HIGH (≈20 kl./s 1080p, ≈14 kl./s 2160p, ~49 W); Real-ESRGAN x4plus jakościowo porównywalny,
  ale ≈0,7 kl./s i ~237 W. Interpolacja RTX VFG — najlepszy kompromis czas/energia; RIFE ~1,8× wolniejszy (720p60).
- Eksporty ACE-Step 1080p24 → 4K60 zsynchronizowane co do klatki; 4K60 84 s w 6,6 min.
- Pełny potok sterowany jednym orchestratorem (tryby A/B/C), trwała kolejka, wznawianie bez powtarzania gotowej pracy.
- Test od zera (zredukowany na prośbę użytkownika) i utwór instrumentalny — sekcja 9; regresja P1–P7 — sekcja 13: bez błędów.

### Zmiany zakresu na prośbę użytkownika (2026-12-07)

1. **Benchmark skalowania przerwany** po 204 z ~260 przebiegów (5 z 10 klipów testowych: S01 portret, S03 włosy w ruchu, S07 tekstura miasta, S08 deszcz/mgła, S10 akwarela). Użytkownik polecił pominąć dalsze benchmarki skalowania. Wyniki częściowe są kompletne dla 5 klipów × 3 rozdzielczości × 14 metod (Real-ESRGAN x4plus: 2 klipy w 1080p/1440p).
2. **Pozostałe benchmarki bez skalowania:** interpolacja w natywnej rozdzielczości klipów (~720p), porównanie kodeków na natywnym materiale 720p, pełny potok w 720p. Porównanie kolejności „interpolacja → skalowanie” vs „skalowanie → interpolacja” nie zostało zmierzone (wymagało skalowania); obie kolejności są zaimplementowane i przetestowane funkcjonalnie (`order` w `src/postprocess/engine.py`, test dokładności).
3. **Test „od zera” zredukowany:** zamiast pełnego utworu 240 s z 30 klipami — analiza P1/P2/P3 nowego utworu (2026-12-08: z wykorzystaniem cache), storyboard i maks. 7 klipów (2026-12-08: maks. 5) dla fragmentu 20–30 s, wideo ~480p najszybszym zweryfikowanym profilem, wszystkie etapy akceptacji w prostym interfejsie, regeneracja jednego obrazu i jednego klipu, montaż i eksport fragmentu, weryfikacja synchronizacji (sekcja 9). Testy skalowania/interpolacji na krótkich fragmentach (5–12 s); pełny montaż na istniejącym materiale P5/P6 (ACE-Step, sekcja 7).

## 1. Architektura P7

| Moduł | Rola |
|---|---|
| `src/postprocess/geometry.py` | Dokładna geometria bez rozciągania: największe wycięcie o proporcji docelowej (LTX 1280×704 → 1248×702 = dokładnie 16:9) albo letterbox; rozmiar dla modelu AI wyrównany do 8 i korekta < 1 %. |
| `src/postprocess/retime.py` | Plan pochodny z P6 `final_editing_plan.json`: każde ujęcie = osobny segment; dla każdej klatki wyjściowej dokładna ułamkowa pozycja źródłowa (`Fraction`), więc 16→24, 24→30, 24→48, 24→60 używają poprawnych kroków czasowych. Pozycje zawsze z klipu danego ujęcia — **interpolacja nigdy nie przechodzi przez cięcie**. Klipy proceduralne / statyczne: duplikacja dokładna, bez AI. |
| `src/postprocess/worker.py` | Proces roboczy w `environments\comfyui` (torch cu130): NVIDIA RTX VSR i RTX VFG (`nvidia-vfx` 0.2.0.0), Real-ESRGAN (spandrel, kafelki z zakładką), RIFE 4.26 i FILM (kod ComfyUI), Lanczos. Odczyt i zapis klatek strumieniowo przez FFmpeg; pośrednie pliki bezstratne HEVC 4:4:4 (`-tune lossless`), plik `.part.mkv` usuwany przy anulowaniu. |
| `src/postprocess/engine.py` | `produce()`: segmenty → cache (klucz = źródło SHA + geometria + FPS + wersje modeli) → render P6 → weryfikacja sync. Zmiana napisów, kolorów, kodeka lub kontenera nie przelicza AI. Natywne renderowanie klipów proceduralnych w docelowym FPS. Anulowanie przez plik sterujący, wznowienie bez powtarzania gotowych segmentów, kontrola zwolnienia VRAM. |
| `src/postprocess/profiles.py` | Profile §13 (Szybki, Standard, Wysoka jakość, Maksymalny, Własny), nadpisania użytkownika w `config\production_profiles.json`. |
| `src/production/` | Orkiestrator trybów A/B/C, stan produkcji (`production.json`: bramki, kolejka, czasy, eksporty), projekty (nowy, otwórz, ostatnie, duplikuj bez kopiowania materiałów, eksport, dysk), import JSON ACE-Step. |
| `src/model_manager/` | Rejestr 51 modeli (233,99 GB), bezpieczne usuwanie (§11). |
| `src/gui/production_view.py`, `postprocess_panel.py`, `models_panel.py` | Zakładka „Utwórz teledysk” (tryb prosty P7.1), panel „Produkcja P7” w Montażu (porównania, podgląd), Menedżer modeli. |
| `src/launcher_check.py`, `scripts/install_vclipmk.ps1` | Kontrola systemu przed startem i instalator w wybranym katalogu (§17). |

Kolejność potoku (§5): wybór fragmentów (P6) → interpolacja → skalowanie → przejścia → kolor → napisy → NVENC → mux (oryginalne audio) → weryfikacja. Kolejność „skalowanie → interpolacja” jest dostępna (`order: upscale_first`). Wyjście SDR BT.709 (`tv`, `yuv420p`); sprawdzone ffprobe w każdym eksporcie (`color_primaries=bt709`, `color_transfer=bt709`).

## 2. Skalowanie (§2–§3)

### 2.1. Geometria (LTX 1280×704)

Wszystkie 3 testy geometrii PASS (`accuracy/p7_accuracy_tests.json`): 1280×704 → 1920×1080 i 3840×2160 przez wycięcie 1248×702 (błąd proporcji 0,0; skala ≤ 4×), letterbox 1920×1056 + pas 12 px bez rozciągania.

### 2.2. Benchmark (częściowy — przerwany na prośbę użytkownika)

Metodyka (`scripts/benchmark_postprocess.py upscale`): 5 klipów P5 (73 klatki każdy, 1280×704), zimny start procesu roboczego dla każdej konfiguracji. „PSNR round-trip” = PSNR po zmniejszeniu wyniku z powrotem do rozdzielczości źródła (wierność treści; wyższy = mniej halucynacji), „ostrość” = wariancja Laplasjanu, „migotanie” = energia wysokich częstotliwości różnic międzyklatkowych względem Lanczos (1,0 = jak Lanczos). Liczby kl./s dotyczą całego procesu (dekodowanie + AI + kodowanie bezstratne); samo VSR na GPU osiąga 260–1200 kl./s (`vfx_smoke.json`) — wąskim gardłem jest transfer klatek przez CPU.

| Rozdz. | Metoda | kl./s | PSNR rt [dB] | SSIM rt | Ostrość | Migotanie vs Lanczos | VRAM [MiB] | Moc [W] | Energia [J/klip] |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1080p | lanczos | 74,1 | 39,65 | 0,989 | 77,4 | 1,00 | — | — | — |
| 1080p | vsr_LOW | 20,0 | 39,87 | 0,983 | 155,3 | 1,12 | 4309 | 47 | 175 |
| 1080p | vsr_MEDIUM | 20,0 | 39,96 | 0,983 | 141,1 | 1,17 | 4307 | 47 | 177 |
| 1080p | vsr_HIGH | 19,8 | 40,38 | 0,986 | 150,6 | 1,21 | 4403 | 49 | 190 |
| 1080p | vsr_ULTRA | 19,5 | 40,09 | 0,984 | 149,7 | 1,25 | 4397 | 50 | 204 |
| 1080p | vsr_HIGHBITRATE_HIGH | 19,5 | 41,28 | 0,992 | 141,1 | 1,11 | 4435 | 49 | 201 |
| 1080p | vsr_HIGHBITRATE_ULTRA | 18,8 | 41,30 | 0,992 | 136,4 | 1,13 | 4486 | 54 | 236 |
| 1080p | vsr_HIGH_strength0.5 | 19,1 | 40,86 | 0,989 | 96,8 | 1,05 | 4401 | 49 | 195 |
| 1080p | esrgan_x2plus | 2,7 | 36,08 | 0,977 | 226,5 | 1,31 | 5672 | 210 | 5814 |
| 1080p | esrgan_x4plus (n=2) | 0,7 | 37,76 | 0,981 | 337,9 | 1,44 | 10336 | 237 | 25276 |
| 1080p | esrgan_animevideov3 | 9,4 | 35,00 | 0,977 | 238,3 | 1,34 | 4908 | 135 | 1101 |
| 1440p | lanczos | 58,9 | 39,28 | 0,989 | 29,3 | 1,00 | — | — | — |
| 1440p | vsr_LOW | 17,0 | 39,44 | 0,983 | 68,9 | 1,16 | 4598 | 49 | 223 |
| 1440p | vsr_MEDIUM | 18,0 | 39,51 | 0,982 | 60,6 | 1,22 | 4600 | 49 | 211 |
| 1440p | vsr_HIGH | 17,7 | 39,55 | 0,984 | 72,7 | 1,26 | 4733 | 52 | 228 |
| 1440p | vsr_ULTRA | 17,9 | 39,46 | 0,983 | 67,6 | 1,28 | 4725 | 53 | 234 |
| 1440p | vsr_HIGHBITRATE_HIGH | 17,8 | 40,78 | 0,992 | 60,8 | 1,16 | 4738 | 52 | 229 |
| 1440p | vsr_HIGHBITRATE_ULTRA | 17,3 | 40,79 | 0,992 | 57,0 | 1,18 | 4784 | 55 | 262 |
| 1440p | vsr_HIGH_strength0.5 | 17,8 | 40,27 | 0,989 | 40,8 | 1,07 | 4734 | 51 | 221 |
| 1440p | esrgan_x2plus | 2,7 | 35,65 | 0,976 | 119,9 | 1,45 | 5841 | 214 | 5813 |
| 1440p | esrgan_x4plus (n=2) | 0,7 | 37,22 | 0,980 | 208,4 | 1,65 | 10478 | 237 | 25343 |
| 1440p | esrgan_animevideov3 | 9,0 | 34,60 | 0,976 | 116,4 | 1,46 | 5076 | 131 | 1122 |
| 2160p | lanczos | 36,9 | 40,99 | 0,993 | 8,5 | 1,00 | — | — | — |
| 2160p | vsr_LOW | 14,6 | 41,04 | 0,986 | 21,2 | 1,26 | 5302 | 47 | 251 |
| 2160p | vsr_MEDIUM | 14,6 | 41,18 | 0,985 | 18,4 | 1,33 | 5317 | 45 | 248 |
| 2160p | vsr_HIGH | 14,4 | 41,62 | 0,988 | 31,2 | 1,52 | 5473 | 48 | 270 |
| 2160p | vsr_ULTRA | 14,5 | 41,13 | 0,985 | 27,4 | 1,53 | 5460 | 50 | 279 |
| 2160p | vsr_HIGHBITRATE_HIGH | 14,4 | 43,49 | 0,995 | 18,4 | 1,26 | 5449 | 48 | 269 |
| 2160p | vsr_HIGHBITRATE_ULTRA | 14,7 | 43,47 | 0,995 | 16,9 | 1,29 | 5492 | 54 | 289 |
| 2160p | vsr_HIGH_strength0.5 | 14,7 | 42,65 | 0,993 | 14,9 | 1,18 | 5469 | 49 | 267 |
| 2160p | esrgan_x2plus | 2,6 | 35,92 | 0,977 | 34,8 | 1,64 | 6752 | 212 | 5925 |
| 2160p | esrgan_x4plus | 0,7 | 34,60 | 0,967 | 114,4 | 2,14 | 10869 | 235 | 25181 |
| 2160p | esrgan_animevideov3 | 8,3 | 34,73 | 0,977 | 39,3 | 1,66 | 5805 | 128 | 1169 |

Pełne dane (wszystkie tryby VSR, 204 przebiegi): `benchmark/upscale_benchmark.json`, średnie: `benchmark/upscale_summary.json`.

Plansze 100 % (`reports/p7_evidence/quality/upscale_*_100pct.jpg`, materiał własny ACE-Step/P5) — ocena wzrokowa: VSR (wszystkie tryby) daje naturalny obraz; Real-ESRGAN animevideov3 nadaje twarzom wygląd rysunkowy; x4plus wyostrza nadmiernie i „wymyśla” teksturę (najwyższa ostrość, ale wyższe migotanie i ok. 30× wolniej niż VSR przy 4,8× większym poborze mocy).

**Decyzja:** domyślnie **RTX VSR HIGH** (Standard, Wysoka jakość, Maksymalny). Uzasadnienie: ≈20 kl./s w 1080p i ≈14 kl./s w 2160p przy ~49 W i ~4,4–5,5 GB VRAM, wyraźnie ostrzejszy od Lanczos przy wyższym PSNR round-trip. Tryby HIGHBITRATE_* mają najwyższą wierność (PSNR rt +0,9…1,9 dB, mniejsze migotanie) przy mniejszej ostrości — dostępne w profilu Własny jako wybór „wierność zamiast ostrości”. Real-ESRGAN pozostaje opcją (tryb animacji / ilustracji), nie domyślnym.

## 3. Interpolacja (§4)

Metodyka (`benchmark_postprocess.py interp`): 5 klipów P5 w natywnej rozdzielczości; klatki usunięte (decymacja ×2, ×3, ×5) i odtworzone — PSNR/SSIM względem prawdziwych klatek (tylko klatki odtworzone). ×3 odpowiada krokom 1/3 i 2/3 (klasa 16→24), ×5 krokom 0,2…0,8 (klasa 24→60).

| Kroki | Metoda | PSNR [dB] | SSIM | kl./s | VRAM [MiB] | Moc [W] |
|---|---|---:|---:|---:|---:|---:|
| ×2 (t=0,5) | ffmpeg_nearest | 26,82 | 0,848 | 30,0 | 4197 | 31 |
| ×2 (t=0,5) | vfg_LOW | 37,43 | 0,979 | 27,9 | 4372 | 45 |
| ×2 (t=0,5) | vfg_MEDIUM | 37,86 | 0,981 | 27,5 | 4525 | 46 |
| ×2 (t=0,5) | vfg_HIGH | 38,42 | 0,983 | 19,8 | 5492 | 52 |
| ×2 (t=0,5) | rife_4.26 | 36,63 | 0,977 | 7,5 | 4648 | 45 |
| ×2 (t=0,5) | film_fp16 | 39,33 | 0,985 | 6,6 | 8180 | 109 |
| ×3 (t=1/3, 2/3) | ffmpeg_nearest | 26,81 | 0,848 | 29,9 | 4249 | 39 |
| ×3 (t=1/3, 2/3) | vfg_LOW | 35,44 | 0,971 | 28,4 | 4346 | 46 |
| ×3 (t=1/3, 2/3) | vfg_MEDIUM | 35,97 | 0,973 | 27,5 | 4509 | 47 |
| ×3 (t=1/3, 2/3) | vfg_HIGH | 36,56 | 0,975 | 22,4 | 5480 | 63 |
| ×3 (t=1/3, 2/3) | rife_4.26 | 34,94 | 0,969 | 10,2 | 4626 | 54 |
| ×3 (t=1/3, 2/3) | film_fp16 | 32,73 | 0,953 | 5,9 | 8158 | 123 |
| ×5 (t=0,2…0,8) | ffmpeg_nearest | 24,88 | 0,786 | 29,6 | 4225 | 41 |
| ×5 (t=0,2…0,8) | vfg_LOW | 32,99 | 0,954 | 28,0 | 4339 | 47 |
| ×5 (t=0,2…0,8) | vfg_MEDIUM | 33,61 | 0,958 | 26,9 | 4483 | 48 |
| ×5 (t=0,2…0,8) | vfg_HIGH | 34,17 | 0,961 | 21,4 | 5453 | 69 |
| ×5 (t=0,2…0,8) | rife_4.26 | 32,80 | 0,954 | 9,7 | 4623 | 56 |
| ×5 (t=0,2…0,8) | film_fp16 | 29,88 | 0,921 | 5,4 | 8155 | 130 |

**Decyzja:** **RTX VFG MEDIUM** dla 30/48/60 kl./s (opcjonalnie w profilach Wysoka jakość i Maksymalny; domyślnie 24 kl./s bez interpolacji). VFG obsługuje ułamkowe kroki (`run_at_timestep`), jest 2,5–5× szybszy od RIFE/FILM i przy krokach ułamkowych (klasy 16→24 i 24→60) daje najwyższą jakość; FILM wygrywa tylko w prostym ×2 kosztem 4× niższej szybkości i 2× wyższego VRAM. Konwersja FFmpeg (powielanie) traci 7–12 dB.

Testy poprawności (`scripts/test_p7_accuracy.py`, materiał syntetyczny 12 s, **18/18 PASS**): liczba klatek 30/48/60 kl./s co do klatki i wszystkie pozycje źródłowe wewnątrz klipu danego ujęcia (R_*), kroki ułamkowe 24→60 zamiast ×2 (0,267; 0,4…), synchronizacja audio start/środek/koniec z błędem 0,04 ms (A2), brak czarnych / zmieszanych klatek (A3), **brak interpolacji przez cięcia** na granicach 120/240/360/480/600 (A4), klatki interpolowane w dokładnych pozycjach czasowych 24→60 i 16→60 (mediana błędu położenia 0,43 px, A5), klip proceduralny nieinterpolowany (A6), 16→24 dokładnie 288 klatek (F1), 4K Real-ESRGAN kafelkowo (F2).

## 4. Kodeki (§7)

Materiał: 10 klipów P5 znormalizowanych do 1280×720 (bez AI), bezstratny master 511 klatek (21,3 s). Metryki względem mastera z wyrównaniem klatka-do-klatki (VMAF v0.6.1, SSIM, PSNR).

| Ustawienie | Rozmiar [MB] | kb/s | VMAF | SSIM | PSNR [dB] | kl./s kodowania |
|---|---:|---:|---:|---:|---:|---:|
| h264_3000k | 8,51 | 3355 | 96,65 | 0,9868 | 43,60 | 206 |
| h265_3000k | 8,57 | 3375 | 97,24 | 0,9884 | 44,39 | 207 |
| av1_3000k | 8,50 | 3351 | 97,90 | 0,9892 | 44,92 | 204 |
| h264_6000k | 17,08 | 6731 | 98,58 | 0,9920 | 46,70 | 207 |
| h265_6000k | 17,05 | 6717 | 98,60 | 0,9927 | 47,29 | 205 |
| av1_6000k | 16,74 | 6597 | 98,88 | 0,9928 | 47,65 | 207 |
| h264_cq20 | 14,03 | 5526 | 98,38 | 0,9908 | 46,04 | 206 |
| h264_cq24 | 8,44 | 3327 | 96,98 | 0,9865 | 43,86 | 206 |
| h264_cq28 | 5,03 | 1982 | 94,03 | 0,9804 | 41,66 | 204 |
| h264_cq32 | 2,94 | 1157 | 88,95 | 0,9714 | 39,51 | 207 |
| h265_cq20 | 13,21 | 5206 | 98,33 | 0,9913 | 46,46 | 207 |
| h265_cq24 | 7,88 | 3107 | 97,23 | 0,9878 | 44,42 | 207 |
| h265_cq28 | 4,62 | 1819 | 95,16 | 0,9824 | 42,32 | 203 |
| h265_cq32 | 2,69 | 1060 | 91,24 | 0,9743 | 40,19 | 206 |
| av1_cq20 | 15,81 | 6229 | 98,87 | 0,9928 | 47,63 | 205 |
| av1_cq24 | 10,74 | 4232 | 98,38 | 0,9909 | 46,12 | 205 |
| av1_cq28 | 7,40 | 2914 | 97,66 | 0,9886 | 44,70 | 203 |
| av1_cq32 | 5,05 | 1991 | 96,55 | 0,9855 | 43,27 | 202 |

Wnioski: przy tej samej przepływności AV1 > H.265 > H.264 (VMAF 97,9 / 97,2 / 96,6 przy 3,3 Mb/s); w trybie CQ AV1 osiąga VMAF 96,5 przy ~2 Mb/s, gdzie H.264 potrzebuje ~3,3 Mb/s. Szybkość kodowania NVENC identyczna (~205 kl./s 720p). Domyślnie H.265 (zgodność z odtwarzaczami i TV); AV1 dla najmniejszych plików.

**Naprawiony błąd (renderer):** `av1_nvenc` z `-b:v 0` i domyślnym `-level auto` zapisywał przy wysokiej jakości `seq_level_idx=23` (niezdefiniowany w specyfikacji AV1); dekoder libaom odrzucał cały plik (VLC/przeglądarki z dav1d zwykle tolerują). Renderer ustawia teraz `-level 5.1` (do 2160p60); plik CQ20 dekoduje się bez błędów (VMAF 98,87). **Naprawiony błąd pomiaru:** różne podstawy czasu MP4 (1/12288) i MKV (1/1000) powodowały porównanie przesuniętych klatek (VMAF ~63 dla każdego ustawienia) — metryki liczone są teraz po numerze klatki.

## 5. Pełny potok — wydajność (§7)

Fragment 20–30 s projektu ACE-Step, 720p (bez skalowania AI — decyzja użytkownika), zimny cache dla każdej konfiguracji:

| Konfiguracja | Klatki | Całość [s] | Postprocess [s] | Render [s] | VRAM [MiB] | Energia [J] | Plik [MB] | Sync |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| 720p24 | 240 | 9,4 | 7,0 | 0,8 | 3547 | 40 | 4,20 | PASS |
| 720p30_vfg | 300 | 16,0 | 12,9 | 2,1 | 4162 | 434 | 4,51 | PASS |
| 720p60_vfg | 600 | 19,1 | 14,3 | 3,2 | 4154 | 696 | 6,33 | PASS |
| 720p60_rife | 600 | 34,1 | 29,6 | 3,0 | 4301 | 2004 | 6,82 | PASS |
| 720p60_ffmpeg | 600 | 16,5 | 12,6 | 2,4 | 3900 | 349 | 6,27 | PASS |

## 6. Przetwarzanie fragmentami, cache, anulowanie (§6)

- Każde ujęcie = osobny segment z kluczem cache; ponowny eksport po zmianie napisów: **4/4 trafień, 0 przeliczeń AI** (ACE-Step fragment; także test C1 w `test_p7_accuracy.py`).
- Anulowanie w trakcie (test Q1): plik `.part.mkv` usuwany, wznowienie przetwarza tylko brakujące segmenty (3 z 6 z cache), wynik 360 klatek co do klatki.
- VRAM zwalniany po zakończeniu procesu roboczego (proces kończy się; NVML potwierdza powrót do stanu bazowego: 3642 → 3695 MiB — test A7).
- **Naprawiony błąd wydajności:** sprawdzanie liczby klatek każdego segmentu cache przez pełne dekodowanie (`ffprobe -count_frames`) trwało do 100 s na segment 4K 4:4:4 i przekraczało limit 60 s (eksport 4K60 przerwany). Segmenty pośrednie są teraz liczone po pakietach (`-count_packets`, identyczny wynik, ~250× szybciej); pełne dekodowanie pozostaje dla końcowego pliku, z limitem zależnym od rozmiaru (min. 300 s). Czasy eksportów ACE-Step spadły 3–4× (tabela 7).

## 7. Eksporty ACE-Step (§14)

Materiał istniejący (P5/P6, bez regeneracji obrazów i klipów): plan STANDARD P6 — 24 ujęcia z 19 klipów, tryb „zgodnie ze scenariuszem”, intensywność 0,5; utwór 84 s. Skalowanie RTX VSR HIGH, interpolacja (60 kl./s) RTX VFG MEDIUM, H.265 NVENC, MP4. Status: **roboczy (draft)** — klipy P5 nie zostały zaakceptowane ręcznie (jak w P6).

| Eksport | Plik | Rozdz. | kl./s | Klatki | Długość [s] | Rozmiar [MB] | AI [s] | Całość [s] | Całość przed poprawką [s] | Cache | Sync |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|---|
| Fragment 20–30 s 1080p24 | `ACE_STEP_P7_EXCERPT_20_30S_1080P24.mp4` | 1920×1080 | 24 | 240 | 10,0 | 8,4 | 6,8 | 20,8 | 50,2 | 0/4 | PASS |
| Fragment po zmianie napisów | `ACE_STEP_P7_EXCERPT_20_30S_1080P24_SUBS.mp4` | 1920×1080 | 24 | 240 | 10,0 | 8,4 | 0 | 13,2 | 42,2 | 4/4 | PASS |
| 1080P24 | `ACE_STEP_P7_1080P24.mp4` | 1920×1080 | 24 | 2016 | 84,0 | 70,7 | 27,0 | 77,0 | 252,9 | 4/24 | PASS |
| 1080P60 | `ACE_STEP_P7_1080P60.mp4` | 1920×1080 | 60 | 5040 | 84,0 | 112,1 | 51,7 | 134,8 | 488,8 | 0/24 | PASS |
| 4K24 | `ACE_STEP_P7_4K24.mp4` | 3840×2160 | 24 | 2016 | 84,0 | 177,0 | 61,6 | 211,2 | 887,3 | 0/24 | PASS |
| 4K60 | `ACE_STEP_P7_4K60.mp4` | 3840×2160 | 60 | 5040 | 84,0 | 269,1 | 121,6 | 397,1 | błąd (limit ffprobe) | 0/24 | PASS |

Synchronizacja (np. 4K60): 5040 klatek = 84,000 s obrazu, audio AAC 48 kHz 84,000 s, start 0,0 s, różnica obraz–audio 0,000 s, audio nieobcięte. 1080P24 ma 4 trafienia cache z wcześniejszego fragmentu (te same segmenty). Klipy proceduralne (4) renderowane natywnie w docelowym FPS; 9 segmentów statycznych bez AI interpolacji. **4K60 jest praktyczne** na RTX 5070 Ti: 6,6 min dla 84 s utworu (AI 2 min). VRAM szczytowo 4,3–5,3 GB.

## 8. Tryb produkcji, projekty, menedżer modeli (§8–§11, §13)

- **Tryby (§8):** A — w pełni automatyczny (akceptacje zapisane jako `auto`, nigdy `manual`; eksport pozostaje roboczy), B — półautomatyczny (zatrzymuje się na każdej bramce), C — ręczny.
- **ACE-Step (§9):** import JSON — tekst, sekcje i wskazówki stylu do Reżysera; długość zmierzona z pliku audio ma pierwszeństwo (rozbieżność zapisywana), `audio_codes` ignorowane, plik audio wybiera użytkownik (lista kandydatów z folderu JSON).
- **Projekty i kolejka (§10):** nowy, otwórz, ostatnie, duplikuj (bez kopiowania materiałów), autozapis, wznowienie po przerwaniu („Dokończ”), zajętość dysku, eksport projektu (ZIP, opcjonalnie z materiałami); trwała kolejka zadań z ETA w `production.json`.
- **Menedżer modeli (§11):** 51 pozycji (49 zainstalowanych, 233,99 GB): rozmiar, licencja, funkcje, etap, wyniki benchmarku. Plan usunięcia pokazuje odzyskane miejsce i tracone funkcje; współdzielone enkodery/VAE nigdy nie są usuwane automatycznie (np. usunięcie Z-Image Turbo zachowuje `qwen_3_4b` i `z_image_vae`), modele domyślne zablokowane bez jawnej zgody, wykonanie wymaga zgody i tokenu planu (`PermissionError` bez zgody — sprawdzone). Żaden model nie został usunięty w P7.
- **Profile (§13):** Szybki (720p24, Lanczos, H.264; generowanie wideo ~480p LTX-2.5 INT8 „preview”), Standard (1080p24, VSR HIGH, H.265), Wysoka jakość (1080p24, VSR HIGH, LTX z DiffVAE, opcjonalnie VFG), Maksymalny (2160p24, VSR HIGH, opcjonalnie VFG), Własny. Domyślnie 24 kl./s.

## 9. Test aplikacji od zera i utwór instrumentalny (§15)

**Utwór instrumentalny** (`scripts/run_p7_pipeline_test.py instrumental`, 2026-12-08 06:01–06:07): Rxbyn — „Bad Side”
(instrumentalna wersja 75 s, CC BY), fragment 20–30 s, tryb A (w pełni automatyczny), profil „Szybki”. P1 9,5 s (cache), P3 97 s,
P4 65 s, P5 171 s, P6 2,6 s, P7 3,8 s; 4 klipy (1 proceduralny). **Anulowanie w trakcie P5** po 271 s (gotowe CLIP_002, CLIP_003) →
wznowienie 76 s: wygenerowany tylko brakujący CLIP_004, **0 klipów powtórzonych**. Eksport 720p24 roboczy (akceptacje automatyczne),
240 klatek = 10,0 s, synchronizacja PASS, przesunięcie audio względem utworu dokładnie 20,0 s (korelacja krzyżowa — po naprawie
planera P6: oś bezwzględna fragmentu). Dowody: `reports/p7_evidence/pipeline/`.

**Test aplikacji od zera przez interfejs prosty** (zredukowany 2026-12-08: fragment 20–30 s, maks. 5 klipów AI w 480p, cache
wszędzie, gdzie możliwe): **27/27 PASS w 597 s** — szczegóły, tabela kroków i opis 4 naprawionych błędów w
`reports/RAPORT_P7_1_SIMPLE_INTERFACE.md` (sekcje 2–5). Pierwszy przebieg (2026-12-07 21:41) nie był zawieszeniem — komputer
został ręcznie uśpiony na 8 h, a limit testu liczył czas zegarowy.

## 10. Podgląd i porównania (§12)

Napisy w zakładce „Montaż” są rysowane na obrazie podglądu (`OverlayVideoView`: kontur, rozmiar względem wysokości eksportu, pozycja z ustawień), zsynchronizowane z zegarem audio. Panel „Produkcja P7” renderuje fragmenty „przed / po skalowaniu” i „24 vs 60 kl./s” i pokazuje je w oknie porównania z synchronicznym odtwarzaniem, krokiem klatka po klatce i zoomem 100 % z przesuwaniem; eksport P7 korzysta z gotowego planu P6 bez ponownego uruchamiania P1–P5.

## 11. Uruchamianie, instalator, licencje (§17)

- `VClipMk.bat` → `python -m src.launcher_check --quiet` (1,7 s): folder i strażnik zapisu, GPU (compute 12.0), sterownik ≥ 570, VRAM, RAM, wolne miejsce z rezerwą 100 GB, środowiska (`.venv310`, ComfyUI, lyrics, SongFormer/WSL2), nvidia-vfx, modele domyślne (23), FFmpeg, NVENC — wszystko OK. Błąd krytyczny (kod 2) przerywa start z komunikatem; raport `logs\system_check.{txt,json}`.
- `scripts/install_vclipmk.ps1 -Target <katalog>`: odmawia dysku systemowego (sprawdzone dla `C:\VClipMk`), kopiuje kod bez modeli/cache/środowisk, zapisuje `config\install_root.txt`, uruchamia `setup.ps1`. Test rzeczywisty: instalacja w `J:\VClipMk_installtest` → `python -m src.pathcheck --check` OK, strażnik chroni nowy katalog; katalog testowy usunięty po teście. `src/paths.py`, `project_env.ps1`, `VClipMk.bat` i skrypt WSL SongFormer czytają katalog z `install_root.txt` (koniec stałego `J:\VClipMk`).
- Licencje ograniczające (pokazywane przy starcie i w Menedżerze modeli): NVIDIA Music Flamingo (tylko niekomercyjnie), LTX-2.x Community License (LTX-2.5, VAE, upscaler latentny), Gemma 4 (enkoder LTX), NVIDIA RTX Video `nvidia-vfx` (własnościowa, bez redystrybucji). SongFormer CC-BY-4.0 (zweryfikowane).
- README zaktualizowane (PL + streszczenie EN).

## 12. Zapisy na C: (§0)

Zapisy na C: w P7 monitorowane dla każdego komponentu (`reports/p7_evidence/monitor/`, surowe logi poza repozytorium):
strażnik zapisu — 0 naruszeń we wszystkich przebiegach. NGX (`C:\ProgramData\NVIDIA\NGX\models\{vsr,truehdr}`, ~23 MB) —
zatwierdzony wyjątek sterownika (`driver_exception`). Cache shaderów D3D sterownika (`%LOCALAPPDATA%\NVIDIA\DXCache`, plik
współdzielony) — zapisywany przez sterownik przy odtwarzaniu wideo w Qt, nieprzekierowywalny; czeka na decyzję użytkownika.
Awaria testu nocnego zostawiła zrzut (usunięty) i raport WER (zarchiwizowany na J: z weryfikacją SHA-256 i usunięty). Pełna tabela
porządków: raport P7.1, sekcja 7.

## 13. Regresja P1–P6 (§16)

Pełna tabela: `reports/RAPORT_P7_1_SIMPLE_INTERFACE.md`, sekcja 6 (dowody `reports/p7_1_evidence/regression/`). Po wszystkich
zmianach P7/P7.1 (w tym planera P6): P2 37/37, P3 34/34, P4 92/92 + 94/94, P5 8/8 + 8/8, GUI „Wideo” 12/12, dokładność P6 15/15,
GUI „Montaż” 11/11, dokładność P7 18/18, kontrola techniczna 9/9, odzyskiwanie zadań 15/15, E2E prostego interfejsu 27/27.
Wcześniejsze wyniki z 2026-12-07 (`reports/p7_evidence/regression/`): P2/P3 w środowisku lyrics, zamrożone listy pakietów.

## 14. Ograniczenia i znane problemy

- Benchmark skalowania częściowy (5 z 10 klipów) — decyzja użytkownika; kolejność „skalowanie → interpolacja” niezmierzona.
- Test od zera zredukowany do fragmentu 10 s (decyzja użytkownika); pełny utwór 240 s z 30 klipami nie był produkowany w P7.
- Eksporty ACE-Step są robocze (klipy P5 nie były akceptowane ręcznie).
- Real-ESRGAN w 4K wymaga ~34 GB RAM i ~6 GB VRAM przy 0,6 kl./s — praktyczny tylko dla krótkich fragmentów.
- Jawne uśpienie komputera nie jest blokowane; zadanie przerwane w ten sposób wznawia się przyciskiem „Dokończ”.
- Pozostałe ograniczenia P7.1: raport P7.1, sekcja 8.
