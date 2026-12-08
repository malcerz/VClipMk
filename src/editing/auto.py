"""One-click „Utwórz teledysk automatycznie” 9-step pipeline (P6 §13).

Exact 9-step order (§13):
  1. Validate project inputs (P1–P5 + audio).
  2. Check accepted clips (block final export if missing/unaccepted unless explicit draft mode).
  3. Quality analysis & intelligent segment selection for active clip ranges.
  4. Recompute rhythmic edit (respecting mode, intensity, and locked shots).
  5. Prepare & validate transitions (0 timeline shortening).
  6. Apply non-destructive color settings (optional; preserves Visual Bible scene palettes).
  7. Build subtitles & existing ``text_overlay`` events.
  8. Export MP4 / MKV via FFmpeg (NVENC RTX 5070 Ti + CPU fallback).
  9. Verify final file (ffprobe duration, audio/video sync, non-truncation).
"""
from pathlib import Path

from src import paths
from src.editing import color as COL
from src.editing import planner as PLAN
from src.editing import renderer as REND
from src.editing import selector as SEL
from src.editing import store as STORE
from src.editing import subtitles as SUB
from src.editing import timeline as TL
from src.editing import transitions as TR
from src.editing import validation as VAL


def prepare_plan(
    project_dir: str | Path,
    version: str | None = None,
    mode: str = "script",
    intensity: float = 0.5,
    width: int = 1280,
    height: int = 720,
    fps=24,
    fit_mode: str = "crop",
    audio_mode: str = "auto",
    normalize_audio: bool = False,
    enable_transitions: bool = False,
    transition_type: str = "crossfade",
    transition_frames: int = 12,
    fade_in_frames: int = 0,
    fade_out_frames: int = 0,
    enable_color_harmonize: bool = False,
    subtitles_enabled: bool = True,
    show_lyrics: bool = False,
    allow_draft: bool = False,
    allow_missing_placeholder: bool = False,
    existing_plan: dict | None = None,
    on_stage=None,
) -> dict:
    """Steps 1–7 of the automatic workflow (validation, selection, edit, transitions, colour, subtitles) and
    save ``final_editing_plan.json``. Shared by P6 export and the P7 production pipeline (no rendering here)."""
    def _stage(step_no: int, title_pl: str, detail: dict | None = None):
        if on_stage:
            on_stage({"step": step_no, "total_steps": 9, "title_pl": title_pl, "detail": detail or {}})

    pdir = Path(project_dir)
    t_fps = TL.parse_rational(fps)

    # Step 1: Validate inputs
    _stage(1, "Walidacja danych wejściowych projektu (P1–P5)…")
    bundle = VAL.load_project_bundle(pdir, version=version, probe_clips=True)

    # Step 4 (initial plan) / Step 2: Check accepted clips
    _stage(2, "Sprawdzanie zaakceptowanych klipów i integralności plików…")
    base_shots = existing_plan.get("shots") if existing_plan else None
    val_report = VAL.validate_sources(
        bundle, shots=base_shots, fps=t_fps,
        allow_draft=allow_draft,
        allow_missing_placeholder=allow_missing_placeholder,
    )
    if not val_report["ready_to_export"]:
        return {
            "status": "blocked",
            "blocked_step": 2,
            "message_pl": (
                "Eksport zablokowany: wykryto brakujące, uszkodzone lub niezaakceptowane klipy. "
                "Zaakceptuj klipy w zakładce Wideo (P5) lub włącz jawnie eksport roboczy."
            ),
            "validation": val_report,
        }

    # Step 4: Recompute rhythmic edit (before Step 3 segment selection so we know exact shot durations)
    _stage(3, "Kontrola jakości używanych fragmentów i wybór najlepszych zakresów klipów…")
    _stage(4, f"Przeliczanie montażu ({PLAN.EDIT_MODES.get(mode, mode)}, intensywność {intensity:.2f})…")
    plan = PLAN.build_editing_plan(
        bundle, mode=mode, intensity=intensity, target_fps=t_fps,
        existing_shots=base_shots,
    )
    from src.production import formats as FMT
    width, height = FMT.orient_to_project(width, height, pdir)  # 1.0.1: project format (16:9 / 9:16)
    plan["video"]["width"] = int(width)
    plan["video"]["height"] = int(height)
    plan["video"]["fit_mode"] = fit_mode
    plan["audio"]["mode"] = audio_mode
    plan["audio"]["normalize"] = bool(normalize_audio)
    plan["subtitles"]["enabled"] = bool(subtitles_enabled)
    plan["subtitles"]["show_lyrics"] = bool(show_lyrics)

    # Intelligent clip fragment selection (Step 3)
    selected_shots, sel_report = SEL.select_segments_for_shots(
        plan["shots"], bundle, target_fps=t_fps, preserve_locked=True
    )
    plan["shots"] = selected_shots

    # Step 5: Prepare & validate transitions
    _stage(5, "Przygotowanie i walidacja przejść (bez skracania osi czasu)…")
    if enable_transitions or fade_in_frames > 0 or fade_out_frames > 0:
        plan["shots"] = TR.apply_script_transitions(
            plan["shots"], scenes=plan.get("scenes"),
            crossfade_on_scene_change=enable_transitions,
            fade_in_frames=fade_in_frames,
            fade_out_frames=fade_out_frames,
            scene_transition_type=transition_type,
            scene_transition_frames=transition_frames,
        )
    plan["shots"], tr_issues = TR.validate_and_resolve_transitions(
        plan["shots"], bundle.clip_probes, target_fps=t_fps, auto_clamp=True
    )
    plan["transition_issues"] = tr_issues

    # Step 6: Optional non-destructive color correction (preserving Visual Bible scene palettes)
    _stage(6, "Konfiguracja korekcji kolorystycznej (nieniszcząca)…")
    if enable_color_harmonize:
        plan["color_grading"]["enabled"] = True
        plan["color_grading"]["auto_harmonize"] = True
        adjs = COL.compute_scene_harmonization(plan["shots"], sel_report["per_clip"])
        for sh in plan["shots"]:
            if sh["id"] in adjs:
                c = dict(sh.get("color") or {})
                c["brightness"] = adjs[sh["id"]]["brightness"]
                sh["color"] = c

    # Step 7: Subtitles & text_overlay
    _stage(7, "Przygotowanie napisów i text_overlay…")
    sub_events = SUB.build_subtitle_events(plan, lyrics_alignment=bundle.lyrics_alignment)
    plan["subtitles"]["resolved_events_count"] = len(sub_events)

    # Save final_editing_plan.json into project/editing/
    st = STORE.EditingStore(pdir)
    plan_path = st.save(plan)

    return {"status": "ready", "plan": plan, "plan_path": str(plan_path), "bundle": bundle,
            "validation": val_report, "selection_report": sel_report}


