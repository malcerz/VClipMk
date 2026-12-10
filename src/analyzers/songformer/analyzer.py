import json
import shlex
import subprocess
import time
import uuid
from pathlib import Path

import soundfile as sf

from src import paths
from src.audio.io import decode_audio
from src.gpu.monitor import global_vram, wait_vram_release

ROOT = Path(__file__).resolve().parents[3]
ENV_WSL = paths.WSL_ROOT + '/environments/songformer/bin/python'
WORKER_WSL = paths.WSL_ROOT + '/src/analyzers/songformer/wsl_worker.py'
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)


def _wsl(cmd, **kw):
    from src.process_utils import silent_run
    return silent_run(['wsl.exe', '-d', 'Ubuntu', '--', 'bash', '-lc', paths.wsl_exports() + cmd], capture_output=True, text=True,
                      encoding='utf-8', errors='replace', log_module='songformer', **kw)


def linux_pid_alive(pid):
    return _wsl(f'kill -0 {int(pid)} 2>/dev/null').returncode == 0


def analyze(audio, cancelled=lambda: False, report=None):
    """Run SongFormer inside WSL2. ``cancelled`` is polled while inference runs;
    on cancel the Linux process is killed by PID (killing wsl.exe alone does not
    stop the Linux process) and its exit is verified."""
    report = report if report is not None else {}
    check = _wsl(f'test -x {shlex.quote(ENV_WSL)}')
    if check.returncode:
        raise RuntimeError('SongFormer WSL venv is not installed; run scripts/setup_songformer_wsl.sh.')
    decoded = decode_audio(audio.path, sr=24000)
    wav = ROOT / 'temp' / (audio.sha256 + '_songformer.wav')
    sf.write(wav, decoded.samples, decoded.sr)
    out = ROOT / 'temp' / (audio.sha256 + '_songformer.json')
    token = uuid.uuid4().hex[:10]
    pidfile = ROOT / 'temp' / f'songformer_{token}.pid'
    if out.exists():
        out.unlink()
    args = [ENV_WSL, WORKER_WSL, paths.WSL_ROOT + '/temp/' + wav.name, paths.WSL_ROOT + '/temp/' + out.name,
            paths.WSL_ROOT + '/temp/' + pidfile.name]
    baseline = global_vram()
    started = time.perf_counter()
    # P3.0: every Linux cache / temp / pip / CUDA / matplotlib path points to /mnt/j/VClipMk
    from src.process_utils import silent_popen, stream_pipe
    proc = silent_popen(['wsl.exe', '-d', 'Ubuntu', '--', 'bash', '-lc', paths.wsl_exports() + ' '.join(map(shlex.quote, args))],
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8',
                        errors='replace', log_module='songformer', log_cmd=True, log_level='INFO')
    out_lines, err_lines = [], []
    t_out = stream_pipe(proc.stdout, log_module='songformer', level='DEBUG', collect=out_lines, max_collect=400)
    t_err = stream_pipe(proc.stderr, log_module='songformer', level='WARNING', collect=err_lines, max_collect=400)
    cancel_info = None
    report['phase_file'] = str(pidfile) + '.phase'
    while proc.poll() is None:
        if cancelled():
            t0 = time.perf_counter()
            phase_file = Path(str(pidfile) + '.phase')
            phase_at_cancel = phase_file.read_text().strip() if phase_file.exists() else None
            linux_pid = None
            for _ in range(50):
                if pidfile.exists() and pidfile.read_text().strip():
                    linux_pid = int(pidfile.read_text().strip())
                    break
                time.sleep(0.1)
            if linux_pid:
                _wsl(f'kill -TERM {linux_pid}; sleep 2; kill -0 {linux_pid} 2>/dev/null && kill -KILL {linux_pid}; true')
            proc.kill()
            proc.wait(timeout=15)
            alive = linux_pid_alive(linux_pid) if linux_pid else None
            cancel_info = {'phase_at_cancel': phase_at_cancel, 'linux_pid': linux_pid, 'linux_process_alive_after_cancel': alive,
                           'cancel_seconds': round(time.perf_counter() - t0, 3),
                           'cancelled_after_seconds': round(t0 - started, 3)}
            break
        time.sleep(0.1)
    t_out.join(timeout=3)
    t_err.join(timeout=3)
    stdout = '\n'.join(out_lines) if cancel_info is None else ''
    stderr = '\n'.join(err_lines) if cancel_info is None else ''
    release = wait_vram_release(-1, baseline['used_bytes'] if baseline else None, timeout=30)
    report.update({'wall_seconds': round(time.perf_counter() - started, 3), 'exit_code': proc.returncode,
                   'vram_release_global': release, 'cancel': cancel_info,
                   'global_vram_before_bytes': baseline['used_bytes'] if baseline else None,
                   'note': 'Proces WSL2 nie jest widoczny w NVML hosta per PID; zwolnienie oceniane globalnym VRAM.'})
    for f in (pidfile, Path(str(pidfile) + '.phase')):
        try:
            f.unlink()
        except OSError:
            pass
    if cancel_info:
        err = InterruptedError('Analiza anulowana przez użytkownika (SongFormer/WSL2).')
        err.process_report = report
        raise err
    if proc.returncode:
        raise RuntimeError(f'SongFormer WSL failed: {(stderr or stdout or "no diagnostic output")[-3000:]}')
    payload = json.loads(out.read_text(encoding='utf-8'))
    raw = payload['result']
    segments = raw if isinstance(raw, list) else raw.get('segments', raw.get('sections', [])) if isinstance(raw, dict) else []
    sections = []
    for i, item in enumerate(segments):
        if not isinstance(item, dict):
            continue
        a = float(item.get('start', item.get('start_time', 0)))
        b = float(item.get('end', item.get('end_time', a)))
        sections.append({'index': i + 1, 'start': a, 'end': b, 'duration': max(0, b - a),
                         'label': item.get('label', item.get('tag', item.get('name', 'unknown'))),
                         'confidence': item.get('confidence'), 'source': 'SongFormer'})
    return {'source': 'SongFormer', 'sections': sections, 'raw_output': None if sections else str(raw),
            'benchmark': {**payload['benchmark'], 'process': report}}
