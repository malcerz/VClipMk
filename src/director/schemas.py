"""JSON Schemas of the staged LLM generation (P3). No schema contains a
time field: the LLM never produces timestamps — scenes are anchored to P1
segment IDs and P2 line IDs, exact times come from the deterministic planner."""

VIDEO_TYPES = ["narrative", "symbolic", "abstract", "performance", "animated", "documentary", "mixed"]
VIDEO_TYPES_PL = {"auto": "Automatyczny", "narrative": "Fabularny", "symbolic": "Symboliczny/metaforyczny",
                  "abstract": "Abstrakcyjny", "performance": "Koncertowy", "animated": "Animowany",
                  "documentary": "Dokumentalny", "mixed": "Mieszany"}
AESTHETICS = ["photorealistic", "cinematic", "black_and_white", "retro", "cyberpunk", "dystopia", "surrealism",
              "animation_2d", "animation_3d", "custom"]
AESTHETICS_PL = {"auto": "Automatyczna", "photorealistic": "Fotorealistyczna", "cinematic": "Filmowa",
                 "black_and_white": "Czarno-biała", "retro": "Retro", "cyberpunk": "Cyberpunk", "dystopia": "Dystopia",
                 "surrealism": "Surrealizm", "animation_2d": "Animacja 2D", "animation_3d": "Animacja 3D", "custom": "Własny opis"}
PACES = ["calm", "standard", "dynamic"]
DENSITY = ["low", "medium", "high"]
SHOT_TYPES = ["extreme_wide", "wide", "medium_wide", "medium", "medium_close", "close_up", "extreme_close_up",
              "insert", "over_shoulder", "pov", "aerial"]
CAMERA_MOVES = ["static", "pan_left", "pan_right", "tilt_up", "tilt_down", "dolly_in", "dolly_out", "truck_left",
                "truck_right", "crane_up", "crane_down", "handheld", "orbit", "zoom_in", "zoom_out", "tracking"]
DIFFICULTY = ["low", "medium", "high"]
LITERALISM_MODES = ["literal", "mixed", "artistic"]
INTERPRETATION_TYPES = ["literal", "interpretive"]
PRESENCE = ["physical", "shadow", "reflection", "photo", "drawing", "silhouette"]
MATERIAL = ["generated", "black_screen", "solid_color", "title_card"]

S = {"type": "string"}
SL = {"type": "array", "items": {"type": "string"}}


def obj(props, req=None):
    return {"type": "object", "properties": props, "required": req or list(props)}


INTERPRETATION = obj({
    "main_theme_pl": S, "message_pl": S, "literal_meaning_pl": S, "metaphorical_meaning_pl": S, "narrator_pl": S,
    "characters": {"type": "array", "items": obj({"name_pl": S, "description_pl": S, "evidence_line_ids": SL})},
    "conflict_pl": S,
    "emotions": {"type": "array", "items": obj({"emotion_pl": S, "evidence_line_ids": SL})},
    "narrative_development_pl": S,
    "symbols": {"type": "array", "items": obj({"symbol_pl": S, "meaning_pl": S, "evidence_line_ids": SL})},
    "recurring_motifs": {"type": "array", "items": obj({"motif_pl": S, "line_ids": SL})},
    "ending_interpretations_pl": SL,
    "text_facts": {"type": "array", "items": obj({"statement_pl": S, "line_ids": SL})},
    "model_interpretations": {"type": "array", "items": obj({"statement_pl": S, "basis_line_ids": SL,
                                                             "confidence": {"type": "string", "enum": ["low", "medium", "high"]}})},
    "fragments": {"type": "array", "items": obj({"stanza_id": S, "interpretation_pl": S})},
    "genre_note_pl": S,
})

CONCEPT = obj({
    "id": S, "title_pl": S, "video_type": {"type": "string", "enum": VIDEO_TYPES},
    "aesthetic": {"type": "string", "enum": AESTHETICS}, "description_pl": S, "message_pl": S,
    "lyrics_presentation_pl": S, "aesthetic_pl": S, "ending_pl": S, "era_pl": S,
    "main_characters_pl": SL, "key_locations_pl": SL,
    "generation_difficulty": {"type": "string", "enum": DIFFICULTY}, "difficulty_reason_pl": S,
    "literalism_mode": {"type": "string", "enum": LITERALISM_MODES},
    "target_literal_pct": {"type": "integer"},
}, req=[
    "id", "title_pl", "video_type", "aesthetic", "description_pl", "message_pl",
    "lyrics_presentation_pl", "aesthetic_pl", "ending_pl", "era_pl",
    "main_characters_pl", "key_locations_pl", "generation_difficulty", "difficulty_reason_pl",
])
CONCEPTS = obj({"concepts": {"type": "array", "items": CONCEPT, "minItems": 3, "maxItems": 3}})
CONCEPT_ONE = obj({"concept": CONCEPT})

