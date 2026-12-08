"""P7: final production postprocessing (AI upscaling, AI frame interpolation, final encode).

Layout:
  geometry.py  exact, never-stretching crop/letterbox geometry for AI upscalers
  retime.py    derives a target-FPS / target-resolution plan from the P6 ``final_editing_plan.json``
               and per-shot frame-position jobs (interpolation only *inside* a shot)
  worker.py    GPU worker (runs in environments\\comfyui): NVIDIA RTX VSR / VFG, Real-ESRGAN, RIFE/FILM
  engine.py    driver: cache, worker process, cancel/resume, final render through the P6 renderer
  profiles.py  editable final production profiles (Szybki, Standard, Wysoka jakość, Maksymalny, Własny)
"""
