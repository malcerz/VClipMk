# Raport VClipMk 1.0.12 — HOTFIX `vocal_timeline`

Data: 2026-12-10  
Zakres: naprawa `NameError: name 'demucs_info' is not defined` blokującego etap Scenariusz w 1.0.11, zabezpieczenie zgodności starszego cache `vocal_timeline.json`, zachowanie aktywności wokalnej przy niepewnej płci głosu oraz poprawa obsługi wyjątków w `src/director/context.py`.

## 1. Wprowadzone poprawki

- **`src/lyrics/vocal_timeline.py`**:
  - Naprawiono odwołanie `demucs_info` → `demucs` w `build_vocal_timeline()` (`voc_y = demucs.get("samples") ...`, `voc_sr = int(demucs.get("sr", 16000)) ...`) bez zbędnej modyfikacji `_analyze_vocals_wav()`.
  - Dodano rolę `"singing"` (`Śpiew (płeć głosu nieokreślona)`) w `VOCAL_ROLES` / `VOCAL_ROLE_PL` — brak pewności płci głosu nie nadpisuje już `vocal_role` na `"uncertain"` i nigdy nie powoduje utraty informacji o aktywności wokalnej.
  - Dodano `ensure_schema_fields()` wywoływane w `load_or_build()` — starsze pliki `vocal_timeline.json` otrzymują brakujące pola (`vocal_role`, `vocal_role_pl`, `voice_gender`, `median_f0_hz`, `summary.voice_summary`) bez utraty `manual_overrides` ani flag `manual`.
- **`src/director/context.py`**:
  - Zawężono `except` wokół `VT.load_or_build()` wyłącznie do `(OSError, ValueError, json.JSONDecodeError)` — błędy programistyczne (`NameError`, `TypeError`, `AttributeError` itp.) nie są maskowane ani ponawiane identycznym wywołaniem.

## 2. Wyniki weryfikacji

- **Analiza statyczna** (symtable/AST wszystkich 12 modułów zmienionych w 1.0.11 oraz `src/director/context.py`): **0** niezdefiniowanych zmiennych.
- **Testy jednostkowe i regresyjne** (`tests/test_1_0_10_silent_logging_export.py`, `tests/test_1_0_11_musetalk_lipsync.py`, `tests/test_1_0_12_hotfix_vocal_timeline.py`): **17/17 PASS**, w tym:
  - rzeczywiste `build_vocal_timeline` z cache Demucs (wokal żeński i męski) oraz bez `vocals.wav`;
  - utwór instrumentalny;
  - niepewna płeć głosu przy włączonym i wyłączonym Lip-Sync;
  - zgodność starszego `vocal_timeline.json` z zachowaniem `manual_overrides`;
  - brak maskowania `NameError` w `director/context.py`.
- **Rzeczywisty etap Scenariusz (kopia projektu, cache P1/P2, bez powtarzania analizy i bez generowania storyboardu/filmów)**: **PASS** w `27.17 s` (`Scenariusz gotowy do akceptacji`, 153 regiony w `vocal_timeline.json`, `dominant_gender='female'`, `median_f0_hz=328.2 Hz`, `singing_seconds=78.1 s`).
- Izolacja zapisu na `J:\VClipMk\`: zachowana, oryginalny projekt nienaruszony.
