"""LLM backend for the director (P3).

Default: Qwen3.5 9B Q4_K_M through the user's shared Ollama server
(1.0.18: 127.0.0.1:11434 or the address from config/ollama.json). The model
is chosen per project (settings["model"], GUI list from /api/tags) and is
never pulled here. Other local models plug in by implementing
``LLMBackend.chat``.

Every response is requested with a JSON Schema (``format``) and ``think``
off; calls are cached by (model, messages, schema, options), which also makes
a cancelled run resumable without repeating finished calls.
"""
import hashlib
import json
import time

from src import paths

MAX_CTX = 24576  # upper bound of the automatic context growth (VRAM of the KV cache)


class LLMError(RuntimeError):
    pass


class LLMBackend:
    name = "abstract"

    def start(self):
        return {}

    def chat(self, messages, schema, temperature=0.4, num_predict=2048, num_ctx=8192, cancelled=None):
        raise NotImplementedError

    def stop(self):
        return {}


class OllamaBackend(LLMBackend):
    def __init__(self, model=None, port=None, host=None):
        from src.llm.ollama_runtime import DEFAULT_MODEL, OllamaRuntime
        self.rt = OllamaRuntime(model=model or DEFAULT_MODEL, host=host, port=port)
        self.name = f"ollama:{self.rt.model}"
        self.info = {}

    def start(self):
        info = self.rt.start()
        show = self.rt.show()
        if show is None:
            raise LLMError(f"Model {self.rt.model} nie jest zainstalowany na serwerze Ollama {self.rt.base} — wybierz inny model "
                           "reżysera w zakładce Reżyser albo pobierz go samodzielnie (VClipMk nie pobiera modeli).")
        det = show.get("details") or {}
        self.info = {"backend": "Ollama (wspólny serwer)", "model": self.rt.model, "server_version": info.get("version"),
                     "host": self.rt.base, "port": self.rt.port, "parameter_size": det.get("parameter_size"),
                     "quantization": det.get("quantization_level")}
        return self.info

    def chat(self, messages, schema, temperature=0.4, num_predict=2048, num_ctx=8192, cancelled=None):
        r = self.rt.chat(messages, schema=schema, temperature=temperature, num_ctx=num_ctx, num_predict=num_predict,
                         cancelled=cancelled)
        ev, evd = r.get("eval_count") or 0, r.get("eval_duration") or 0
        stats = {"prompt_tokens": r.get("prompt_eval_count"), "output_tokens": ev,
                 "tokens_per_second": round(ev / (evd / 1e9), 1) if evd else None,
                 "wall_seconds": round(r.get("_wall_seconds") or 0, 2), "done_reason": r.get("done_reason")}
        return r["message"]["content"], stats

    def loaded(self):
        return self.rt.loaded()

    def alive(self):
        return bool(self.rt.alive())

    def stop(self):
        # 1.0.18: shared server — release this model from VRAM, never stop the server
        return {"unloaded": self.rt.unload(), "model": self.rt.model, "host": self.rt.base}


