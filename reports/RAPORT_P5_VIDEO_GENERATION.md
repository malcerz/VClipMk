# VClipMk 0.5.0 — P5: AI Video Generation & Motion Consistency

Data: 2026-12-07. Sprzęt: NVIDIA GeForce RTX 5070 Ti 16 GB (Blackwell, SM 12.0), 64 GB RAM, sterownik 610.88, Windows 11.
Status: **P5 zrealizowane** (z ograniczeniami i uwagami opisanymi w §14). Silnik finalnego montażu P6 nie został rozpoczęty.

Dowody nieprywatne: `reports/p5_evidence/` (benchmark, 10-scenowe plansze porównawcze 0/25/50/75/100%, zrzuty GUI z utworu CC BY Rxbyn, regresje, logi monitora C:). Dowody z prywatnego utworu post-punk ACE-Step leżą wyłącznie lokalnie w `reports/p5_evidence/private/` (wykluczone z Git w `.gitignore`).

Ścieżki profilu użytkownika w raporcie zapisano jako `%USERPROFILE%`.

---

## 1. Zakres i architektura P5

Wykorzystano istniejący backend **ComfyUI v0.47.3** (`e99239b`) oraz środowisko `environments\comfyui` z P4 — bez instalowania drugiej kopii, bez custom nodes i bez modyfikacji środowisk Python P1–P4.

Nowe moduły w `src/videogen/` i GUI:

| Plik | Rola |
|---|---|
| `src/videogen/models.py` | Rejestr 17 plików wag (modele A, B, C) i 9 konfiguracji generatorów, weryfikacja SHA-256 i rozmiaru, strażnik rezerwy dysku `MIN_RESERVE_BYTES = 100 GiB` na `J:`, wznawialne pobieranie ze stall-retry. |
| `src/videogen/profiles.py` | Profile `Podgląd` (~480p, ≤3 s), `Standard` (~720p, 4–6 s, 24 FPS), `Jakość` (~720p, DiffVAE, opcjonalne FLF2V) i `Własny`. Rozwiązywanie geometrii i liczby klatek wg wymagań generatora (`4n+1` / `8n+1`, wielokrotności 16/32/64, natywne FPS 24 lub 16); zapis obu zestawów parametrów (`requested` i `actual`). |
| `src/videogen/workflows.py` | Oficjalne grafy API ComfyUI (zero custom nodes): `wan22_5b` (`video_wan2_2_5B_ti2v.json`, I2V/T2V + opcjonalna LoRA FastWan), `ltx25` (`video_ltx2_5_i2v.json` single/two-stage z upscalerem x2, `video_ltx2_5_flf2v.json` z `LTXVAddGuide`/`LTXVCropGuides`, eksperymentalne A2V z `LTXVAudioVAEEncode` + `SetLatentNoiseMask`; domyślnie bez dźwięku modelu), `wan22_14b` (`video_wan2_2_14B_i2v.json` / `flf2v.json` high+low + opcjonalne LightX2V). |
| `src/videogen/procedural.py` | Optymalizacja bez AI (§10): klasyfikacja oraz renderowanie FFmpeg (`black`, `solid_color`, `card`, `static_still`, `ken_burns` 2D) z zachowaniem ręcznego nadpisania `force_ai`; pełna weryfikacja `ffprobe` (rozdzielczość, klatki, FPS wymierny, timebase, kodek, pix_fmt). |
| `src/videogen/assets.py` | Magazyn `assets/video_assets.json` (blokada międzyprocesowa `msvcrt`, zapis atomowy), katalogi `assets/videos/{,alternatives,thumbnails,preview,procedural}/`, zachowywanie wszystkich wersji, ochrona `locked`, ręczna akceptacja oddzielona od QC, wymóg zaakceptowanej klatki P4 dla `production_ready`, oznaczanie `needs_update` wyłącznie dla zależnego `CLIP_ID`. |
| `src/videogen/qc.py` | Automatyczna kontrola jakości wideo na CPU (ponowne użycie DINOv2-small, SigLIP base, YuNet + SFace z P4 + OpenCV Farneback optical flow): spójność klatki 0 z referencją P4, dryf postaci i koloru, migotanie, powielone/zamrożone klatki, nagłe cięcia, rozróżnienie ujęć celowo statycznych od zamrożonych, plansze 0%/25%/50%/75%/100%. Statusy: `pending`, `generating`, `generated`, `qc_warning`, `rejected`, `approved`, `locked`, `failed`, `needs_update`. |
| `src/videogen/plan.py` | Budowa planu dokładnie **1 unikalny klip na `CLIP_ID`** (nigdy per ujęcie montażowe), kontrola `min_required_duration` z `editing_plan.json`. |
| `src/videogen/runner.py` | Proces roboczy (`environments\comfyui`): trwała kolejka `assets/video_queue.json`, wznowienie po awarii/restarcie, pauza/anulowanie, blokada uśpienia Windows (`src.power.keep_awake`), wyłączność VRAM (zwalnianie Ollama Qwen 11435 i zatrzymanie ComfyUI), 5-stopniowe odzyskiwanie po OOM (`reserve_3gb` → `lowvram` + Tiled VAE bez cichego obniżania jakości), zdarzenia JSON dla GUI. |
| `src/gui/video_tab.py` + `src/gui/app.py` | Zakładka **„Wideo”** z 4 podzakładkami: **Modele**, **Klipy** (odtwarzacz z pętlą, krok klatka po klatce, plansza 0–100%, porównanie z referencją i wersjami, edycja promptu/seeda/generatora, ręczna akceptacja/odrzucenie/blokada), **Kolejka** (profile, telemetria GPU/VRAM/RAM/temp/moc/energia, podgląd live, ETA) i **Storyboard wideo** (odtwarzanie segmentów `editing_plan.json` z oryginalną muzyką lub klatka P4 z banerem „Wideo niegotowe”). |

