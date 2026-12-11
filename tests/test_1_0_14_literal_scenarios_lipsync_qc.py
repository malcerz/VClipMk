"""Unit tests for VClipMk 1.0.14 — 3 literalism levels, shot audit/chronology, Lip-Sync interpolation & QC."""
from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

import src  # noqa: F401
from src import paths
from src.director import literalism as LIT
from src.director import stages as ST
from src.director import validate as V
from src.lipsync import qc as LS_QC


def _sample_ctx(has_text: bool = True) -> dict:
    return {
        "duration": 24.0,
        "facts": {"bpm": 96.0, "meter": "4/4", "mood_en": "melancholic", "genre_en": "ballad"},
        "lyrics": {"has_text": has_text, "text_sha256": "x" * 64, "tiers": {"anchor": 4, "approximate": 0, "meaning_only": 0}},
        "stanzas": [{"id": "ST1", "line_ids": ["L01", "L02"]}, {"id": "ST2", "line_ids": ["L03", "L04"]}],
        "segments": [
            {"id": "S01", "start": 0.0, "end": 12.0, "type": "verse", "energy": 0.5, "trend": "steady", "vocals": True},
            {"id": "S02", "start": 12.0, "end": 24.0, "type": "verse", "energy": 0.6, "trend": "rising", "vocals": True},
        ],
        "lines": [
            {"id": "L01", "start": 1.0, "end": 5.0, "text": "Czasem myślę o tobie", "tier": "anchor", "segment_ids": ["S01"]},
            {"id": "L02", "start": 5.5, "end": 10.5, "text": "Czasem piszę do ciebie", "tier": "anchor", "segment_ids": ["S01"]},
            {"id": "L03", "start": 12.5, "end": 17.0, "text": "Głupie listy, w nich miłość i uśmiech", "tier": "anchor", "segment_ids": ["S02"]},
            {"id": "L04", "start": 17.5, "end": 22.5, "text": "Potem w piecu je chowam", "tier": "anchor", "segment_ids": ["S02"]},
        ] if has_text else [],
    }