class CachedLLM:
    """Cache + statistics + VRAM sampling around a backend."""

    def __init__(self, backend, cache_dir, cancelled=None, on_call=None):
        self.backend = backend
        self.cache_dir = paths.ensure_inside(cache_dir, "cache reżysera")
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.cancelled = cancelled or (lambda: False)
        self.on_call = on_call
        self.started = False
        self.calls = []

    def _key(self, messages, schema, opts):
        blob = json.dumps({"m": self.backend.name, "msg": messages, "s": schema, "o": opts}, sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:24]

    def ensure_started(self):
        # a cancel during generation stops the server: start it again on resume
        if self.started and hasattr(self.backend, "alive") and not self.backend.alive():
            self.started = False
        if not self.started:
            self.backend.start()
            self.started = True

    def json(self, stage, messages, schema, temperature=0.4, num_predict=2048, num_ctx=8192, label=None, use_cache=True,
             json_retries=1):
        # prompt + answer must fit the context, otherwise the server cuts the answer
        # (invalid JSON). Polish text: ~2.5 characters per token, estimated generously.
        need = int(sum(len(m.get("content") or "") for m in messages) / 2.5) + num_predict + 512
        if need > num_ctx:
            num_ctx = min(MAX_CTX, -(-need // 4096) * 4096)
        opts = {"t": temperature, "np": num_predict, "ctx": num_ctx}
        key = self._key(messages, schema, opts)
        path = self.cache_dir / f"{key}.json"
        if self.cancelled():
            raise InterruptedError("Generowanie anulowane.")
        if use_cache and path.exists():
            rec = json.loads(path.read_text(encoding="utf-8"))
            self.calls.append({**rec["stats"], "stage": stage, "label": label, "cache_hit": True})
            if self.on_call:
                self.on_call(self.calls[-1])
            return rec["data"]
        self.ensure_started()
        from src.gpu.monitor import global_vram
        v0 = global_vram()
        t = time.perf_counter()
        try:
            content, stats = self.backend.chat(messages, schema, temperature=temperature, num_predict=num_predict,
                                               num_ctx=num_ctx, cancelled=self.cancelled)
        except InterruptedError:
            self.started = False  # the backend stopped its server to abort the generation
            raise
        v1 = global_vram()
        stats.update({"vram_used_before_bytes": (v0 or {}).get("used_bytes"), "vram_used_after_bytes": (v1 or {}).get("used_bytes"),
                      "seconds": round(time.perf_counter() - t, 2)})
        try:
            data = json.loads(content)
        except json.JSONDecodeError as e:
            stats["json_error"] = str(e)[:200]
            data = None
        if data is not None:
            from src.director.validate import normalize
            cnt = [0, []]
            data = normalize(data, cnt)
            stats["mixed_script_words_fixed"] = cnt[0]
            stats["foreign_script_words"] = cnt[1][:20]
        rec = {"stats": stats, "data": data}
        if data is not None:
            path.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
        self.calls.append({**stats, "stage": stage, "label": label, "cache_hit": False})
        if self.on_call:
            self.on_call(self.calls[-1])
        if data is None:
            if json_retries > 0:
                # The seed is fixed, so the retry must differ: say what went wrong and allow a longer answer.
                msgs = [dict(m) for m in messages]
                cut = " — przekroczono limit długości" if stats.get("done_reason") == "length" else ""
                msgs[-1]["content"] = (msgs[-1]["content"] + f"\n\n(Poprzednia odpowiedź była ucięta lub nie była poprawnym JSON{cut}. "
                                       "Odpowiedz krócej i zwięźlej, kompletnym poprawnym JSON.)")
                more = int(num_predict * 1.5)  # the context grows with it (above)
                return self.json(stage, msgs, schema, temperature=temperature, num_predict=more, num_ctx=num_ctx,
                                 label=f"{label or ''} (ponowienie JSON)".strip(), use_cache=use_cache,
                                 json_retries=json_retries - 1)
            raise LLMError(f"{stage}: odpowiedź nie jest poprawnym JSON ({stats.get('json_error')}).")
        return data

    def stop(self):
        if not self.started:
            return {"vram_released": None}
        from src.gpu.monitor import global_vram
        before = global_vram()
        r = self.backend.stop()
        time.sleep(1.0)
        after = global_vram()
        self.started = False
        r.update({"vram_before_stop_bytes": (before or {}).get("used_bytes"), "vram_after_stop_bytes": (after or {}).get("used_bytes")})
        return r

    def summary(self):
        live = [c for c in self.calls if not c.get("cache_hit")]
        tok = sum(c.get("output_tokens") or 0 for c in live)
        secs = sum(c.get("seconds") or 0 for c in live)
        tps = [c["tokens_per_second"] for c in live if c.get("tokens_per_second")]
        vram = [c.get("vram_used_after_bytes") or 0 for c in live] + [c.get("vram_used_before_bytes") or 0 for c in live]
        return {"calls": len(self.calls), "live_calls": len(live), "cache_hits": len(self.calls) - len(live),
                "output_tokens": tok, "prompt_tokens": sum(c.get("prompt_tokens") or 0 for c in live),
                "llm_seconds": round(secs, 1), "tokens_per_second_median": sorted(tps)[len(tps) // 2] if tps else None,
                "global_vram_peak_sampled_bytes": max(vram) if vram else None,
                "by_stage": _by_stage(self.calls)}


def _by_stage(calls):
    out = {}
    for c in calls:
        s = out.setdefault(c["stage"], {"calls": 0, "cache_hits": 0, "output_tokens": 0, "seconds": 0.0})
        s["calls"] += 1
        s["cache_hits"] += 1 if c.get("cache_hit") else 0
        if not c.get("cache_hit"):
            s["output_tokens"] += c.get("output_tokens") or 0
            s["seconds"] = round(s["seconds"] + (c.get("seconds") or 0), 2)
    return out