CHARACTER = obj({
    "id": S, "name_pl": S, "age_range": S, "face_en": S, "build_en": S, "hair_en": S, "wardrobe_en": S,
    "distinctive_features_en": S, "personality_pl": S, "story_role_pl": S, "reference_prompt_en": S,
    "invariant_traits_en": SL,
})
LOCATION = obj({
    "id": S, "name_pl": S, "architecture_en": S, "era_en": S, "time_of_day_en": S, "weather_en": S, "lighting_en": S,
    "key_elements_en": SL, "reference_prompt_en": S,
})
PROP = obj({"id": S, "name_pl": S, "description_en": S, "story_role_pl": S})
BIBLE = obj({
    "characters": {"type": "array", "items": CHARACTER},
    "locations": {"type": "array", "items": LOCATION},
    "props": {"type": "array", "items": PROP},
    "color_palette": {"type": "array", "items": obj({"hex": S, "name_pl": S, "usage_pl": S})},
    "cinematography_en": S, "lens_and_texture_en": S,
    "recurring_symbols": {"type": "array", "items": obj({"symbol_pl": S, "visual_en": S})},
    "continuity_rules_en": SL,
})
CHARACTER_ONE = obj({"character": CHARACTER})
LOCATION_ONE = obj({"location": LOCATION})

SCENE = obj({
    "id": S, "segment_ids": SL, "start_line_id": {"type": ["string", "null"]},
    "title_pl": S, "action_pl": S, "narrative_goal_pl": S, "emotion_pl": S,
    "character_ids": SL, "location_id": S, "prop_ids": SL, "line_ids": SL,
    "pace": {"type": "string", "enum": PACES}, "cut_density": {"type": "string", "enum": DENSITY},
    "reuse_clips_from_scene": {"type": ["string", "null"]}, "instrumental_role_pl": {"type": ["string", "null"]},
}, req=["id", "segment_ids", "start_line_id", "title_pl", "action_pl", "narrative_goal_pl", "emotion_pl", "character_ids",
        "location_id", "prop_ids", "line_ids", "pace", "cut_density", "reuse_clips_from_scene", "instrumental_role_pl"])
STORY = obj({"logline_pl": S, "synopsis_pl": S, "scenes": {"type": "array", "items": SCENE}})
SCENE_ONE = obj({"scene": SCENE})

CLIP_BRIEF = obj({
    "clip_id": S, "moment_pl": S, "shot_type": {"type": "string", "enum": SHOT_TYPES},
    "camera_movement": {"type": "string", "enum": CAMERA_MOVES}, "character_ids": SL, "prop_ids": SL,
    "interpretation_type": {"type": "string", "enum": INTERPRETATION_TYPES},
    "lyric_line_ids": SL, "visual_description": S, "interpretation_reason": S,
}, req=["clip_id", "moment_pl", "shot_type", "camera_movement", "character_ids", "prop_ids",
        "interpretation_type", "lyric_line_ids", "visual_description", "interpretation_reason"])
SHOT_PLAN = obj({"scene_id": S, "editing_character_pl": S, "transition_in_pl": S, "emphasis_pl": S,
                 "clips": {"type": "array", "items": CLIP_BRIEF}})

CLIP_PROMPT = obj({
    "clip_id": S, "description_pl": S, "image_prompt_en": S, "video_prompt_en": S, "negative_prompt_en": S,
    "character_ids": SL, "location_id": S, "prop_ids": SL,
    "shot_type": {"type": "string", "enum": SHOT_TYPES}, "camera_position_en": S,
    "camera_movement": {"type": "string", "enum": CAMERA_MOVES}, "character_motion_en": S,
    "lighting_en": S, "color_en": S, "action_start_en": S, "action_end_en": S, "continuity_en": SL,
    # 0.4.0: how each listed character appears, and procedural material (no AI model)
    "character_presence": {"type": "array", "items": obj({
        "character_id": S, "presence": {"type": "string", "enum": PRESENCE}, "face_visible": {"type": "boolean"}})},
    "material": {"type": "string", "enum": MATERIAL},
})
CLIP_PROMPTS = obj({"clips": {"type": "array", "items": CLIP_PROMPT}})

CONSISTENCY = obj({"issues": {"type": "array", "items": obj({
    "clip_id": S, "field": S, "issue_pl": S, "severity": {"type": "string", "enum": ["low", "medium", "high"]}})}})

# 1.0.3: band performance (musicians keep CHARACTER fields; the line-up itself is deterministic)
BAND_MEMBER = obj({
    "id": S, "role": S, "name_pl": S, "age_range": S, "face_en": S, "build_en": S, "hair_en": S, "wardrobe_en": S,
    "distinctive_features_en": S, "personality_pl": S, "reference_prompt_en": S, "invariant_traits_en": SL,
})
VENUE = obj({"name_pl": S, "architecture_en": S, "era_en": S, "time_of_day_en": S, "weather_en": S, "lighting_en": S,
             "key_elements_en": SL, "reference_prompt_en": S})
BAND = obj({"members": {"type": "array", "items": BAND_MEMBER}, "concert_stage": VENUE, "studio": VENUE,
            "performance_lighting_en": S, "performance_style_en": S, "band_link_pl": S})
SCENE_BAND = obj({**SCENE["properties"], "performance_affinity": {"type": "string", "enum": ["low", "medium", "high"]},
                  "performance_link_pl": S}, req=SCENE["required"] + ["performance_affinity", "performance_link_pl"])
STORY_BAND = obj({"logline_pl": S, "synopsis_pl": S, "scenes": {"type": "array", "items": SCENE_BAND}})
