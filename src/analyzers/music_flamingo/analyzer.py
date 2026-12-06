import gc
import re
import time
from pathlib import Path

import psutil
import torch
from transformers import (AutoProcessor, AutoModelForSeq2SeqLM, BitsAndBytesConfig,
                          StoppingCriteria, StoppingCriteriaList)

MODEL_ID = "nvidia/music-flamingo-2601-hf"
PROMPT_VERSION = 4
SEGMENT_PROMPT_VERSION = 1
# Whole-track questions (unchanged since P1.1).
QUESTIONS = {
    "genre": ("Identify the primary musical genre and up to three distinct subgenres of this recording. Answer briefly.", 64),
    "mood": ("Describe the dominant mood, emotional atmosphere and emotional changes throughout this recording.", 128),
    "instruments": ("Identify the audible instruments and describe their roles in the arrangement.", 144),
    "vocals": ("Describe the vocal style, delivery, intensity and emotional expression.", 128),
    "production": ("Describe the recording style, sound texture, distortion, production and overall sonic character.", 144),
    "dynamics": ("Describe how musical intensity, energy and rhythm change throughout the track.", 144),
    "summary": ("Describe this music recording in one concise sentence of at most 45 words. Cover only the sound and overall feel. Omit lyrics, artist guesses, and scene history.", 256),
}
# Per-segment questions. The segment label (verse/chorus/...) is deliberately
# NOT sent: the model must describe the audio excerpt it actually receives.
SEGMENT_QUESTIONS = {
    "mood": ("Describe the emotional mood of this music excerpt in one or two sentences.", 96),
    "vocals": ("Describe the vocals in this excerpt: presence, style, delivery and intensity. If no voice is audible, say that the excerpt is instrumental.", 96),
    "instruments": ("Name the dominant instruments audible in this excerpt and their roles. Answer briefly.", 96),
    "intensity": ("Describe how the intensity and energy change within this excerpt, from its beginning to its end.", 96),
    "description": ("Describe this music excerpt in one or two sentences covering its sound, rhythm and feel. Omit lyrics and artist guesses.", 128),
}
SENTENCE_FIELDS = {"summary", "description"}
PROFILES = {
    "official": {},
    "greedy": {"do_sample": False},
    "sampling": {"do_sample": True, "temperature": .7, "top_p": .9},
    "penalty": {"do_sample": False, "repetition_penalty": 1.15, "no_repeat_ngram_size": 4},
}
# P1.1 order (penalty, then sampling) plus two automatic re-draws of the same
# sampling profile for fields that still fail validation. Generation
# parameters themselves are unchanged.
DEFAULT_PROFILES = ("penalty", "sampling")
AUTO_RETRY_DRAWS = 2


