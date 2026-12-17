"""VClipMk 1.0.10: Error classification and user-friendly Polish messages.

Distinguishes:
- vram (out of VRAM)
- vsr_params (NVIDIA RTX VSR / scaling parameter incompatibility -> offers export without AI scaling)
- missing_model (missing model file / SDK package)
- worker_start (worker or generator server startup failure — without false positives on 'comfyui' venv paths!)
- decode (video/audio decoding failure)
- encode (FFmpeg / NVENC encoding failure)
- corrupt_file (corrupted or missing input file)
- disk_space (no space left on disk)
- ollama, clipbank, acceptance, unknown
"""
from __future__ import annotations

import re
from typing import Any


def _extract_detail(raw: str) -> str:
    """Pull a concise single-line reason from a potentially multi-line worker error."""
    lines = [ln.strip() for ln in str(raw or "").splitlines() if ln.strip()]
    if not lines:
        return "Nieznany błąd."
    for ln in reversed(lines):
        if "[VSR_PARAM_ERROR]" in ln:
            return ln.split("[VSR_PARAM_ERROR]", 1)[1].strip()
    for ln in reversed(lines):
        if any(k in ln for k in ("NvVFXError", "RuntimeError:", "ValueError:", "FileNotFoundError:", "OSError:", "MemoryError:")):
            return ln[:260]
    return lines[-1][:260]