---

## 2. Zainstalowane modele i środowiska

### 2.1. Środowiska (wszystkie niezmienione względem migawki sprzed P5)

| Środowisko | Wersja Python / główne pakiety | Zgodność `pip freeze` przed/po |
|---|---|---|
| `.venv310` (GUI, P1, P3) | Python 3.10.11, PySide6, Librosa, pyqtgraph | **Identyczne** (`freeze_venv310_{start,end}.txt`) |
| `environments\lyrics` (P2) | Python 3.10, torch 2.8+cu128, WhisperX 3.8.6, Demucs 4.1 | **Identyczne** (`freeze_lyrics_{start,end}.txt`) |
| `environments\comfyui` (P4 + P5) | Python 3.13.18, torch 2.14.1+cu130, CUDA 13.0, cuDNN 9.24, comfy-kitchen 0.2.42, opencv-python-headless 5.1.0.95 | **Identyczne** (`freeze_comfyui_{start,end}.txt`) |
| `engines\ComfyUI` | **v0.47.3** (`e99239bf30d448c613b640a05e352dfe41d3834f`), 0 custom nodes | **Bez zmian** |

### 2.2. Zainstalowane modele wideo (`J:\VClipMk\models\comfyui`, łączny rozmiar plików wideo: **115,26 GB**)

Wszystkie pliki zweryfikowano pod kątem dokładnego rozmiaru i skrótu SHA-256 (LFS OID).

| Model / rola | Plik | Źródło HF | Bajty | GB |
|---|---|---|---:|---:|
| **Model A — Wan 2.2 TI2V 5B (FP16)** | `diffusion_models/wan2.2_ti2v_5B_fp16.safetensors` | `Comfy-Org/Wan_2.2_ComfyUI_Repackaged` | 9 999 658 848 | 10,00 |
| **Model A — Wan 2.2 TI2V 5B (FP8 scaled)** | `diffusion_models/Wan2_2-TI2V-5B_fp8_e4m3fn_scaled_KJ.safetensors` | `Kijai/WanVideo_comfy_fp8_scaled` | 5 277 255 650 | 5,28 |
| **Model A — FastWan LoRA (8 kroków)** | `loras/Wan2_2_5B_FastWanFullAttn_lora_rank_128_bf16.safetensors` | `Kijai/WanVideo_comfy` | 660 874 456 | 0,66 |
| **Model A/C — Koder tekstu UMT5-XXL FP8** | `text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors` | `Comfy-Org/Wan_2.2_ComfyUI_Repackaged` | 6 735 906 897 | 6,74 |
| **Model A — VAE Wan 2.2** | `vae/wan2.2_vae.safetensors` | `Comfy-Org/Wan_2.2_ComfyUI_Repackaged` | 1 409 400 960 | 1,41 |
| **Model B — LTX-2.5 22B Distilled (NVFP4)** | `diffusion_models/ltx-2.5-22b-distilled-transformer-nvfp4.safetensors` | `comfyicu/LTX-2.5` (mirror `Lightricks/LTX-2.5` z metadanymi kwantyzacji ComfyUI) | 18 721 732 720 | 18,72 |
| **Model B — LTX-2.5 22B Distilled (INT8 ConvRot)** | `diffusion_models/ltx-2.5-22b-distilled-transformer-comfy-int8-convrot.safetensors` | `comfyicu/LTX-2.5` (identyczny rozmiar/wagi jak `Lightricks/LTX-2.5`) | 21 504 034 224 | 21,50 |
| **Model B — Koder tekstu Gemma4-12B INT8** | `text_encoders/gemma4-12b-with-proj-ltx-2.5-comfy-int8-convrot.safetensors` | `comfyicu/LTX-2.5` | 15 372 971 786 | 15,37 |
| **Model B — Video ConvVAE BF16** | `vae/ltx-2.5-video-vae-conv-bf16.safetensors` | `comfyicu/LTX-2.5` | 1 452 269 922 | 1,45 |
| **Model B — Video DiffVAE BF16** | `vae/ltx-2.5-video-vae-bf16.safetensors` | `comfyicu/LTX-2.5` | 1 472 223 346 | 1,47 |
| **Model B — Audio VAE BF16** | `vae/ltx-2.5-audio-vae-bf16.safetensors` | `comfyicu/LTX-2.5` | 364 866 540 | 0,36 |
| **Model B — Spatial Upscaler x2 BF16** | `latent_upscale_models/ltx-2.5-latent-spatial-upscaler-x2-bf16-1.0.safetensors` | `comfyicu/LTX-2.5` | 995 778 752 | 1,00 |
| **Model C — Wan 2.2 I2V A14B High-Noise FP8** | `diffusion_models/wan2.2_i2v_high_noise_14B_fp8_scaled.safetensors` | `Comfy-Org/Wan_2.2_ComfyUI_Repackaged` | 14 294 742 832 | 14,29 |
| **Model C — Wan 2.2 I2V A14B Low-Noise FP8** | `diffusion_models/wan2.2_i2v_low_noise_14B_fp8_scaled.safetensors` | `Comfy-Org/Wan_2.2_ComfyUI_Repackaged` | 14 294 742 832 | 14,29 |
| **Model C — LightX2V 4-step LoRA High** | `loras/wan2.2_i2v_lightx2v_4steps_lora_v1_high_noise.safetensors` | `Comfy-Org/Wan_2.2_ComfyUI_Repackaged` | 1 226 977 424 | 1,23 |
| **Model C — LightX2V 4-step LoRA Low** | `loras/wan2.2_i2v_lightx2v_4steps_lora_v1_low_noise.safetensors` | `Comfy-Org/Wan_2.2_ComfyUI_Repackaged` | 1 226 977 424 | 1,23 |
| **Model C — VAE Wan 2.1** | `vae/wan_2.1_vae.safetensors` | `Comfy-Org/Wan_2.2_ComfyUI_Repackaged` | 253 815 318 | 0,25 |

