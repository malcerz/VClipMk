"""1.0.4: dependency graph of the storyboard (P4).

One place that answers, from the real project data (``assets/image_queue.json`` + ``assets/image_assets.json``):

* which reference a keyframe may use now (runner),
* the status of every image with a concrete reason ("Oczekuje na zaakceptowanie referencji gitarzysty CHAR_82"),
* which images can be generated now (automatic continuation after every acceptance),
* separate progress of references, storyboard frames and acceptance, and the action the user has to take.

Dependencies are multi-level: master portrait -> full body / 3/4 / extra poses -> clip start frame.

Acceptance rule of the semi-automatic / manual mode: the master reference (identity) needs the user's acceptance before
anything is derived from it. A derived view (full body, 3/4, pose …) made from an *accepted* master may be used as a
provisional reference right away — the user still accepts or rejects it; rejecting it regenerates the view and the
frames made with it become stale (``AssetStore.mark_dependents_stale``), so nothing is accepted on the user's behalf and
the queue never stalls on a view nobody looked at yet. Pure standard library (used by the GUI and the ComfyUI env).
"""
from __future__ import annotations

STATUS_PL = {"waiting_reference": "Oczekuje na referencję", "waiting_acceptance": "Oczekuje na akceptację",
             "queued": "W kolejce", "generating": "Generowanie", "ready": "Gotowy", "rejected_regen": "Odrzucony – regeneracja w kolejce",
             "rejected": "Odrzucony", "accepted": "Zaakceptowany", "error": "Błąd"}
VIEW_PL = {"master": "referencja główna", "three_quarter": "portret 3/4", "full_body": "pełna sylwetka", "profile": "profil",
           "outfit": "ubiór", "angle_2": "drugi kąt", "start": "klatka początkowa", "end": "klatka końcowa"}
# genitive (whose reference): "referencji gitarzysty CHAR_82"
ROLE_GEN = {"vocalist": "wokalisty", "singer": "wokalisty", "guitarist": "gitarzysty", "lead_guitarist": "gitarzysty",
            "rhythm_guitarist": "gitarzysty", "bassist": "basisty", "drummer": "perkusisty", "keyboardist": "klawiszowca",
            "pianist": "pianisty", "violinist": "skrzypka", "saxophonist": "saksofonisty", "trumpeter": "trębacza",
            "dj": "DJ-a", "musician": "muzyka"}
KIND_GEN = {"char": "postaci", "loc": "lokalizacji", "prop": "rekwizytu"}
BAD_SLOT = ("rejected", "failed", "stale", "generating", "queued")


def split(key):
    kind, target, view = (key.split(":", 2) + ["", ""])[:3]
    return kind, target, view


def is_reference(key) -> bool:
    return not key.startswith("clip:")


def target_names(bible: dict | None) -> dict:
    """{id: genitive phrase} — 'gitarzysty CHAR_82', 'postaci „Narrator” CHAR_01', 'lokalizacji „Studio” LOC_82'."""
    out = {}
    for kind, group in (("char", "characters"), ("loc", "locations"), ("prop", "props")):
        for x in (bible or {}).get(group) or []:
            i = x.get("id")
            role = (x.get("role") or x.get("band_role") or "").lower()
            if kind == "char" and role in ROLE_GEN:
                out[i] = f"{ROLE_GEN[role]} {i}"
            else:
                nm = (x.get("name_pl") or "").strip()
                out[i] = f"{KIND_GEN[kind]} " + (f"„{nm}” " if nm else "") + i
    return out


def label(key, names=None) -> str:
    kind, target, view = split(key)
    if kind == "clip":
        return f"{VIEW_PL.get(view, view)} {target}"
    who = (names or {}).get(target) or f"{KIND_GEN.get(kind, '')} {target}".strip()
    return f"{who} ({VIEW_PL.get(view, view)})"