class StopGeneration(StoppingCriteria):
    def __init__(self, offset, cancelled, sentence_decoder=None):
        self.offset = offset
        self.cancelled = cancelled
        self.reason = None
        self.sentence_decoder = sentence_decoder

    def __call__(self, input_ids, scores, **kwargs):
        if self.cancelled():
            self.reason = "cancelled"
            return True
        tail = input_ids[0, max(self.offset, input_ids.shape[1] - 48):].tolist()
        for size in range(1, min(12, len(tail) // 4) + 1):
            if tail[-4 * size:] == tail[-size:] * 4:
                self.reason = "repeated_tokens"
                return True
        if self.sentence_decoder and input_ids.shape[1] - self.offset >= 20:
            text = self.sentence_decoder(input_ids[:, self.offset:])[0].strip()
            if re.search(r"\w{3,}[.!?]$", text) and not re.search(r"\b(e\.g|i\.e|etc)\.$", text, re.I):
                return True
        return False


def validate(answer, tokens, limit, stop):
    if stop:
        return stop
    if not answer.strip():
        return "empty"
    if tokens >= limit:
        return "token_limit"
    if answer.lstrip().startswith(("{", "[", "```")):
        return "unexpected_format"
    words = re.findall(r"\w+", answer.lower())
    if not words or any(words[i:i+size] * 4 == words[i:i+4*size]
                        for size in range(1, 9) for i in range(len(words) - 4*size + 1)):
        return "repeated_or_invalid_text"
    if re.search(r"\b(as an ai|cannot (hear|access)|no audio (provided|available))\b", answer, re.I):
        return "unrelated_or_refusal"
    if answer.rstrip().endswith((",", ":", "-", ";")):
        return "incomplete"
    return None


def precision_label(precision, cuda):
    if not cuda:
        return "cpu-fp32"
    return {"auto": "NF4", "4-bit": "NF4", "8-bit": "INT8", "bf16": "BF16"}.get(precision, precision)


class FlamingoSession:
    """Loads Music Flamingo once; answers many questions on many excerpts."""

    def __init__(self, precision="auto", cancelled=lambda: False):
        self.precision = precision
        self.cancelled = cancelled
        self.cuda = torch.cuda.is_available() and precision != "cpu"
        self.device = "cuda" if self.cuda else "cpu"
        self.model = self.processor = None
        self.load_seconds = None
        self.peak_allocated = 0
        self.peak_reserved = 0

    def load(self):
        start = time.perf_counter()
        if self.cuda:
            torch.cuda.reset_peak_memory_stats()
        options = {"local_files_only": True, "device_map": "auto" if self.cuda else "cpu"}
        if self.cuda and self.precision in ("auto", "4-bit", "8-bit"):
            options["quantization_config"] = (
                BitsAndBytesConfig(load_in_8bit=True) if self.precision == "8-bit" else
                BitsAndBytesConfig(load_in_4bit=True, bnb_4bit_quant_type="nf4",
                                   bnb_4bit_use_double_quant=True, bnb_4bit_compute_dtype=torch.bfloat16)
            )
        else:
            options["dtype"] = torch.bfloat16 if self.cuda else torch.float32
            if self.cuda:
                options["offload_folder"] = str(Path(__file__).resolve().parents[3] / "temp" / "flamingo_offload")
        self.processor = AutoProcessor.from_pretrained(MODEL_ID, local_files_only=True)
        self.model = AutoModelForSeq2SeqLM.from_pretrained(MODEL_ID, **options)
        self.model.eval()
        self.load_seconds = time.perf_counter() - start
        self._track_peaks()
        return self

    @property
    def rate(self):
        return self.processor.feature_extractor.sampling_rate

    def _track_peaks(self):
        if self.cuda:
            self.peak_allocated = max(self.peak_allocated, int(torch.cuda.max_memory_allocated()))
            self.peak_reserved = max(self.peak_reserved, int(torch.cuda.max_memory_reserved()))

    def memory(self):
        if not self.cuda:
            return {"torch_allocated_peak_bytes": 0, "torch_reserved_peak_bytes": 0}
        self._track_peaks()
        return {"torch_allocated_peak_bytes": self.peak_allocated,
                "torch_reserved_peak_bytes": self.peak_reserved,
                "torch_allocated_now_bytes": int(torch.cuda.memory_allocated()),
                "torch_reserved_now_bytes": int(torch.cuda.memory_reserved())}

    def ask(self, samples, question, max_tokens, sentence=False, profiles=DEFAULT_PROFILES,
            auto_retry=AUTO_RETRY_DRAWS, compare=False):
        """Return (answer or None, attempts). Fails over to further profiles and
        then re-draws the sampling profile until validation passes."""
        processor, model = self.processor, self.model
        conversation = [{"role": "user", "content": [
            {"type": "text", "text": question}, {"type": "audio", "audio": samples},
        ]}]
        inputs = processor.apply_chat_template(
            conversation, tokenize=True, add_generation_prompt=True, return_dict=True,
        ).to(model.device)
        tower = model.model.audio_tower.conv1
        inputs["input_features"] = inputs["input_features"].to(dtype=tower.weight.dtype)
        prefix = inputs.input_ids.shape[1]
        order = list(profiles) + ([] if compare else ["sampling"] * auto_retry)
        attempts, answer = [], None
        output = None
        try:
            for index, profile in enumerate(order):
                decoder = (lambda ids: processor.batch_decode(ids, skip_special_tokens=True)) if sentence else None
                stopper = StopGeneration(prefix, self.cancelled, decoder)
                before = time.perf_counter()
                if self.cuda:
                    torch.cuda.reset_peak_memory_stats()
                if PROFILES[profile].get("do_sample"):
                    torch.manual_seed(1000 + index)
                with torch.inference_mode():
                    output = model.generate(**inputs, max_new_tokens=max_tokens,
                                            stopping_criteria=StoppingCriteriaList([stopper]),
                                            **PROFILES[profile])
                tail = output[:, prefix:]
                text = processor.batch_decode(tail, skip_special_tokens=True)[0].strip()
                count = int(tail.shape[1])
                error = validate(text, count, max_tokens, stopper.reason)
                self._track_peaks()
                attempts.append({
                    "profile": profile, "auto_retry": index >= len(profiles),
                    "seed": 1000 + index if PROFILES[profile].get("do_sample") else None,
                    "answer": text, "tokens": count, "error": error,
                    "seconds": round(time.perf_counter() - before, 3),
                    "ram_rss_bytes": psutil.Process().memory_info().rss,
                    "peak_vram_bytes": int(torch.cuda.max_memory_allocated()) if self.cuda else 0,
                })
                if error == "cancelled":
                    raise InterruptedError("Analiza anulowana.")
                if error is None:
                    answer = answer or text
                    if not compare:
                        break
        finally:
            del inputs, output
        return answer, attempts

    def close(self):
        self.model = None
        self.processor = None
        gc.collect()
        if self.cuda:
            torch.cuda.empty_cache()


def track_samples(audio, rate, clip_seconds=None):
    from src.audio.io import decode_audio
    source = audio if audio.sr == rate else decode_audio(audio.path, sr=rate)
    samples = source.samples
    limit = min(len(samples), int(rate * (clip_seconds or 1200)))
    offset = (len(samples) - limit) // 2 if clip_seconds else 0
    return samples[offset:offset + limit], offset, source


def analyze_track(session, samples, offset=0, fields=None, profiles=DEFAULT_PROFILES, compare=False,
                  progress=None):
    started = time.perf_counter()
    answers, attempts = {}, {}
    names = list(fields or QUESTIONS)
    for i, field in enumerate(names):
        if session.cancelled():
            raise InterruptedError("Analiza anulowana.")
        if progress:
            progress(f"Music Flamingo — utwór: {field}", i, len(names))
        question, max_tokens = QUESTIONS[field]
        answer, tries = session.ask(samples, question, max_tokens, field in SENTENCE_FIELDS,
                                    profiles, compare=compare)
        attempts[field] = tries
        if answer:
            answers[field] = answer
    status = "success" if len(answers) == len(attempts) else "partial" if answers else "failed"
    rate = session.rate
    return {"source": "Music Flamingo 2601", "status": status, "answers": answers, "attempts": attempts,
            "audio_seconds": len(samples) / rate, "audio_offset_seconds": offset / rate,
            "benchmark": {"load_seconds": session.load_seconds,
                          "inference_seconds": time.perf_counter() - started,
                          "device": session.device, "precision": precision_label(session.precision, session.cuda),
                          "eos_token_id": session.model.generation_config.eos_token_id,
                          "auto_retry_draws": AUTO_RETRY_DRAWS}}


def analyze_segment(session, samples, window):
    """Analyse one excerpt. ``window`` comes from segments.inference_window and
    holds the real audio range used for inference."""
    rate = session.rate
    a = max(0, int(round(window["start"] * rate)))
    b = min(len(samples), int(round(window["end"] * rate)))
    excerpt = samples[a:b]
    started = time.perf_counter()
    answers, attempts = {}, {}
    for field, (question, max_tokens) in SEGMENT_QUESTIONS.items():
        if session.cancelled():
            raise InterruptedError("Analiza anulowana.")
        answer, tries = session.ask(excerpt, question, max_tokens, field in SENTENCE_FIELDS)
        attempts[field] = tries
        if answer:
            answers[field] = answer
    status = "success" if len(answers) == len(SEGMENT_QUESTIONS) else "partial" if answers else "failed"
    return {"status": status, "answers": answers, "attempts": attempts,
            "inference_audio_range": {"start_seconds": round(a / rate, 3), "end_seconds": round(b / rate, 3),
                                      "samples": int(len(excerpt)), "sample_rate": rate},
            "seconds": round(time.perf_counter() - started, 3),
            "precision": precision_label(session.precision, session.cuda),
            "prompt_version": SEGMENT_PROMPT_VERSION}


def analyze(audio, precision="auto", fields=None, cancelled=lambda: False,
            profiles=DEFAULT_PROFILES, clip_seconds=None, compare=False):
    """Backward-compatible one-shot whole-track analysis (benchmark script)."""
    session = FlamingoSession(precision, cancelled)
    try:
        session.load()
        samples, offset, _ = track_samples(audio, session.rate, clip_seconds)
        result = analyze_track(session, samples, offset, fields, profiles, compare)
        result["benchmark"].update(session.memory())
        return result
    finally:
        session.close()