class TestLiteralScenariosAndLipSyncQC1014(unittest.TestCase):
    def test_three_concepts_literalism_modes_and_instrumental_fallback(self):
        class FakeLLM:
            def __init__(self):
                self.prompts = []

            def json(self, stage, messages, schema, **kw):
                self.prompts.append(messages[-1]["content"])
                return {
                    "concepts": [
                        {
                            "id": "C1", "title_pl": "Pisanie listów i piec", "video_type": "narrative",
                            "aesthetic": "photorealistic",
                            "description_pl": "Bohater pisze listy przy stole i wrzuca je kolejno do rozpalonego pieca.",
                            "message_pl": "Dosłowne ukazanie ukrywanego uczucia z tekstu piosenki.",
                            "lyrics_presentation_pl": "subtelne napisy na marginesie kadru",
                            "aesthetic_pl": "naturalne ciepłe światło pokoju",
                            "ending_pl": "ostatni list dopala się w żarze pieca",
                            "era_pl": "współczesność",
                            "main_characters_pl": ["Podmiot liryczny"],
                            "key_locations_pl": ["Pokój z drewnianym stołem i piecem"],
                            "generation_difficulty": "low", "difficulty_reason_pl": "jedna postać i stałe wnętrze",
                            "literalism_mode": "literal", "target_literal_pct": 100,
                        },
                        {
                            "id": "C2", "title_pl": "Listy i dawne wspomnienia", "video_type": "mixed",
                            "aesthetic": "cinematic",
                            "description_pl": "Pół fabuły pokazuje pisanie i spalenie listu, a połowa retrospekcje spacerów.",
                            "message_pl": "Zderzenie obecnej samotności ze wspomnieniem bliskości.",
                            "lyrics_presentation_pl": "napisy tylko przy refrenie",
                            "aesthetic_pl": "filmowa z ciepłym wspomnieniem i chłodną teraźniejszością",
                            "ending_pl": "bohater wychodzi na pusty peron o świcie",
                            "era_pl": "współczesność",
                            "main_characters_pl": ["Piszący", "Bliska osoba"],
                            "key_locations_pl": ["Mieszkanie", "Jesienna aleja"],
                            "generation_difficulty": "medium", "difficulty_reason_pl": "dwie lokalizacje",
                            "literalism_mode": "mixed", "target_literal_pct": 50,
                        },
                        {
                            "id": "C3", "title_pl": "Popiół i zegary", "video_type": "symbolic",
                            "aesthetic": "surrealism",
                            "description_pl": "Metafora czasu: zamykane szuflady zamieniają się w stado białych ptaków nad wodą.",
                            "message_pl": "Artystyczna wizja przemijających wyznań i ciszy.",
                            "lyrics_presentation_pl": "minimalistyczne frazy",
                            "aesthetic_pl": "poetycki surrealizm nadbrzeżny",
                            "ending_pl": "puste lustro odbija niebo po zmierzchu",
                            "era_pl": "ponadczasowość",
                            "main_characters_pl": ["Wędrowiec"],
                            "key_locations_pl": ["Zatopiona sala lustrzana"],
                            "generation_difficulty": "medium", "difficulty_reason_pl": "efekty symboliczne",
                            "literalism_mode": "artistic", "target_literal_pct": 20,
                        },
                    ]
                }

        ctx = _sample_ctx(has_text=True)
        interp = {"data": {"main_theme_pl": "T", "message_pl": "M", "narrator_pl": "N", "conflict_pl": "C",
                           "narrative_development_pl": "D", "emotions": [], "symbols": [], "ending_interpretations_pl": [],
                           "text_facts": [{"statement_pl": "pisze listy i chowa w piecu", "line_ids": ["L02", "L04"]}]}}
        llm = FakeLLM()
        res = ST.concepts(llm, ctx, {"video_type": "auto", "aesthetic": "auto"}, interp)
        cs = res["concepts"]
        self.assertEqual([c["literalism_mode"] for c in cs], ["literal", "mixed", "artistic"])
        self.assertEqual([c["target_literal_pct"] for c in cs], [100, 50, 20])
        self.assertIn("DOSŁOWNY (100%)", llm.prompts[0])
        self.assertIn("Czasem piszę do ciebie", llm.prompts[0])
        self.assertEqual(res["validation"]["errors"], [])

        # Instrumental track preserves classic mode (literalism disabled)
        ctx_inst = _sample_ctx(has_text=False)
        spec_inst = LIT.concept_spec(cs[0], ctx_inst)
        self.assertFalse(spec_inst["enabled"])

    def test_enrich_and_audit_rejects_faked_literal_and_chronology_mismatch(self):
        ctx = _sample_ctx(has_text=True)
        concept = {"id": "C2", "literalism_mode": "mixed", "target_literal_pct": 50}
        story = {
            "scenes": [
                {"id": "SC01", "line_ids": ["L01", "L02"]},
                {"id": "SC02", "line_ids": ["L03", "L04"]},
            ]
        }
        montage = {
            "fps": 24,
            "shots": [
                # SH_001 (1..5s): erroneously claims L04 (17.5s burning stove!) in verse 1 -> chronology warning + downgrade
                {"id": "SH_001", "scene_id": "SC01", "clip_id": "CLIP_001", "start": 1.0, "end": 5.0, "shot_kind": "narrative"},
                # SH_002 (5.5..10.5s): authentic literal shot writing letter at table
                {"id": "SH_002", "scene_id": "SC01", "clip_id": "CLIP_002", "start": 5.5, "end": 10.5, "shot_kind": "narrative"},
                # SH_003 (12..16s): band performance Lip-Sync shot -> must NOT count into literalism stats!
                {"id": "SH_003", "scene_id": "SC02", "clip_id": "PERF_001", "start": 12.0, "end": 16.0, "shot_kind": "performance_studio", "lipsync_required": True},
                # SH_004 (17.5..22.5s): authentic literal shot throwing letter into stove
                {"id": "SH_004", "scene_id": "SC02", "clip_id": "CLIP_003", "start": 17.5, "end": 22.5, "shot_kind": "narrative"},
            ],
            "clips": [
                {"id": "CLIP_001", "scene_id": "SC01", "shot_kind": "narrative"},
                {"id": "CLIP_002", "scene_id": "SC01", "shot_kind": "narrative"},
                {"id": "PERF_001", "scene_id": "SC02", "shot_kind": "performance_studio", "lipsync_required": True},
                {"id": "CLIP_003", "scene_id": "SC02", "shot_kind": "narrative"},
            ],
        }
        shot_plan = {
            "scenes": {
                "SC01": {
                    "clips": [
                        {
                            "clip_id": "CLIP_001",
                            "moment_pl": "Metafora samotności",
                            "interpretation_type": "literal",
                            "lyric_line_ids": ["L04"],  # out of window (17.5s) in 1..5s shot!
                            "visual_description": "Abstrakcyjny obraz płonącego pieca w oddali",
                            "interpretation_reason": "symbolizuje ukryty żar uczuć",
                        },
                        {
                            "clip_id": "CLIP_002",
                            "moment_pl": "Pisanie listu",
                            "interpretation_type": "literal",
                            "lyric_line_ids": ["L02"],
                            "visual_description": "Bohater pisze list piórem na papierze przy stole",
                            "interpretation_reason": "Bezpośrednia realizacja wersu 'Czasem piszę do ciebie'",
                        },
                    ]
                },
                "SC02": {
                    "clips": [
                        {
                            "clip_id": "CLIP_003",
                            "moment_pl": "Spalenie listu w piecu",
                            "interpretation_type": "literal",
                            "lyric_line_ids": ["L04"],
                            "visual_description": "Bohater wrzuca list miłosny do pieca i zamyka drzwiczki",
                            "interpretation_reason": "Bezpośrednia realizacja 'Potem w piecu je chowam'",
                        }
                    ]
                },
            }
        }
        rep, chron_w = LIT.enrich_and_audit(ctx, concept, story, montage, shot_plan)
        self.assertEqual(rep["narrative_shots_total"], 3)
        self.assertEqual(rep["literal_shots"], 2)       # SH_002 + SH_004
        self.assertEqual(rep["interpretive_shots"], 1)  # SH_001 downgraded!
        self.assertEqual(rep["adjusted_from_literal"], 1)
        self.assertAlmostEqual(rep["achieved_literal_pct"], 66.7, places=1)
        self.assertTrue(len(chron_w) >= 1)

        # Every narrative shot has all 7 required metadata fields; PERF_001 is untouched
        for sh in montage["shots"]:
            if sh["shot_kind"] == "narrative":
                for k in ("interpretation_type", "lyric_line_ids", "lyric_excerpt", "lyric_start",
                          "lyric_end", "visual_description", "interpretation_reason"):
                    self.assertIn(k, sh)
            else:
                self.assertNotIn("literalism", sh)

    def test_lipsync_bounded_interpolation_and_extended_qc(self):
        # Short gap <= 6 frames with high IoU should interpolate; long gap (>6) or multi-face gap must NOT!
        bboxes = [
            (100, 100, 220, 240),
            None,
            None,
            (104, 102, 224, 242),  # gap=2, high IoU -> interpolated!
            None, None, None, None, None, None, None,  # gap=7 (>6) -> NOT interpolated!
            (106, 102, 226, 242),
            None,  # gap=1 BUT multi_face=True inside gap -> NOT interpolated!
            (108, 104, 228, 244),
        ]
        multi = [False] * len(bboxes)
        multi[12] = True
        out, interp_idx = LS_QC.interpolate_short_gaps(bboxes, multi, max_gap=6)
        self.assertEqual(interp_idx, [1, 2])
        self.assertIsNotNone(out[1])
        self.assertIsNotNone(out[2])
        for k in range(4, 11):
            self.assertIsNone(out[k])
        self.assertIsNone(out[12])

        qc = LS_QC.evaluate_lipsync_qc(
            total_frames=14,
            detected_frames=7,
            bboxes=out,
            multi_face_frames=1,
            identity_scores=[0.9] * 7,
            after_identity_scores=[0.85] * 4,
            seam_deltas=[2.0] * 7,
            mouth_motion_active=[5.0, 6.0, 5.5],
            mouth_motion_silent=[0.2, 0.3],
            video_duration_s=1.0,
            audio_duration_s=1.0,
            interpolated_frames=len(interp_idx),
            source_frame_range=[0, 4],
            frame_rms=[0.1, 0.2, 0.3, 0.4] + [0.05] * 10,
            mouth_open_energy=[0.05, 0.12, 0.25, 0.35] + [0.02] * 10,
            fps=24.0,
        )
        self.assertEqual(qc["used_detection_rate"], 1.0)
        self.assertEqual(qc["used_missed_frames"], 0)
        self.assertEqual(qc["interpolated_frames"], 2)
        self.assertEqual(qc["snap_transitions"], 0)
        self.assertGreater(qc["mouth_audio_corr_0ms"], 0.8)


if __name__ == "__main__":
    unittest.main()