class Graph:
    def __init__(self, jobs: dict, slots: dict, images: dict, mode="manual", regen_open=(), names=None, running=None):
        self.jobs, self.slots, self.images = jobs or {}, slots or {}, images or {}
        self.mode = mode
        self.regen_open = set(regen_open or ())
        self.names = names or {}
        self.running = set(running or ())

    # ------------------------------------------------------------------ references
    def has_image(self, key) -> bool:
        s = self.slots.get(key) or {}
        return bool(s.get("chosen") and self.images.get(s["chosen"]))

    def usable(self, key, _depth=0):
        """(usable, provisional, why) — may ``key`` serve as a reference now?
        why: None | 'missing' | 'pending' (being made / stale / rejected) | 'acceptance' (needs the user's decision)."""
        s = self.slots.get(key) or {}
        if not self.has_image(key):
            return False, False, "missing"
        if s.get("locked") or s.get("accepted"):
            return True, False, None
        if s.get("status") in BAD_SLOT or s.get("stale_reason_pl") and s.get("status") == "stale":
            return False, False, "pending"
        if self.mode == "auto":
            return True, False, None
        job = self.jobs.get(key) or {}
        deps = job.get("depends_on") or []
        if not is_reference(key) or not deps or _depth > 6:
            return False, False, "acceptance"  # master reference / start frame: the user decides
        for d in deps:  # derived view: usable while everything it was made from is usable (master accepted)
            ok, _, _ = self.usable(d, _depth + 1)
            if not ok:
                return False, False, "acceptance"
        return True, True, None

    def blocking(self, key, _depth=0):
        """First dependency (transitively) that stops ``key``: (dep_key, why) or (None, None)."""
        if _depth > 8:
            return None, None
        for d in (self.jobs.get(key) or {}).get("depends_on") or []:
            ok, _, why = self.usable(d)
            if ok:
                continue
            # the dependency itself may wait for something earlier (e.g. a full-body view waits for its master to be
            # accepted): name the earliest item the user / the queue has to act on
            deeper, dwhy = self.blocking(d, _depth + 1)
            if deeper:
                return deeper, dwhy
            return d, why
        return None, None

    # ------------------------------------------------------------------ items
    def item(self, key) -> dict:
        s = self.slots.get(key) or {}
        job = self.jobs.get(key) or {}
        im = self.images.get(s.get("chosen")) or {}
        out = {"slot": key, "reference": is_reference(key), "label_pl": label(key, self.names), "path": im.get("path"),
               "chosen": s.get("chosen"), "versions": s.get("versions") or [], "locked": bool(s.get("locked")),
               "accepted": bool(s.get("accepted") or s.get("locked")), "has_image": bool(im), "reason_pl": None}
        st, why = self._status(key, s, job)
        out["status"], out["reason_pl"] = st, why
        out["status_pl"] = STATUS_PL[st]
        if st in ("ready", "waiting_acceptance") and out["has_image"] and out["reference"] and not out["accepted"]:
            ok, prov, _ = self.usable(key)
            out["provisional"] = bool(ok and prov)
        return out

    def _status(self, key, s, job):
        if s.get("locked") or s.get("accepted"):
            return "accepted", None
        if key in self.running or job.get("status") == "running" or s.get("status") == "generating":
            return "generating", None
        if s.get("status") == "rejected":
            if key in self.regen_open:
                return "rejected_regen", "nowa wersja (nowy seed) powstanie automatycznie"
            return "rejected", "odrzucony — automatyczna regeneracja wyłączona: użyj „Generuj ponownie”"
        if s.get("status") == "failed" or (job.get("status") == "failed" and not self.has_image(key)):
            return "error", (s.get("error") or job.get("last_error") or "generowanie nie powiodło się")
        stale = s.get("status") == "stale"
        if self.has_image(key) and not stale:
            if is_reference(key):
                return "waiting_acceptance", "zaakceptuj lub odrzuć"
            return "ready", "do akceptacji"
        dep, why = self.blocking(key)
        if dep:
            if why == "acceptance":
                return "waiting_acceptance", f"Oczekuje na zaakceptowanie referencji {label(dep, self.names)}"
            return "waiting_reference", f"Oczekuje na referencję {label(dep, self.names)}"
        return "queued", (s.get("stale_reason_pl") if stale else None)

    def items(self):
        return [self.item(k) for k in self.jobs]

    # ------------------------------------------------------------------ summary
    def overview(self, frame_order=None) -> dict:
        items = self.items()
        refs = [i for i in items if i["reference"]]
        frames = [i for i in items if not i["reference"]]
        if frame_order:
            pos = {f"clip:{c}:start": n for n, c in enumerate(frame_order)}
            frames.sort(key=lambda i: pos.get(i["slot"], 10 ** 6))

        def cnt(xs):
            return {"total": len(xs), "generated": sum(1 for i in xs if i["has_image"] and i["status"] not in ("queued", "generating")
                                                       and i["status"] != "error" or i["accepted"]),
                    "accepted": sum(1 for i in xs if i["accepted"]),
                    "by_status": {k: sum(1 for i in xs if i["status"] == k) for k in STATUS_PL}}
        rc, fc = cnt(refs), cnt(frames)
        runnable = [i["slot"] for i in items if i["status"] == "queued"]
        # references the user must decide on: those that block some frame first, then the rest
        need = [i for i in refs if i["status"] == "waiting_acceptance" and i["has_image"] and not i.get("provisional")]
        optional = [i for i in refs if i["status"] == "waiting_acceptance" and i["has_image"] and i.get("provisional")]
        blocked = [i for i in frames if i["status"] in ("waiting_reference", "waiting_acceptance")]
        errors = [i for i in items if i["status"] == "error"]
        rejected = [i for i in items if i["status"] == "rejected"]
        total = len(items)
        done = rc["generated"] + fc["generated"]
        complete = bool(frames) and all(i["has_image"] and i["status"] in ("ready", "accepted") for i in frames)
        if runnable or any(i["status"] in ("generating", "rejected_regen") for i in items):
            action = None
        elif need:
            names = ", ".join(i["label_pl"] for i in need[:6]) + (" …" if len(need) > 6 else "")
            action = (f"Zaakceptuj referencje ({len(need)}): {names} — po akceptacji brakujące obrazy wygenerują się "
                      "automatycznie.")
        elif errors:
            action = "Błąd generowania: " + "; ".join(f"{i['label_pl']}: {i['reason_pl']}" for i in errors[:3]) + \
                     " — użyj „Ponów odrzucone” albo „Generuj ponownie”."
        elif rejected:
            action = "Odrzucone obrazy bez regeneracji: " + ", ".join(i["label_pl"] for i in rejected[:6]) + \
                     " — użyj „Generuj ponownie”."
        elif blocked:
            action = "Klatki zablokowane: " + "; ".join(f"{i['label_pl']}: {i['reason_pl']}" for i in blocked[:4])
        elif complete and fc["accepted"] < fc["total"]:
            action = "Wszystkie klatki są gotowe — obejrzyj je i zaakceptuj („Akceptuj wszystkie poprawne” lub pojedynczo)."
        elif complete and optional:
            action = f"Zaakceptuj pozostałe referencje ({len(optional)}) albo zaakceptuj storyboard."
        else:
            action = None
        return {"references": rc, "frames": fc, "runnable": runnable, "complete": complete,
                "percent": round(100.0 * done / total, 1) if total else 0.0,
                "references_to_accept": [i["slot"] for i in need], "references_provisional": [i["slot"] for i in optional],
                "blocked_frames": [i["slot"] for i in blocked], "errors": [i["slot"] for i in errors],
                "user_action_pl": action, "items": {i["slot"]: i for i in items}, "frame_order": [i["slot"] for i in frames],
                "reference_order": [i["slot"] for i in refs]}


def from_files(assets_data: dict | None, queue: dict | None, mode="manual", regen_open=(), names=None, running=None) -> Graph:
    a = assets_data or {}
    q = queue or {}
    return Graph(q.get("jobs") or {}, a.get("slots") or {}, a.get("images") or {}, mode=mode, regen_open=regen_open,
                 names=names, running=running)