Uwaga: oficjalne repozytorium `Lightricks/LTX-2.5` ma flagę `gated: auto` (HTTP 401 bez tokenu HF); użyto niegatingowanego mirrora `comfyicu/LTX-2.5` (identyczne rozmiary bajtowe dla INT8, VAE i upscalera oraz poprawny nagłówek `_quantization_metadata` dla ComfyUI NVFP4). Pełnego BF16 22B (42 GB) świadomie nie pobierano.

---

## 3. Weryfikacja natywnych kerneli Blackwell (FP8 / INT8 / NVFP4 / SDPA)

Test mikrobenchmarkowy macierzy `4096×4096×4096` na RTX 5070 Ti (`scripts/benchmark_videos.py --suite kernels`, dane: `p5_evidence/benchmark/benchmark.json`):

| Operacja / backend | Czas [ms] | Wydajność [TFLOPS] | Przyspieszenie vs BF16 | Status natywnej arytmetyki |
|---|---:|---:|---:|---|
| `torch.nn.functional.linear` (BF16) | 1,434 | 95,9 | 1,00× | Baseline |
| `torch._scaled_mm` (FP8 e4m3fn) | 0,710 | 193,7 | **2,02×** | Natywny Tensor Core FP8 |
| `comfy_kitchen.int8_linear(..., convrot=True)` (CUDA) | 0,509 | 270,3 | **2,82×** | Natywny kernel CUDA INT8 ConvRot |
| `comfy_kitchen.scaled_mm_nvfp4` (CUDA) | 0,225 | 611,9 | **6,38×** | Natywny Tensor Core Blackwell NVFP4 |

Backendy SDPA w PyTorch 2.14.1+cu130 (Windows):
- `FLASH_ATTENTION`: niedostępny (wheel PyTorch dla Windows nie jest kompilowany z FlashAttention).
- **`CUDNN_ATTENTION` (cuDNN 9.24)**: **3,34 ms** (30×, `1×16×1024×128`) — **2,32× szybszy** niż `EFFICIENT_ATTENTION` (7,76 ms).
- `comfy_kitchen` CUDA: dostępny `sol_attn` (używany przez `--use-ck-attention`).

**Ważny wniosek (§7):** Sam format zapisu wag na dysku nie gwarantuje przyspieszenia w całym grafie:
1. W `Wan2_2-TI2V-5B_fp8_e4m3fn_scaled_KJ.safetensors` wagi używają starszego schematu kluczy `scale_weight` bez `_quantization_metadata` ComfyUI — w rezultacie zarówno domyślny ComfyUI, jak i flaga `--fast fp8_matrix_mult` dają identyczny czas jak FP16 (**36,0 s vs 36,2 s** w 480p; **291,5 s vs 291,8 s** w 720p), a FP8 zmniejsza jedynie zajętość RAM/dysku (−4,3 GiB RSS, −4,7 GB dysku).
2. W **LTX-2.5 22B** (`NVFP4` i `INT8 ConvRot`) log ComfyUI potwierdza aktywację natywnych operacji (`Found quantization metadata version 1 / Native ops: ..., nvfp4, ..., float8_e4m3fn, int8_tensorwise`), ale na GPU 16 GB model 22B (18,7–21,5 GB) jest ograniczony przepustowością PCIe podczas strumieniowania DynamicVRAM (średni pobór mocy 138–147 W wobec 277 W w Wan 5B). Ponadto `int8_linear` (ConvRot) ma niższy narzut dynamicznej kwantyzacji aktywacji niż `nvfp4`, przez co w praktyce okazał się **o ~5% szybszy** niż NVFP4.

---

## 4. Benchmark RTX 5070 Ti (Modele A, B, C, tryby, attention, offloading)

`scripts/benchmark_videos.py`, pełne dane: `reports/p5_evidence/benchmark/benchmark.json`. W każdej głównej konfiguracji wykonano zimny start serwera + **3 rzeczywiste generacje** (1 zimna + 2 ciepłe) na identycznych obrazach P4 i równoważnych promptach.

### 4.1. Główna macierz porównawcza (480p krótki i 720p ~5 s)

