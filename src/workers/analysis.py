import traceback
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from src.pipeline import Pipeline


class AnalysisWorker(QThread):
    """Runs the pipeline off the GUI thread. GPU models themselves run in
    separate worker processes started by the pipeline."""
    progress = Signal(str, int)
    finished_result = Signal(dict)
    failed = Signal(str)
    log_line = Signal(str)

    def __init__(self, path, engines, precision='auto', fields=None, detailed_segments=False, segment_ids=None,
                 sections_override=None, cold=False, understanding_mode=None):
        super().__init__()
        self.path = Path(path)
        self.engines = engines
        self.precision = precision
        self.detailed_segments = detailed_segments
        self.fields = fields
        self.segment_ids = segment_ids
        self.sections_override = sections_override
        self.cold = cold
        self.understanding_mode = understanding_mode
        self.cancel_requested = False

    def cancel(self):
        self.cancel_requested = True

    def run(self):
        try:
            pipe = Pipeline(self.path, self.engines, self.precision, self.detailed_segments, self.fields,
                            self.segment_ids, self.sections_override, self.cold,
                            progress=lambda s, p: self.progress.emit(s, p),
                            cancelled=lambda: self.cancel_requested, log=lambda s: self.log_line.emit(s),
                            understanding_mode=self.understanding_mode)
            self.finished_result.emit(pipe.run())
        except InterruptedError as e:
            self.failed.emit(str(e))
        except Exception as e:
            self.failed.emit(str(e) + '\n' + traceback.format_exc())