def auto_create_music_video(
    project_dir: str | Path,
    output_path: str | Path,
    version: str | None = None,
    mode: str = "script",
    intensity: float = 0.5,
    codec: str = "h264",
    prefer_hw: bool = True,
    quality: str = "standard",
    width: int = 1280,
    height: int = 720,
    fps=24,
    fit_mode: str = "crop",
    audio_mode: str = "auto",
    normalize_audio: bool = False,
    enable_transitions: bool = False,
    transition_type: str = "crossfade",
    transition_frames: int = 12,
    fade_in_frames: int = 0,
    fade_out_frames: int = 0,
    enable_color_harmonize: bool = False,
    subtitles_enabled: bool = True,
    show_lyrics: bool = False,
    range_seconds: tuple[float, float] | None = None,
    allow_draft: bool = False,
    allow_missing_placeholder: bool = False,
    existing_plan: dict | None = None,
    on_stage=None,
    on_progress=None,
    cancel_check=None,
) -> dict:
    """Execute the complete 9-step automatic music video editing workflow."""
    prep = prepare_plan(
        project_dir, version=version, mode=mode, intensity=intensity, width=width, height=height, fps=fps,
        fit_mode=fit_mode, audio_mode=audio_mode, normalize_audio=normalize_audio,
        enable_transitions=enable_transitions, transition_type=transition_type, transition_frames=transition_frames,
        fade_in_frames=fade_in_frames, fade_out_frames=fade_out_frames, enable_color_harmonize=enable_color_harmonize,
        subtitles_enabled=subtitles_enabled, show_lyrics=show_lyrics, allow_draft=allow_draft,
        allow_missing_placeholder=allow_missing_placeholder, existing_plan=existing_plan, on_stage=on_stage,
    )
    if prep["status"] == "blocked":
        return prep
    plan, bundle, plan_path = prep["plan"], prep["bundle"], prep["plan_path"]
    val_report, sel_report = prep["validation"], prep["selection_report"]
    t_fps = TL.parse_rational(fps)

    def _stage(step_no: int, title_pl: str, detail: dict | None = None):
        if on_stage:
            on_stage({"step": step_no, "total_steps": 9, "title_pl": title_pl, "detail": detail or {}})

    # Step 8: Export MP4 / MKV
    _stage(8, f"Renderowanie teledysku ({Path(output_path).name})…")
    render_res = REND.render_video(
        plan, bundle, output_path=output_path,
        codec=codec, prefer_hw=prefer_hw, quality=quality,
        width=width, height=height, fps=t_fps, fit_mode=fit_mode,
        audio_mode=audio_mode, normalize_audio=normalize_audio,
        range_seconds=range_seconds,
        allow_missing_placeholder=allow_missing_placeholder,
        on_progress=on_progress, cancel_check=cancel_check,
    )

    if render_res.get("cancelled"):
        return {
            "status": "cancelled",
            "plan_path": str(plan_path),
            "validation": val_report,
            "selection_report": sel_report,
            "render": render_res,
        }

    # Step 9: Verification of final file
    _stage(9, "Weryfikacja pliku końcowego (ffprobe, synchronizacja audio/wideo)…")
    sync = render_res.get("sync_verification") or {}
    return {
        "status": "completed" if sync.get("pass") else "completed_with_warnings",
        "draft_export": bool(allow_draft and not val_report["can_export_final"]),
        "plan_path": str(plan_path),
        "plan": plan,
        "validation": val_report,
        "selection_report": sel_report,
        "render": render_res,
    }