| Konfiguracja | Rozdz. / kl.@FPS | Dysk [GB] | Zimny [s] | Ciepły śr. [s] | Gen FPS | s/s | Etapy ciepłe [s]: load / TE / denoise / VAE / enc | VRAM [GiB] | RSS [GiB] | RAM [GiB] | Moc [W] | Energia [J] | Zwoln. VRAM free/stop [s] |
|---|---|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---:|---|
| Wan 2.2 5B FP16 (480p 2 s) | 832×480 · 49@24 | 18,14 | 45,8 | 36,2 | 1,35 | 17,7 | 0,05 / 1,05 / 28,4 / 5,9 / 0,46 | 15,57 | 3,36 | 46,3 | 258 | 9 906 | 0,001 / 0,014 |
| Wan 2.2 5B FP16 (720p 5 s) | 1280×704 · 121@24 | 18,14 | 287,9 | 291,8 | 0,42 | 57,9 | 0,18 / 0,97 / 254,2 / 38,2 / 2,12 | 15,61 | 12,63 | 56,3 | 277 | 79 806 | 0,002 / 0,018 |
| Wan 2.2 5B FP8 (480p 2 s) | 832×480 · 49@24 | 13,42 | 41,3 | 36,1 | 1,36 | 17,7 | 0,05 / 0,68 / 28,6 / 5,9 / 0,54 | 15,23 | 3,88 | 46,6 | 269 | 9 979 | 0,001 / 0,016 |
| Wan 2.2 5B FP8 (720p 5 s) | 1280×704 · 121@24 | 13,42 | 287,7 | 291,5 | 0,42 | 57,8 | 0,07 / 1,07 / 248,1 / 38,6 / 2,22 | 15,64 | 8,31 | 52,1 | 278 | 79 999 | 0,002 / 0,019 |
| Wan 2.2 5B FastWan (480p 2 s, 8 kr.) | 832×480 · 49@24 | 14,08 | 18,5 | **13,3** | **3,69** | **6,5** | 0,05 / 0,62 / 5,9 / 5,8 / 0,48 | 15,15 | 3,84 | 47,6 | 224 | 3 188 | 0,001 / 0,016 |
| Wan 2.2 5B FastWan (720p 5 s, 8 kr.) | 1280×704 · 121@24 | 14,08 | 94,9 | 255,5¹ | 0,47 | 50,7 | 0,14 / 1,14 / 209,5 / 38,8 / 2,41 | 15,46 | 5,45 | 49,5 | 175 | 34 642 | 0,002 / 0,018 |
| LTX-2.5 NVFP4 (480p 2 s, 1-stage) | 832×480 · 49@24 | 36,91 | 43,4 | 27,3 | 1,79 | 13,4 | 0,06 / 6,94 / 18,0 / 1,5 / 0,54 | 15,52 | 14,05 | 57,2 | 87 | 2 516 | 0,001 / 0,018 |
| **LTX-2.5 NVFP4 (720p 5 s, 2-stage)** | 1280×704 · 121@24 | 36,91 | 66,7 | **48,9** | 2,48 | 9,7 | 0,14 / 7,14 / 30,9 / 8,0 / 2,27 | 15,50 | 17,42 | 60,3 | 138 | **7 152** | 0,002 / 0,020 |
| LTX-2.5 INT8 (480p 2 s, 1-stage) | 832×480 · 49@24 | 39,69 | 40,2 | 25,1 | 1,95 | 12,3 | 0,06 / 7,05 / 15,5 / 1,5 / 0,53 | 15,50 | 15,26 | 58,1 | 92 | **2 503** | 0,004 / 0,030 |
| **LTX-2.5 INT8 (720p 5 s, 2-stage)** | 1280×704 · 121@24 | 39,69 | 64,1 | **46,6** | **2,60** | **9,2** | 0,17 / 7,30 / 27,8 / 8,4 / 2,39 | 15,50 | 17,69 | 60,1 | 147 | 7 309 | 0,001 / 0,043 |
| Model C: Wan 2.2 A14B LightX2V (480p 3 s, 4 kr.) | 832×464 · 49@16 | 38,03 | 46,0 | 47,2 | 1,04 | 15,4 | high+low 4 kroki | 15,54 | 10,87 | — | 195 | 9 120 | PASS |
| Model C: Wan 2.2 A14B LightX2V (720p 5 s, 4 kr.) | 1280×720 · 81@16 | 38,03 | 280,7 | 280,1 | 0,29 | 55,3 | high+low 4 kroki | 15,54 | 28,66 | — | 252 | 70 100 | PASS |
| Model C: Wan 2.2 A14B FP8 (480p 3 s, 20 kr.) | 832×464 · 49@16 | 35,58 | 268,6 | 263,9 | 0,19 | 86,2 | high+low 20 kroków | 15,19 | 21,33 | — | 261 | 68 955 | PASS |
| Model C: Wan 2.2 A14B FP8 (720p 5 s, 20 kr.) | 1280×720 · 81@16 | 35,58 | ~2100² | — | ~0,04 | ~415 | 10/10 high = 19m00s (120,3 s/it) | 15,5+ | — | — | — | — | przerwano² |

¹ `wan5b_fast_720p_5s`: w kolejnych przebiegach w 720p 121 kl. DynamicVRAM zaczął przerzucać spatchowane warstwy LoRA do pamięci systemowej (spadek mocy z 224 W do 175 W i wzrost czasu z 94,9 s do 255,5 s).
² `wan14b_fp8_720p_5s`: po zmierzeniu pełnych 10/10 kroków eksperta high-noise (19 min 00 s, 120,3 s/it) oraz pierwszych 2 kroków low-noise (~90–120 s/it, szacowany czas ~35 min/klip — 45× wolniej niż LTX-2.5) przebieg przerwano jako niepraktyczny dla 16 GB VRAM.

### 4.2. Tryby LTX-2.5 (single-stage, two-stage, DiffVAE, FLF2V) i Wan 5B T2V

