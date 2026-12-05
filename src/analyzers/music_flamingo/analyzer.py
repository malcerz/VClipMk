import gc
import re
import time
from pathlib import Path

import psutil
import torch
from transformers import (AutoProcessor, AutoModelForSeq2SeqLM, BitsAndBytesConfig,
                          StoppingCriteria, StoppingCriteriaList)

MODEL_ID = "nvidia/music-flamingo-2601-hf"
QUESTIONS = {
    "genre": ("Identify the primary musical genre and up to three distinct subgenres of this recording. Answer briefly.", 64),
    "mood": ("Describe the dominant mood, emotional atmosphere and emotional changes throughout this recording.", 128),
    "instruments": ("Identify the audible instruments and describe their roles in the arrangement.", 144),
    "vocals": ("Describe the vocal style, delivery, intensity and emotional expression.", 128),
    "production": ("Describe the recording style, sound texture, distortion, production and overall sonic character.", 144),
    "dynamics": ("Describe how musical intensity, energy and rhythm change throughout the track.", 144),
    "summary": ("Describe this music recording in one concise sentence of at most 45 words. Cover only the sound and overall feel. Omit lyrics, artist guesses, and scene history.", 256),
}
PROFILES = {
    "official": {},
    "greedy": {"do_sample": False},
    "sampling": {"do_sample": True, "temperature": .7, "top_p": .9},
    "penalty": {"do_sample": False, "repetition_penalty": 1.15, "no_repeat_ngram_size": 4},
}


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


def analyze(audio, precision="auto", fields=None, cancelled=lambda: False,
            profiles=("penalty", "sampling"), clip_seconds=None, compare=False):
    from src.audio.io import decode_audio

    cuda = torch.cuda.is_available() and precision != "cpu"
    device = "cuda" if cuda else "cpu"
    start = time.perf_counter()
    if cuda:
        torch.cuda.reset_peak_memory_stats()
    options = {"local_files_only": True, "device_map": "auto" if cuda else "cpu"}
    if cuda and precision in ("auto", "4-bit", "8-bit"):
        options["quantization_config"] = (
            BitsAndBytesConfig(load_in_8bit=True) if precision == "8-bit" else
            BitsAndBytesConfig(load_in_4bit=True, bnb_4bit_quant_type="nf4",
                               bnb_4bit_use_double_quant=True, bnb_4bit_compute_dtype=torch.bfloat16)
        )
    else:
        options["dtype"] = torch.bfloat16 if cuda else torch.float32
        if cuda:
            options["offload_folder"] = str(Path(__file__).resolve().parents[3] / "temp" / "flamingo_offload")
    model = inputs = output = None
    try:
        processor = AutoProcessor.from_pretrained(MODEL_ID, local_files_only=True)
        rate = processor.feature_extractor.sampling_rate
        source = audio if audio.sr == rate else decode_audio(audio.path, sr=rate)
        samples = source.samples
        limit = min(len(samples), int(rate * (clip_seconds or 1200)))
        offset = (len(samples) - limit) // 2 if clip_seconds else 0
        samples = samples[offset:offset+limit]
        model = AutoModelForSeq2SeqLM.from_pretrained(MODEL_ID, **options)
        model.eval()
        loaded = time.perf_counter()
        answers = {}
        attempts = {}
        for field in fields or QUESTIONS:
            if cancelled():
                raise InterruptedError("Analiza anulowana.")
            question, max_tokens = QUESTIONS[field]
            conversation = [{"role": "user", "content": [
                {"type": "text", "text": question}, {"type": "audio", "audio": samples},
            ]}]
            inputs = processor.apply_chat_template(
                conversation, tokenize=True, add_generation_prompt=True, return_dict=True,
            ).to(model.device)
            tower = model.model.audio_tower.conv1
            inputs["input_features"] = inputs["input_features"].to(dtype=tower.weight.dtype)
            prefix = inputs.input_ids.shape[1]
            attempts[field] = []
            for profile in profiles:
                decoder = None
                if field == "summary":
                    decoder = lambda ids: processor.batch_decode(ids, skip_special_tokens=True)
                stopper = StopGeneration(prefix, cancelled, decoder)
                before = time.perf_counter()
                if cuda:
                    torch.cuda.reset_peak_memory_stats()
                with torch.inference_mode():
                    output = model.generate(
                        **inputs, max_new_tokens=max_tokens,
                        stopping_criteria=StoppingCriteriaList([stopper]), **PROFILES[profile],
                    )
                tail = output[:, prefix:]
                answer = processor.batch_decode(tail, skip_special_tokens=True)[0].strip()
                count = tail.shape[1]
                error = validate(answer, count, max_tokens, stopper.reason)
                attempts[field].append({
                    "profile": profile, "answer": answer, "tokens": count, "error": error,
                    "seconds": time.perf_counter()-before, "ram_rss_bytes": psutil.Process().memory_info().rss,
                    "peak_vram_bytes": torch.cuda.max_memory_allocated() if cuda else 0,
                })
                if error == "cancelled":
                    raise InterruptedError("Analiza anulowana.")
                if error is None:
                    answers.setdefault(field, answer)
                    if not compare:
                        break
        status = "success" if len(answers) == len(attempts) else "partial" if answers else "failed"
        return {"source": "Music Flamingo 2601", "status": status, "answers": answers,
                "attempts": attempts, "audio_seconds": len(samples)/rate, "audio_offset_seconds": offset/rate,
                "benchmark": {"load_seconds": loaded-start, "inference_seconds": time.perf_counter()-loaded,
                              "device": device, "precision": "NF4" if cuda and precision in ("auto", "4-bit") else precision,
                              "eos_token_id": model.generation_config.eos_token_id}}
    finally:
        del model, inputs, output
        gc.collect()
        if cuda:
            torch.cuda.empty_cache()
