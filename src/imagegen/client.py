"""ComfyUI HTTP + WebSocket client (stdlib only: the VClipMk main environment
is not modified in P4).

Covers what VClipMk needs from the ComfyUI API: queue a prompt (API-format
graph), follow progress over the WebSocket (``progress``, ``executing``,
``executed``, ``execution_error``, ``execution_interrupted``, latent previews
as binary frames), fetch history and output images, upload input images,
interrupt / delete queued prompts, list nodes and models, system stats.
"""
import base64
import hashlib
import json
import os
import socket
import struct
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid


class ComfyError(RuntimeError):
    def __init__(self, message, details=None):
        super().__init__(message)
        self.details = details or {}


class Interrupted(ComfyError):
    pass


# ------------------------------------------------------------------ minimal RFC 6455 client
class WebSocket:
    def __init__(self, host, port, path, timeout=5.0):
        self.sock = socket.create_connection((host, port), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        req = (f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
               f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n")
        self.sock.sendall(req.encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ComfyError("WebSocket: połączenie zamknięte podczas negocjacji")
            head += chunk
        head, self._buf = head.split(b"\r\n\r\n", 1)
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise ComfyError("WebSocket: serwer odrzucił połączenie: " + head[:200].decode(errors="replace"))
        accept = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
        if accept.encode() not in head:
            raise ComfyError("WebSocket: niepoprawny Sec-WebSocket-Accept")

    def _read(self, n):
        while len(self._buf) < n:
            chunk = self.sock.recv(max(65536, n - len(self._buf)))
            if not chunk:
                raise ConnectionError("WebSocket zamknięty")
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def _send(self, opcode, payload=b""):
        mask = os.urandom(4)
        n = len(payload)
        head = bytes([0x80 | opcode])
        if n < 126:
            head += bytes([0x80 | n])
        elif n < 65536:
            head += bytes([0x80 | 126]) + struct.pack("!H", n)
        else:
            head += bytes([0x80 | 127]) + struct.pack("!Q", n)
        self.sock.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))

    def recv(self, timeout=None):
        """Next message: ('text', str) | ('binary', bytes); None on timeout."""
        self.sock.settimeout(timeout)
        frags, op0 = [], None
        try:
            while True:
                b1, b2 = self._read(2)
                fin, op = b1 & 0x80, b1 & 0x0F
                n = b2 & 0x7F
                if n == 126:
                    n = struct.unpack("!H", self._read(2))[0]
                elif n == 127:
                    n = struct.unpack("!Q", self._read(8))[0]
                mask = self._read(4) if b2 & 0x80 else None
                data = self._read(n)
                if mask:
                    data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
                if op == 0x9:
                    self._send(0xA, data)
                    continue
                if op == 0xA:
                    continue
                if op == 0x8:
                    raise ConnectionError("WebSocket zamknięty przez serwer")
                if op in (0x1, 0x2):
                    op0 = op
                frags.append(data)
                if fin:
                    payload = b"".join(frags)
                    return ("text", payload.decode("utf-8", "replace")) if op0 == 0x1 else ("binary", payload)
        except socket.timeout:
            if frags:
                raise
            return None

    def close(self):
        try:
            self._send(0x8, struct.pack("!H", 1000))
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


# ------------------------------------------------------------------ API client
class ComfyClient:
    def __init__(self, base="http://127.0.0.1:8189", client_id=None):
        self.base = base.rstrip("/")
        u = urllib.parse.urlparse(self.base)
        self.host, self.port = u.hostname, u.port or 80
        self.client_id = client_id or uuid.uuid4().hex
        self._ws = None
        self._object_info = None

    # ----------------------------------------------------------- HTTP
    def _req(self, method, path, data=None, headers=None, timeout=60, raw=False):
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = r.read()
        except urllib.error.HTTPError as e:
            body = e.read()
            try:
                det = json.loads(body)
            except ValueError:
                det = {"body": body[:2000].decode(errors="replace")}
            raise ComfyError(f"ComfyUI {method} {path}: HTTP {e.code}", det) from None
        return body if raw else (json.loads(body) if body else None)

    def get(self, path, **kw):
        return self._req("GET", path, **kw)

    def post(self, path, payload=None, **kw):
        return self._req("POST", path, data=json.dumps(payload or {}).encode(), headers={"Content-Type": "application/json"}, **kw)

    def system_stats(self):
        return self.get("/system_stats")

    def object_info(self, refresh=False):
        if self._object_info is None or refresh:
            self._object_info = self.get("/object_info", timeout=120)
        return self._object_info

    def models(self, folder):
        return self.get(f"/models/{folder}")

    def missing_nodes(self, graph):
        info = self.object_info()
        return sorted({n["class_type"] for n in graph.values() if n["class_type"] not in info})

    def queue(self):
        return self.get("/queue")

    def history(self, prompt_id):
        return (self.get(f"/history/{prompt_id}") or {}).get(prompt_id)

    def interrupt(self, prompt_id=None):
        return self.post("/interrupt", {"prompt_id": prompt_id} if prompt_id else {})

    def delete_queued(self, prompt_ids):
        return self.post("/queue", {"delete": list(prompt_ids)})

    def clear_queue(self):
        return self.post("/queue", {"clear": True})

    def free(self, unload=True):
        return self.post("/free", {"unload_models": unload, "free_memory": True})

    def upload_image(self, path, name=None, overwrite=True, subfolder="vclipmk"):
        name = name or os.path.basename(path)
        with open(path, "rb") as f:
            content = f.read()
        boundary = uuid.uuid4().hex
        parts = []
        for k, v in (("overwrite", "true" if overwrite else "false"), ("subfolder", subfolder), ("type", "input")):
            parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode())
        parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"image\"; filename=\"{name}\"\r\n"
                     f"Content-Type: image/png\r\n\r\n".encode() + content + b"\r\n")
        parts.append(f"--{boundary}--\r\n".encode())
        r = self._req("POST", "/upload/image", data=b"".join(parts),
                      headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        return f"{r['subfolder']}/{r['name']}" if r.get("subfolder") else r["name"]

    def upload_audio(self, path, name=None, overwrite=True, subfolder="vclipmk"):
        """Upload an audio file into ComfyUI input directory (for LoadAudio)."""
        name = name or os.path.basename(path)
        with open(path, "rb") as f:
            content = f.read()
        ext = os.path.splitext(name)[1].lower()
        ctype = {".wav": "audio/wav", ".mp3": "audio/mpeg", ".flac": "audio/flac", ".ogg": "audio/ogg"}.get(ext, "application/octet-stream")
        boundary = uuid.uuid4().hex
        parts = []
        for k, v in (("overwrite", "true" if overwrite else "false"), ("subfolder", subfolder), ("type", "input")):
            parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode())
        parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"image\"; filename=\"{name}\"\r\n"
                     f"Content-Type: {ctype}\r\n\r\n".encode() + content + b"\r\n")
        parts.append(f"--{boundary}--\r\n".encode())
        r = self._req("POST", "/upload/image", data=b"".join(parts),
                      headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        return f"{r['subfolder']}/{r['name']}" if r.get("subfolder") else r["name"]

    def image_bytes(self, filename, subfolder="", type_="output"):
        q = urllib.parse.urlencode({"filename": filename, "subfolder": subfolder, "type": type_})
        return self.get(f"/view?{q}", raw=True, timeout=180)

    def file_bytes(self, filename, subfolder="", type_="output"):
        return self.image_bytes(filename, subfolder=subfolder, type_=type_)

    # ----------------------------------------------------------- WebSocket + run
    def ws(self):
        if self._ws is None:
            self._ws = WebSocket(self.host, self.port, f"/ws?clientId={self.client_id}")
        return self._ws

    def close(self):
        if self._ws is not None:
            self._ws.close()
            self._ws = None

    def submit(self, graph, extra=None):
        payload = {"prompt": graph, "client_id": self.client_id}
        if extra:
            payload["extra_data"] = extra
        r = self.post("/prompt", payload)
        if r.get("node_errors"):
            raise ComfyError("ComfyUI odrzucił workflow", r["node_errors"])
        return r["prompt_id"]

    def run(self, graph, on_progress=None, on_preview=None, cancel=None, timeout=1800):
        """Queue ``graph`` and wait for it. Returns (prompt_id, history, timings).
        ``cancel()`` → interrupt + Interrupted. Execution errors → ComfyError."""
        ws = self.ws()
        t0 = time.perf_counter()
        pid = self.submit(graph)
        timings = {"queued_at": t0, "started": None, "nodes": {}}
        current = None
        node_t = None
        while True:
            if cancel is not None and cancel():
                try:
                    self.interrupt(pid)
                    self.delete_queued([pid])
                finally:
                    pass
                raise Interrupted("Generowanie anulowane", {"prompt_id": pid})
            if time.perf_counter() - t0 > timeout:
                self.interrupt(pid)
                raise ComfyError(f"Przekroczono limit czasu {timeout} s", {"prompt_id": pid})
            msg = ws.recv(timeout=0.5)
            if msg is None:
                continue
            kind, data = msg
            if kind == "binary":
                if on_preview and len(data) > 8:
                    on_preview(data[8:])  # 4 B event type + 4 B image format, then JPEG/PNG
                continue
            m = json.loads(data)
            t, d = m.get("type"), m.get("data") or {}
            if d.get("prompt_id") not in (None, pid):
                continue
            if t == "execution_start":
                timings["started"] = time.perf_counter()
            elif t == "executing":
                now = time.perf_counter()
                if current is not None and node_t is not None:
                    timings["nodes"][current] = timings["nodes"].get(current, 0) + now - node_t
                current, node_t = d.get("node"), now
                if d.get("node") is None:
                    break
                if on_progress:
                    on_progress({"node": d.get("node"), "class_type": graph.get(d.get("node"), {}).get("class_type")})
            elif t == "progress":
                if on_progress:
                    on_progress({"node": d.get("node"), "value": d.get("value"), "max": d.get("max"),
                                 "class_type": graph.get(str(d.get("node")), {}).get("class_type")})
            elif t == "execution_success":
                now = time.perf_counter()
                if current is not None and node_t is not None:
                    timings["nodes"][current] = timings["nodes"].get(current, 0) + now - node_t
                    current = None
                break
            elif t == "execution_error":
                raise ComfyError(f"Błąd węzła {d.get('node_type')}: {d.get('exception_message', '').strip()[:500]}", d)
            elif t == "execution_interrupted":
                raise Interrupted("Przerwano wykonanie", d)
        timings["total"] = time.perf_counter() - t0
        timings["queue_wait"] = (timings["started"] or t0) - t0
        hist = None
        for _ in range(40):
            hist = self.history(pid)
            if hist and hist.get("outputs") is not None:
                break
            time.sleep(0.1)
        if hist and (hist.get("status") or {}).get("status_str") == "error":
            raise ComfyError("ComfyUI zgłosił błąd wykonania", hist.get("status"))
        return pid, hist, timings

    def output_images(self, hist):
        out = []
        for node_id, o in (hist or {}).get("outputs", {}).items():
            for im in o.get("images") or []:
                out.append({"node": node_id, **im, "bytes": self.image_bytes(im["filename"], im.get("subfolder", ""), im.get("type", "output"))})
        return out

    def output_videos(self, hist, fetch_bytes=True):
        """Return saved video descriptors from ComfyUI SaveVideo / PreviewVideo outputs."""
        out = []
        for node_id, o in (hist or {}).get("outputs", {}).items():
            seen = set()
            for key in ("videos", "gifs", "images"):
                for item in o.get(key) or []:
                    fn = item.get("filename") or ""
                    if not fn.lower().endswith((".mp4", ".webm", ".mov", ".mkv", ".avi")):
                        continue
                    sig = (node_id, item.get("subfolder", ""), fn, item.get("type", "output"))
                    if sig in seen:
                        continue
                    seen.add(sig)
                    rec = {"node": node_id, **item}
                    if fetch_bytes:
                        rec["bytes"] = self.file_bytes(fn, item.get("subfolder", ""), item.get("type", "output"))
                    out.append(rec)
        return out