| Tryb | Rozdz. / kl. | Zimny [s] | Ciepły [s] | VAE decode [s] | Energia [J] | Uwagi |
|---|---|---:|---:|---:|---:|---|
| LTX-2.5 NVFP4 Single-stage (720p 5 s) | 1280×704 · 121f | 69,7 | 53,2 | 7,9 | 10 181 | Wolniejszy i +42% energii niż two-stage |
| LTX-2.5 NVFP4 Two-stage x2 ConvVAE (720p 5 s) | 1280×704 · 121f | 66,7 | **48,9** | **8,0** | **7 152** | Lepszy czas, energia i ostrość |
| LTX-2.5 NVFP4 Two-stage x2 **DiffVAE** (720p 5 s) | 1280×704 · 121f | 76,6 | 59,7 | 17,6 | 9 750 | Nieznacznie ostrzejsze detale rzęs/włosów (+10,8 s) |
| LTX-2.5 NVFP4 **FLF2V** (First+Last, 720p 3 s) | 1280×704 · 73f | 57,8 | 44,1 | 4,9 | 7 684 | Działa poprawnie; najlepiej przy wspólnym tle klatki start/end |
| Wan 2.2 5B FP8 **T2V** (480p 2 s, bez obrazu) | 832×480 · 49f | 43,3 | 43,3 | 6,8 | 10 145 | PASS — opcja dla klipów bez referencji |

### 4.3. Porównanie mechanizmów attention (Wan 5B FP8, 480p 2 s, bez custom extensions)

| Flaga ComfyUI | Zimny [s] | Ciepły [s] | Energia [J] | Wnioski |
|---|---:|---:|---:|---|
| `default` (PyTorch cuDNN 9.24 SDPA) | 39,7 | 36,0 | 9 976 | Stabilny baseline |
| `--use-pytorch-cross-attention` | 39,5 | 36,1 | 9 974 | Identyczne z `default` |
| **`--use-ck-attention` (Comfy Kitchen CUDA SOL)** | **36,8** | **33,8** | **9 312** | **−6,2% czasu i −6,7% energii** |
| `--use-quad-cross-attention` | 47,7 | 45,0 | 12 592 | +25% wolniejszy |
| `--fast fp8_matrix_mult` | 39,5 | 36,0 | 9 972 | Brak zysku dla legacy FP8 `scale_weight` |

### 4.4. Wpływ odciążania (offloadingu) na RAM i szybkość LTX-2.5 (NVFP4, 720p 3 s two-stage)

| Tryb offloadingu | Zimny [s] | Ciepły [s] | VRAM [GiB] | RSS [GiB] | RAM sys. [GiB] | Moc [W] | Energia [J] |
|---|---:|---:|---:|---:|---:|---:|---:|
| `default` (DynamicVRAM) | 55,8 | 45,2 | 15,55 | 14,32 | 54,7 | 105 | 5 059 |
| `--async-offload` | 56,5 | 46,9 | 15,59 | 14,45 | 54,7 | 103 | 5 110 |
| `--disable-async-offload` | 54,3 | 40,4 | 15,58 | 13,61 | 53,7 | 108 | 4 729 |
| **`--reserve-vram 3.0`** | **44,6** | **36,9** | 15,55 | 16,02 | **43,7** | 119 | **4 580** |
| `--disable-dynamic-vram --lowvram` | 320,8 | 197,4 | 15,57 | 37,43 | 63,9 | 46 | 10 538 |

**Kluczowe odkrycie:** `--reserve-vram 3.0` eliminuje stronicowanie WDDM przy granicy 16 GB VRAM — przyspiesza LTX-2.5 o **18,4%** (36,9 s vs 45,2 s) i obniża zużycie RAM o **11 GiB**! Ustawiono `reserve_3gb` jako domyślny parametr profili Standard/Jakość oraz pierwszy stopień odzyskiwania OOM (przed awaryjnym `lowvram`).

---

## 5. Test jakości i spójności ruchu (10 scen §8)

`scripts/motion_quality_test.py` — 10 scen na rzeczywistych obrazach P4 (720p 1280×704, 3,0 s / 73 kl.@24 FPS, 3 modele = 30 filmów testowych). Plansze zbiorcze z klatkami 0%, 25%, 50%, 75%, 100%:
- `reports/p5_evidence/motion_quality/board_compare_01_05.jpg` (sceny 1–5)
- `reports/p5_evidence/motion_quality/board_compare_06_10.jpg` (sceny 6–10)
- plansze per model: `board_{ltx25_int8,ltx25_nvfp4,wan22_ti2v_5b_fp8}_{01_05,06_10}.jpg`

Ocena po rzeczywistym obejrzeniu wszystkich plansz (metryki DINOv2/SFace/optical flow traktowane wyłącznie pomocniczo):