def classify_error(exc_or_msg: Any) -> dict[str, Any]:
    raw = str(exc_or_msg or "")
    low = raw.lower()
    detail = _extract_detail(raw)

    # 1. Disk space
    if any(k in low for k in ("no space left on device", "enospc", "winerror 112", "brak miejsca na dysku",
                              "za mało wolnego miejsca", "disk full")):
        return {
            "category": "disk_space",
            "summary_pl": "Brak miejsca na dysku J:.",
            "hint_pl": "Zwolnij miejsce na dysku J: (możesz usunąć stare eksporty lub cache P7), a następnie ponów.",
            "offer_no_ai_export": False,
        }

    # 2. Out of VRAM
    if any(k in low for k in ("out of memory", "outofmemoryerror", "cublas_status_alloc_failed",
                              "cuda error: out of memory", "vram")) and ("memory" in low or "oom" in low or "brak vram" in low):
        return {
            "category": "vram",
            "summary_pl": "Brak wolnej pamięci VRAM na karcie graficznej.",
            "hint_pl": "Zamknij inne aplikacje korzystające z GPU lub wybierz niższy profil / wyłącz skalowanie AI i ponów.",
            "offer_no_ai_export": True,
        }

    # 3. NVIDIA RTX VSR / scaling parameter error
    if any(k in low for k in ("[vsr_param_error]", "nvvfxerror", "nvvfx_run", "code -7",
                              "invalid parameter value", "nie obsługuje skalowania", "współczynnik skalowania")):
        return {
            "category": "vsr_params",
            "summary_pl": f"Błąd parametrów skalowania NVIDIA RTX VSR: {detail}",
            "hint_pl": "Sprawdź rozdzielczość docelową lub użyj przycisku „Eksportuj bez skalowania AI”. Pełny traceback znajduje się w Logu.",
            "offer_no_ai_export": True,
        }

    # 4. Missing model / SDK package
    if (
        ("no module named" in low and any(k in low for k in ("nvvfx", "spandrel", "torch", "whisper", "demucs")))
        or any(k in low for k in ("model nie jest zainstalowany", "nie znaleziono modelu", "brak modelu", "model not found"))
        or (any(ext in low for ext in (".safetensors", ".pth", ".ckpt")) and any(k in low for k in ("no such file", "nie znaleziono", "cannot find", "missing")))
    ):
        return {
            "category": "missing_model",
            "summary_pl": f"Niedostępny model lub pakiet AI: {detail}",
            "hint_pl": "Sprawdź zakładkę Modele i upewnij się, że wymagany model znajduje się w J:\\VClipMk\\models.",
            "offer_no_ai_export": False,
        }

    # 5. Encoding failure (FFmpeg / NVENC)
    if any(k in low for k in ("hevc_nvenc", "h264_nvenc", "av1_nvenc", "ffmpeg (intermediate)",
                              "błąd kodowania", "nvenc", "error while opening encoder")):
        return {
            "category": "encode",
            "summary_pl": f"Błąd kodowania wideo (FFmpeg/NVENC): {detail}",
            "hint_pl": "Sprawdź kodek i ustawienia eksportu (np. spróbuj H.264 lub kodera CPU). Szczegóły polecenia FFmpeg są w Logu.",
            "offer_no_ai_export": False,
        }

    # 6. Decoding failure
    if any(k in low for k in ("invalid data found when processing input", "moov atom not found",
                              "brak klatek źródłowych", "nie udało się zdekodować", "brak strumienia wideo")):
        return {
            "category": "decode",
            "summary_pl": f"Błąd dekodowania materiału źródłowego: {detail}",
            "hint_pl": "Jeden z klipów źródłowych nie może zostać odczytany przez FFmpeg. Sprawdź szczegóły w Logu i podmień uszkodzony klip.",
            "offer_no_ai_export": False,
        }

    # 7. Corrupted or missing file
    if any(k in low for k in ("uszkodzony klip", "brak lub uszkodzony", "brak lub pusty plik",
                              "filenotfounderror", "brak pliku", "permissionerror")) and "comfyui" not in low:
        return {
            "category": "corrupt_file",
            "summary_pl": f"Brakujący lub uszkodzony plik projektu: {detail}",
            "hint_pl": "Sprawdź, czy wszystkie pliki audio i klipy wideo projektu nadal istnieją w J:\\VClipMk.",
            "offer_no_ai_export": False,
        }

    # 8. Ollama
    if "ollama" in low or "11435" in low or "11434" in low:
        return {
            "category": "ollama",
            "summary_pl": f"Błąd serwera modelu językowego Ollama: {detail}",
            "hint_pl": ("Model językowy nie odpowiada — sprawdź, czy aplikacja Ollama działa (wspólny serwer, domyślnie "
                        "127.0.0.1:11434) i czy wybrany model reżysera jest zainstalowany, potem ponów."),
            "offer_no_ai_export": False,
        }

    # 9. ClipBank / acceptance domain messages
    if "uzupełnij brakujące ujęcia" in low:
        return {
            "category": "clipbank",
            "summary_pl": detail,
            "hint_pl": ("Kliknij „Uzupełnij brakujące ujęcia” (Scenariusz → Bank klipów) albo dodaj referencje w Banku klipów "
                        "→ „Edytuj zespół”. Analiza muzyki, tekst, scenariusz i gotowe klatki zostaną zachowane."),
            "offer_no_ai_export": False,
        }
    if "akceptuj" in low or "zaakceptuj" in low:
        return {
            "category": "acceptance",
            "summary_pl": detail,
            "hint_pl": "Wróć do poprzedniego etapu i zaakceptuj jego wynik.",
            "offer_no_ai_export": False,
        }

    # 10. Generator server / worker startup (ONLY real server/startup errors — NEVER venv path 'environments\comfyui'!)
    is_comfy_server = (
        "8189" in low
        or "comfyui nie jest zainstalowany" in low
        or "comfyui zakończył się" in low
        or "comfyui nie odpowiedział" in low
        or "start comfyui" in low
    )
    if is_comfy_server:
        return {
            "category": "worker_start",
            "summary_pl": f"Nie udało się uruchomić serwera generatora ComfyUI: {detail}",
            "hint_pl": "Ponów uruchomienie; jeśli błąd wraca, sprawdź wolny VRAM i plik logs\\vclipmk.log.",
            "offer_no_ai_export": False,
        }

    if any(k in low for k in ("worker postprocessingu", "worker ace-step", "nie można uruchomić",
                              "winerror 2", "winerror 193")):
        return {
            "category": "worker_start",
            "summary_pl": f"Błąd procesu roboczego (workera): {detail}",
            "hint_pl": "Sprawdź szczegóły i pełny traceback w zakładce Log (lub menu Więcej → Otwórz Log…).",
            "offer_no_ai_export": False,
        }

    # Default
    short = re.sub(r"\s+", " ", detail).strip()
    return {
        "category": "unknown",
        "summary_pl": short or "Wystąpił nieoczekiwany błąd.",
        "hint_pl": "Spróbuj ponownie; pełny traceback i szczegóły znajdują się w Logu (menu Więcej → Otwórz Log…).",
        "offer_no_ai_export": False,
    }
