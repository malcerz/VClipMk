# 1.0.19 evidence: appended to live_session_sim.py (exec) — variant choice, single accept, accept-all, frame without image.
print("format:", repr(pv.progress.format()), "| versions:", [pv.sb_versions.itemText(i) for i in range(pv.sb_versions.count())])
print("buttons:", [(b.text(), b.isEnabled()) for b in pv.sb_image_actions])
started = []
pv._start = lambda stage, kind, fn, params=None, label_pl="": started.append((kind, len((params or {}).get("slots") or []), label_pl)) or True
# select CHAR_02, choose its variant v002 (no generation), accept it alone
for i in range(pv.sb_ref_gallery.count()):
    if pv.sb_ref_gallery.item(i).data(Qt.UserRole)["slot"] == "char:CHAR_02:master":
        pv.sb_ref_gallery.setCurrentRow(i)
wait(50)
pv.sb_versions.setCurrentIndex(1); pv._sb_choose_version(); wait(200)
pv.sb_ref_gallery.setCurrentRow([pv.sb_ref_gallery.item(i).data(Qt.UserRole)["slot"] for i in range(pv.sb_ref_gallery.count())].index("char:CHAR_02:master"))
wait(50)
print("after choose: versions", [pv.sb_versions.itemText(i) for i in range(pv.sb_versions.count())])
pv._sb_accept(True); wait(300)
print("after single accept: started", started, "| activity:", pv.activity.text()[:120])
pv._sb_accept_valid(); wait(300)
print("after accept-valid: activity:", pv.activity.text()[:140])
print("started:", started)
print("format:", repr(pv.progress.format()))
ia = json.loads(fa.read_text(encoding="utf-8"))
for k in REFS:
    s = ia["slots"][k]; im = ia["images"][s["chosen"]]
    print(" ", k, s["accepted"], s["chosen"], im["path"], (sim / im["path"]).exists())
print("png count", len(list((sim / "assets").rglob("*_master_v00*.png"))))
# accept on a frame without image must be refused
pv.sb_tabs.setCurrentIndex(1); pv.sb_gallery.setCurrentRow(0); wait(50)
print("frame sel", pv._sb_cur()["slot"], "accept enabled:", pv.sb_image_actions[4].isEnabled(), "| preview:", pv.sb_preview.text()[:90])
try:
    pv.orch.accept_images([pv._sb_cur()["slot"]])
    print("ACCEPTED EMPTY (bug)")
except ValueError as e:
    print("refused:", e)