| # | Scena | `ltx25_int8` (~34–49 s) | `ltx25_nvfp4` (~36–55 s) | `wan22_ti2v_5b_fp8` (~124–128 s) |
|---|---|---|---|---|
| 1 | Statyczny portret + subtelna mimika | **Najlepszy**: spokojne mrugnięcie, stabilny wzrok, SFace 0,83, flow 0,13 | Wyraźniejszy uśmiech i pochylenie głowy (SFace 0,63) | Bardzo statyczny (flow 0,05, 3 duplikaty) |
| 2 | Powolny najazd na twarz | Płynny najazd, ostra broda/okulary/szalik, naturalne mrugnięcie (flow 0,24) | Porównywalny, bardzo dobry (flow 0,23) | Poprawny najazd, 3,6× wolniejszy |
| 3 | Postać idąca | Naturalny krok i ruch żółtego płaszcza po alejce z liśćmi (flow 0,59) | Porównywalny (flow 0,58) | Dobry chód, lekko miększe detale twarzy w f72 |
| 4 | Postać obracająca głowę | Płynny obrót z profilu ku kamerze, spójne okulary i tło (SFace 0,60) | Porównywalny (SFace 0,69) | Szerszy obrót ku kamerze, lekki dryf jasności tła |
| 5 | Dwie postacie w jednym kadrze | **Najlepszy**: obie twarze i stroje w pełni rozdzielne (`minD=0,98`, SFace 0,74), bez morfingu | Bardzo dobry (`minD=0,96`, SFace 0,54) | Poprawny, 3,6× wolniejszy |
| 6 | Postać z rekwizytem (kompas) | Zachowany kształt kompasu i dłoni, subtelny ruch palców (SFace 0,75) | Dobry, lekko niższa spójność (`minD=0,66`) | Mocniejsze pochylenie głowy, rozmywa detale kompasu |
| 7 | Panorama miasta | Płynna panorama w prawo, brak falowania wieżowców, ruch świateł (flow 0,19) | Płynna panorama (flow 0,13) | Niemal zamrożony (flow 0,05) |
| 8 | Mgła, deszcz, wiatr (port nocą) | Rowerzysta jedzie w głąb mokrej ulicy, odbicia neonów drżą naturalnie | Porównywalny | Mocniejszy zoom kamery, lekki dryf barw |
| 9 | Dynamiczna kamera (loft Rxbyn) | **Jednoznaczny zwycięzca**: płynny orbit przy zachowaniu stojącej postaci i sukni (`minD=0,86`, SFace 0,56) | **Wada**: od f54 postać przewraca się / kładzie na podłodze (SFace 0,20) | **Poważna deformacja**: gwałtowne cięcie, rozbita anatomia sukni (flow 2,94, flicker 1,59) |
| 10 | Styl ilustracyjny / akwarela | **Znakomity**: 100% zachowana faktura akwareli i tuszu, płynąca mgła (`minD=0,90`, flow 0,20) | Znakomity (`minD=0,89`, flow 0,20) | **Zamrożony**: `qc_warning` (flow 0,01, 28/72 powielonych klatek, 17 kl. stop-klatki) |

**Ocena opcjonalnego Modelu C (`wan22_i2v_14b_lightx2v`):** w benchmarku 720p 5 s wygenerował bardzo naturalny gest poprawiania włosów dłonią, jednak czas 280 s (6× wolniej od LTX-2.5), 28,7 GiB RSS, 70 kJ i natywne 16 FPS sprawiają, że nie uzasadnia roli modelu domyślnego — pozostaje jako opcjonalny backend do wybranych ujęć gestykulacji.

---

## 6. Test rzeczywistego teledysku ACE-Step (§14)

Wykorzystano istniejące projekty z P4 bez ponownego generowania scenariusza P3 ani zaakceptowanych obrazów P4. Generator: **`ltx25_int8`** (`Standard`, 1280×704, 121 kl.@24 FPS, two-stage x2, `--reserve-vram 3.0`). Prywatne wideo i arkusze zapisano wyłącznie w `reports/p5_evidence/private/acestep_video/` (poza Git).

| Etap | Projekt / wersja | Ujęcia / unikalne klipy | AI vs proceduralne | Całkowity czas | Śr. czas klipu AI | Weryfikacja SHA-256 i ffprobe |
|---|---|---:|---|---:|---:|---|
| **Etap A (30 s)** | `acestep_postpunk_95eb493b` (`v001`) | 9 ujęć / **7 klipów** | 6 AI + 1 proceduralny | **317,2 s** (5m 17s) | ~44 s | 0 błędów (`verify=[]`) |
| **Etap B (pełny ekonomiczny)** | `acestep_postpunk_95eb493b_p4economy` (`v002`) | 24 ujęcia / **19 klipów** | **15 AI + 4 proceduralne** | **735,9 s** (12m 16s) | ~44,5 s | 0 błędów (`verify=[]`) |

- **Oszczędność proceduralna (§10):** 4 z 19 klipów w Etapie B (2 czarne ekrany `CLIP_018/019` po 0,31 s + 2 ujęcia bez ruchu postaci `CLIP_011/016` Ken Burns po 0,85–0,92 s) wyrenderował FFmpeg bez użycia GPU, oszczędzając ok. **3 minuty** pracy GPU.
- **Zgodność z estetyką Cold Wave (przegląd arkusza wideo):** ruch w klipach jest spokojny, melancholijny i powolny (przewracanie strony notesu, wyrastanie drzew akwarelowych ze szkicownika `CLIP_006`, rozlewanie ciemnego tuszu `CLIP_013/017`, pełzające cienie światła słonecznego `CLIP_008`, powolny najazd na dłonie piszące ołówkiem `CLIP_010/014`) — odpowiada estetyce Cold Wave, a nie nerwowemu podążaniu za BPM.
- **Wady wyłapane przez VideoQC i przegląd wzrokowy:** `CLIP_004` (Etap B) ściemnia się do czerni przy 100% (`ΔE 74,8`, `minD=-0,05`), `CLIP_002` ma przejściowe zażółcenie przy 25% (`ΔE 46,1`), a `CLIP_006` (Etap A) najeżdża zbyt blisko na brodę — wszystkie zostały poprawnie oznaczone `qc_warning` do ewentualnej ręcznej regeneracji innym seedem. `CLIP_017` (zamierzony fade-to-black tuszem) również dostał flagę QC — potwierdza to, że decyzja o akceptacji musi pozostać po stronie człowieka.

---

## 7. Eksperyment Audio-to-Video (§15)

Przetestowano lokalny workflow LTX-2.5 z własnym 6-sekundowym wycinkiem audio (`145 kl.@24 FPS`, 832×448, `LTXVAudioVAEEncode` + `SetLatentNoiseMask(0)` + `include_model_audio=False`, bez modyfikacji oryginalnego utworu):

| Wariant | Audio wejściowe | Czas [s] | Optical flow | `ref_dino` | Obserwacja wizualna |
|---|---|---:|---:|---:|---|
| `i2v_no_audio` | Brak | 44,9 (zimny) | 0,259 | 0,971 | Płynny najazd i ruch postaci, usta zamknięte |
| `a2v_rhythm_motion` | Fragment instrumentalno-rytmiczny (12–18 s) | 33,9 | 0,118 | 0,966 | Stabilny styl akwarelowy, subtelne mrugnięcia; **brak pewnej synchronizacji z beatem** |
| `a2v_vocal_lipsync_exp` | Fragment z wokalem (24–30 s) | 33,9 | 0,063 | 0,971 | W f72–f108 model wyraźnie otwiera usta i animuje ekspresję śpiewu; synchronizacja orientacyjna (pełny miks, nie izolowany wokal) |

**Decyzja (§15):** Audio-to-Video i ruch ust pozostają funkcją **eksperymentalną** (niewymuszaną w teledyskach fabularnych). Dźwięk modelu nie jest dołączany do klipów produkcyjnych i nigdy nie zastępuje oryginalnej ścieżki muzycznej.

---

## 8. GUI – zakładka „Wideo” (§11)

`scripts/run_video_gui_checks.py` (offscreen Qt z `QT_QPA_FONTDIR=C:\Windows\Fonts`, utwór CC BY **Rxbyn — „Bad Side”**, rzeczywisty worker + ComfyUI `ltx25_int8`): **12/12 PASS** (`reports/p5_evidence/gui/gui_video_checks.json`).

Sprawdzono: 4 podzakładki (`Modele`, `Klipy`, `Kolejka`, `Storyboard wideo`), tabelę 9 generatorów z wczytanymi wynikami benchmarków, 5 unikalnych klipów z miniaturami P4, rzeczywiste wygenerowanie klipu AI `CLIP_002` z GUI (56,0 s, 46 zdarzeń postępu, podgląd live, telemetria GPU/VRAM/RAM/temp/W/Wh, zwolnienie VRAM `0,001/0,044 s`), krok klatka po klatce, ręczną akceptację i blokadę, ochronę zablokowanego klipu przed wymuszoną regeneracją (`skipped=True`), 11 ujęć w Storyboardzie wideo, dokładne przewinięcie audio (`6,21 vs 6,21 s`), rzeczywiste odtwarzanie Storyboardu wideo z oryginalną muzyką (4 przejścia między klipami z wideo a planszą „Wideo niegotowe”) oraz czyste zamknięcie bez osieroconych procesów.

Zrzuty ekranu (utwór CC BY):
- `reports/p5_evidence/gui/gui_video_models.png`
- `reports/p5_evidence/gui/gui_video_clips.png`
- `reports/p5_evidence/gui/gui_video_queue.png`
- `reports/p5_evidence/gui/gui_video_storyboard.png`
- `reports/p5_evidence/gui/gui_video_storyboard_player.png`

---

## 9. Testy regresji (§16)

| Test | Wynik | Dowód |
|---|---|---|
| P1 testy techniczne (`run_technical_checks.py`) | **PASS** (20,4 s) | `reports/TECHNICAL_CHECKS.json` |
| P2 testy jednostkowe (`.venv310` i `environments\lyrics`) | **37/37 PASS** i **37/37 PASS** | `p5_evidence/regression/` |
| P3 testy jednostkowe Reżysera (`test_director_units.py`) | **34/34 PASS** | jw. |
| P4 testy jednostkowe (`test_p4_units.py`, `comfyui` i `.venv310`) | **94/94 PASS** i **92/92 PASS** | jw. |
| P5 testy jednostkowe (`test_p5_units.py`, `comfyui` i `.venv310`) | **8/8 PASS** i **8/8 PASS** | `p5_evidence/p5_units_*.json` |
| Przełączanie **Qwen → Obrazy P4 → Wideo P5** (wyłączność VRAM) | **PASS**: Qwen `7,06 GiB` → zwolnienie → Z-Image `12,21 GiB` (**0 nakładania**) → powrót `0,73 GiB` → LTX-2.5 `13,48 GiB` (**0 nakładania**) → powrót `0,72 GiB` (`free=0,001 s`) | `p5_evidence/regression/p5_runtime_regressions.json` |
| Anulowanie podczas **denoisingu** i podczas **VAE decode** | **PASS**: przerwanie w **0,02 s** (denoising) i **0,02 s** (VAE decode) | jw. |
| Wznowienie przerwanej kolejki | **PASS**: anulowanie po klipie 1 (`exit=2`), wznowienie (`exit=0`) nie powtarza `CLIP_002` (`[1→2→2]`) i dogenerowuje `CLIP_003` (`[0→0→1]`) | jw. |
| Ochrona zablokowanych klipów | **PASS** (testy jednostkowe + GUI) | `p5_evidence/gui/gui_video_checks.json` |
| Niezmienność środowisk Python i ComfyUI | **PASS**: `.venv310`, `environments\lyrics`, `environments\comfyui` (`pip freeze` 100% identyczne) i `engines\ComfyUI` (`e99239b`) bez zmian | `p5_evidence/regression/freeze_*_{start,end}.txt` |

---

## 10. Monitorowanie zapisów na C: i miejsce na dyskach (§0, §17)

Wszystkie etapy (pobieranie modeli A+B i C, benchmarki, testy trybów/attention/offloadingu, 10-scenowy test ruchu, ACE-Step + A2V, testy GUI i regresji) wykonano pod monitorem `scripts/monitor_c_writes.py` (**10 przebiegów**, 0 przepełnień bufora, podsumowanie: `reports/p5_evidence/monitor_c_summary.json`):

- **Strażnik zapisu Pythona (`logs/write_guard.log`): 0 naruszeń** w dniu realizacji P5.
- **0 plików projektowych VClipMk utworzonych na C:** (`%USERPROFILE%\.cache` i `%LOCALAPPDATA%\Temp` bez zmian z VClipMk).
- Zdarzenia spoza szumu bazowego na C: pochodziły wyłącznie od procesów niezależnych: aktualizacja pakietu Microsoft Store `OpenAI.CodexPrimaryRuntime` (42 zdarzenia `suspect`), globalna aplikacja Ollama użytkownika (`%USERPROFILE%\.ollama\cache\model-recommendations.json` — nietykana przez VClipMk), cache shaderów sterownika NVIDIA przy rysowaniu okna Qt (`%LOCALAPPDATA%\NVIDIA`, znany z P3.0), Tailscale, GoogleUpdater oraz IDE Antigravity (`%USERPROFILE%\.gemini\antigravity`).

### Wolne miejsce na dyskach C: i J:

| Moment | C: wolne [B] | C: wolne [GB] | J: wolne [B] | J: wolne [GB] |
|---|---:|---:|---:|---:|
| Przed P5 (2026-12-07 08:39, `disk_before.json`) | 17 489 190 912 | 17,49 | 520 307 195 904 | 520,31 |
| Po P5 (2026-12-07 13:10, `disk_after.json`) | 14 556 598 272 | 14,56¹ | 404 176 474 112 | **404,18** |

¹ Spadek wolnego miejsca na C: o ~2,93 GB wynika z aktualizacji w tle aplikacji WindowsApps (`OpenAI.CodexPrimaryRuntime`) oraz aktywności systemu/przeglądarki — nie z zapisów VClipMk (0 wpisów w strażniku zapisu, brak nowych plików VClipMk w `.cache`/`Temp`, plik wymiany `pagefile.sys` leży na `I:`).
Na **J:** przybyło **116,13 GB** danych (115,26 GB unikalnych modeli wideo A+B+C + wygenerowane klipy i dowody), pozostawiając **404,18 GB** wolnego miejsca (>4× wymagana rezerwa 100 GB).

---

## 11. Rekomendacja modeli (§17)

1. **Rekomendowany model domyślny (Standard i Podgląd):** **`ltx25_int8` — LTX-2.5 22B Distilled (INT8 ConvRot + Gemma4-12B INT8 + ConvVAE BF16, two-stage x2, `--reserve-vram 3.0`)**.
   - 720p 5 s @ 24 FPS w **~44–47 s** (~7,3 kJ), 720p 3 s w **~34–35 s**, 480p 2 s single-stage w **25 s**.
   - Najlepsza spójność tożsamości (SFace) i stabilność dynamicznej kamery w 10-scenowym teście ruchu, pełne zachowanie stylów ilustracyjnych/akwarelowych, natywne 24 FPS, 6× szybciej i 11× mniej energii niż Wan 2.2 5B.
2. **Rekomendowany model jakościowy (Jakość):** **`ltx25_int8_diffvae` — LTX-2.5 22B Distilled (INT8 ConvRot + DiffVAE BF16, two-stage x2, `--reserve-vram 3.0`)** (~57 s / 720p 5 s, ostrzejsze detale mikrostruktur), z opcjonalnym **`wan22_i2v_14b_lightx2v`** (4 kroki, 280 s / 720p 5 s @ 16 FPS) do pojedynczych ujęć wymagających złożonych gestów dłoni.
3. **Szybki podgląd alternatywny:** `wan22_ti2v_5b_fast` (480p 2 s w **13,3 s**, kosztem lekkiego przesunięcia kontrastu).

---

## 12. Ograniczenia i niewykonane testy

- **GGUF Q4/Q5 dla Modelu C (Wan 2.2 A14B):** nie instalowano — wymagałoby niestandardowych węzłów GGUF (`ComfyUI-GGUF`), podczas gdy oficjalne wagi FP8 high+low + LightX2V działają na czystym ComfyUI bez custom nodes.
- **Pełny 20-krokowy 720p 5 s dla Wan 2.2 A14B (`wan14b_fp8_720p_5s`):** przerwano po ukończeniu 10/10 kroków high-noise (19m00s) i 2/10 kroków low-noise (~35 min/klip) — czas 45× dłuższy od LTX-2.5 wyklucza ten wariant z użycia produkcyjnego na 16 GB VRAM.
- **Automatyczna kontrola jakości (VideoQC):** trafnie wyłapuje zamrożone klipy, gwałtowne cięcia, dryf koloru i spadek SFace, ale **nie rozróżnia zamierzonego wygaszenia do czerni od błędu** (np. `CLIP_017` ACE-Step) i nie ocenia artyzmu ruchu — ręczny przegląd i akceptacja człowieka pozostają obowiązkowe.
- **Audio-to-Video (§15):** przetestowano na pełnym miksie ACE-Step; bez izolowanej ścieżki wokalu (Demucs) lip-sync ma charakter eksperymentalny i przybliżony.
- **Finalny montaż P6:** w P5 zaimplementowano wyłącznie podgląd Storyboardu wideo zsynchronizowany z muzyką; składanie finalnego pliku MP4 z przejściami, napisami `text_overlay` i remuksem audio należy do etapu P6.
- **Monitorowanie C:**: oparte na `ReadDirectoryChangesW` i oknie bazowym (bez uprawnień administratora dla ETW/Procmon); w połączeniu ze strażnikiem zapisu Pythona daje pełną weryfikację kodu VClipMk.
