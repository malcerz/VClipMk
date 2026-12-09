from PySide6.QtWidgets import *
from PySide6.QtCore import Qt, QUrl, QSignalBlocker, QRunnable, QThreadPool, QObject, Signal
from PySide6.QtGui import QColor
from PySide6.QtMultimedia import QMediaPlayer, QAudioOutput
import pyqtgraph as pg, json, os, sys, time
from pathlib import Path
from src import __version__, paths
from src.audio.io import inspect_audio, SUPPORTED
from src.audio import metronome
from src.workers.analysis import AnalysisWorker
from src.project.result import export
from src.analyzers.segments import segment_stats
from src.analyzers import cut_candidates as cutmod

ROOT = Path(__file__).resolve().parents[2]
DARK = 'QMainWindow,QWidget {background:#15171c;color:#e8eaf0;font:10pt "Segoe UI";} QLineEdit,QComboBox,QTableWidget,QTextEdit {background:#20232b;border:1px solid #363b46;padding:6px;color:#f5f6fa;} QPushButton {background:#343a48;border:0;border-radius:6px;padding:8px 13px;color:white;} QPushButton:hover {background:#48516a;} QPushButton:checked {background:#2d78c8;} QPushButton:disabled {color:#7b8190;} QTabBar::tab {padding:9px 16px;} QProgressBar {height:13px;border:0;background:#292d35;text-align:center;} QProgressBar::chunk {background:#69b5ff;} QHeaderView::section {background:#242832;padding:5px;border:0;} QGroupBox {border:1px solid #2c313c;border-radius:6px;margin-top:14px;padding-top:6px;} QGroupBox::title {subcontrol-origin:margin;left:8px;color:#9fb3c8;}'
LIGHT = 'QMainWindow,QWidget {background:#f4f6fa;color:#1b2230;font:10pt "Segoe UI";} QLineEdit,QComboBox,QTableWidget,QTextEdit {background:white;border:1px solid #ccd3de;padding:6px;color:#151a22;} QPushButton {background:#e2e8f2;border:0;border-radius:6px;padding:8px 13px;color:#111;} QPushButton:checked {background:#2d78c8;color:white;} QTabBar::tab {padding:9px 16px;} QProgressBar {height:13px;background:#d9e0eb;} QProgressBar::chunk {background:#2d78c8;} QGroupBox {border:1px solid #ccd3de;border-radius:6px;margin-top:14px;padding-top:6px;} QGroupBox::title {subcontrol-origin:margin;left:8px;}'
TYPE_COLORS = {'intro': '#5aa9e6', 'verse': '#70c1b3', 'chorus': '#f28f3b', 'pre-chorus': '#e9c46a', 'bridge': '#c77dff',
               'inst': '#e5989b', 'instrumental': '#e5989b', 'solo': '#ff6b6b', 'outro': '#8d99ae', 'silence': '#4a4e69',
               'break': '#9d8189'}
CUT_COLORS = {'beat': '#ffb14d', 'downbeat': '#ef5c75', 'strong_accent': '#ffd166', 'segment_boundary': '#ffffff',
              'dynamic_change': '#06d6a0', 'character_change': '#c77dff'}
TR = {
    'PL': {'duration': 'Czas trwania', 'bpm': 'BPM', 'meter': 'Metrum', 'key': 'Tonacja', 'genre': 'Gatunek', 'none': 'Brak wyniku',
           'fields': {'genre': 'Gatunki i podgatunki', 'mood': 'Klimat i emocje', 'instruments': 'Instrumenty', 'vocals': 'Wokal',
                      'production': 'Charakter produkcji', 'dynamics': 'Dynamika', 'summary': 'Opis muzyki'},
           'seg_fields': {'description': 'Opis muzyczny', 'mood': 'Klimat', 'vocals': 'Wokal', 'instruments': 'Dominujące instrumenty',
                          'intensity': 'Zmiany intensywności'},
           'no_translation': '[EN — brak tłumaczenia Qwen]', 'visual': 'Rekomendacje wizualne (Qwen — sugestia, nie wynik analizy)',
           'aesthetic': 'Estetyka', 'pace': 'Tempo montażu', 'shots': 'Długość ujęć', 'lighting': 'Oświetlenie', 'camera': 'Ruch kamery',
           'character': 'Charakter utworu', 'palette': 'Paleta kolorów', 'no_qwen': 'Rekomendacje pojawią się po analizie Qwen.',
           'trend': {'rising': 'narastająca', 'falling': 'opadająca', 'stable': 'stabilna'}},
    'EN': {'duration': 'Duration', 'bpm': 'BPM', 'meter': 'Meter', 'key': 'Key', 'genre': 'Genre', 'none': 'No result',
           'fields': {'genre': 'Genre and subgenres', 'mood': 'Mood and emotion', 'instruments': 'Instruments', 'vocals': 'Vocals',
                      'production': 'Production', 'dynamics': 'Dynamics', 'summary': 'Music description'},
           'seg_fields': {'description': 'Musical description', 'mood': 'Mood', 'vocals': 'Vocals', 'instruments': 'Dominant instruments',
                          'intensity': 'Intensity changes'},
           'no_translation': '', 'visual': 'Visual recommendations (Qwen — suggestion, not analysis)', 'aesthetic': 'Aesthetic',
           'pace': 'Editing pace', 'shots': 'Shot length', 'lighting': 'Lighting', 'camera': 'Camera movement', 'character': 'Track character',
           'palette': 'Colour palette', 'no_qwen': 'Recommendations appear after the Qwen step.',
           'trend': {'rising': 'rising', 'falling': 'falling', 'stable': 'stable'}},
}
STATUS_PL = {'success': 'OK', 'partial': 'częściowy', 'failed': 'błąd', 'skipped': 'pominięty', 'unavailable': 'niedostępny',
             'available': 'OK', 'skipped_silent': 'pominięty (cisza)', 'not_analyzed': 'nie analizowano', 'not_requested': 'nie zlecono'}


def type_color(label):
    label = str(label or '').lower()
    if label in TYPE_COLORS:
        return TYPE_COLORS[label]
    return ['#5aa9e6', '#f28f3b', '#70c1b3', '#c77dff', '#f2cc8f'][sum(map(ord, label)) % 5]


def fmt_time(s):
    return f"{int(s // 60)}:{s % 60:05.2f}"


def key_label(key, lang):
    """'A major' -> 'A-dur', 'F# minor' -> 'fis-moll' style Polish names (EN unchanged)."""
    if not key or lang != 'PL':
        return key
    parts = str(key).split()
    if len(parts) != 2 or parts[1] not in ('major', 'minor'):
        return key
    note = parts[0].replace('#', 'is').replace('b', 'es') if len(parts[0]) > 1 else parts[0]
    note = {'Eses': 'Es', 'Aes': 'As', 'Bes': 'B', 'Ees': 'Es'}.get(note, note)
    return f"{note}-dur" if parts[1] == 'major' else f"{note.lower()}-moll"


def mb(x):
    return f"{x / 1024 ** 2:,.0f} MB".replace(',', ' ') if isinstance(x, (int, float)) and x else '—'


class _Signals(QObject):
    done = Signal(object)
    error = Signal(str)


class Job(QRunnable):
    def __init__(self, fn):
        super().__init__()
        self.fn = fn
        self.signals = _Signals()

    def run(self):
        try:
            self.signals.done.emit(self.fn())
        except Exception as e:
            self.signals.error.emit(str(e))


class Swatch(QLabel):
    def __init__(self, hexcode, caption=''):
        super().__init__()
        c = QColor(hexcode)
        fg = '#000' if c.lightness() > 140 else '#fff'
        self.setText(f"{hexcode}\n{caption}" if caption else hexcode)
        self.setAlignment(Qt.AlignCenter)
        self.setMinimumSize(92, 54)
        self.setWordWrap(True)
        self.setStyleSheet(f'background:{hexcode};color:{fg};border-radius:6px;padding:4px;font-size:8pt;')


def clear_layout(layout):
    while layout.count():
        item = layout.takeAt(0)
        if item.widget():
            item.widget().deleteLater()


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f'VClipMk — Generator teledysków {__version__}')
        self._initial_size()
        self.setAcceptDrops(True)
        self.result = None
        self.worker = None
        self.current = ''
        self.lang = 'PL'
        self.monitor_mode = 'original'
        self.segment_stop_at = None
        self.selected_segment = None
        self.retrying_fields = None
        self.pool = QThreadPool()
        self.setStyleSheet(DARK)
        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.player.setAudioOutput(self.audio)
        self.player.positionChanged.connect(self.sync_cursor)
        self.player.durationChanged.connect(lambda _: self.sync_cursor(self.player.position()))
        self.media_duration = 0
        root = QWidget()
        lay = QVBoxLayout(root)
        self.setCentralWidget(root)
        top = QHBoxLayout()
        self.file = QLineEdit()
        self.file.setPlaceholderText('Upuść plik audio albo wybierz…')
        self.file.setReadOnly(True)
        pick = QPushButton('Wybierz plik')
        pick.clicked.connect(self.pick)
        top.addWidget(self.file, 1)
        top.addWidget(pick)
        self.info = QLabel('')
        top.addWidget(self.info)
        top.addSpacing(16)
        top.addWidget(QLabel('Język wyników'))
        self.lang_buttons = {}
        group = QButtonGroup(self)
        for code in ('PL', 'EN'):
            b = QPushButton(code)
            b.setCheckable(True)
            b.setChecked(code == 'PL')
            b.setMinimumWidth(48)
            b.clicked.connect(lambda _, c=code: self.set_language(c))
            group.addButton(b)
            self.lang_buttons[code] = b
            top.addWidget(b)
        lay.addLayout(top)
        row = QHBoxLayout()
        self.mode = QComboBox()
        self.mode.addItems(['Szybka', 'Pełna', 'Własna'])
        row.addWidget(QLabel('Tryb'))
        row.addWidget(self.mode)
        row.addWidget(QLabel('Analizator'))
        self.analyzer_mode = QComboBox()
        self.analyzer_mode.addItem('Automatyczny', 'auto')
        self.analyzer_mode.addItem('ACE-Step — szybka analiza', 'acestep')
        self.analyzer_mode.addItem('Music Flamingo — szczegółowa analiza', 'music_flamingo')
        row.addWidget(self.analyzer_mode)
        row.addWidget(QLabel('Precyzja Music Flamingo'))
        self.precision = QComboBox()
        for label, data in [('NF4 4-bit (domyślna)', 'auto'), ('INT8 8-bit', '8-bit'), ('BF16', 'bf16'), ('CPU', 'cpu')]:
            self.precision.addItem(label, data)
        row.addWidget(self.precision)
        self.custom_checks = {}
        for name in ('Beat This!', 'Librosa', 'SongFormer', 'Music Flamingo', 'Qwen'):
            c = QCheckBox('Qwen3.5 (PL + wizualne)' if name == 'Qwen' else name)
            c.setChecked(name in ('Beat This!', 'Librosa'))
            self.custom_checks[name] = c
            row.addWidget(c)
        self.detailed = QCheckBox('Szczegółowa analiza segmentów')
        self.detailed.setToolTip('Music Flamingo analizuje rzeczywisty fragment audio każdego segmentu (model ładowany raz).')
        row.addWidget(self.detailed)
        self.mode.currentTextChanged.connect(self.apply_mode)
        for check in list(self.custom_checks.values()) + [self.detailed]:
            check.toggled.connect(lambda _: self.mode.setCurrentText('Własna'))
        self.analyze_btn = QPushButton('Analizuj')
        self.analyze_btn.clicked.connect(self.start)
        row.addWidget(self.analyze_btn)
        self.cancel_btn = QPushButton('Anuluj')
        self.cancel_btn.clicked.connect(self.cancel)
        self.cancel_btn.setEnabled(False)
        row.addWidget(self.cancel_btn)
        self.theme = QPushButton('Jasny motyw')
        self.theme.clicked.connect(self.toggle_theme)
        row.addWidget(self.theme)
        lay.addLayout(row)
        self.status = QLabel('Gotowy')
        self.progress = QProgressBar()
        lay.addWidget(self.status)
        lay.addWidget(self.progress)
        playback = QHBoxLayout()
        self.play = QPushButton('▶')
        self.play.clicked.connect(self.play_pause)
        playback.addWidget(self.play)
        stop = QPushButton('■')
        stop.clicked.connect(self.stop_playback)
        playback.addWidget(stop)
        self.seek = QSlider(Qt.Horizontal)
        self.seek.sliderMoved.connect(self.player.setPosition)
        playback.addWidget(self.seek, 1)
        self.clock = QLabel('0:00 / 0:00')
        playback.addWidget(self.clock)
        playback.addWidget(QLabel('Odsłuch'))
        self.monitor = QComboBox()
        for key, label in metronome.MODES.items():
            self.monitor.addItem(label, key)
        self.monitor.setToolTip('Kliki są wstawiane do ścieżki PCM z dokładnością do próbki (bez timerów GUI).')
        self.monitor.currentIndexChanged.connect(self.change_monitor)
        playback.addWidget(self.monitor)
        self.vol = QSlider(Qt.Horizontal)
        self.vol.setMaximumWidth(110)
        self.vol.setRange(0, 100)
        self.vol.setValue(75)
        self.vol.valueChanged.connect(lambda v: self.audio.setVolume(v / 100))
        playback.addWidget(QLabel('Głośność'))
        playback.addWidget(self.vol)
        lay.addLayout(playback)
        self.tabs = QTabWidget()
        lay.addWidget(self.tabs, 1)
        self.make_summary()
        self.make_rhythm()
        self.make_structure()
        self.make_lyrics()
        self.make_director()
        self.make_images()
        self.make_video()
        self.make_editing()
        self.make_dsp()
        self.make_models()
        self.make_bench()
        self.make_log()
        self.make_model_manager()
        self.log(f'VClipMk {__version__} — modele GPU działają w osobnych procesach; wyniki analizy i sugestie kreatywne są rozdzielone.')
        self.setup_modes()

    # ---------------------------------------------------------------- setup
    def _initial_size(self):
        """1.0.2: start size fits the available screen area (Windows DPI scaling included); never larger than it.
        VCLIPMK_GEOMETRY=WxH: process-only override used by the window-size checks."""
        from PySide6.QtGui import QGuiApplication
        g = QGuiApplication.primaryScreen().availableGeometry()
        want = os.environ.get('VCLIPMK_GEOMETRY')
        if want and 'x' in want:
            w, h = (int(x) for x in want.lower().split('x', 1))
            self.resize(w, h)
            self.move(g.x(), g.y())
            return
        w, h = min(1480, g.width() - 16), min(960, g.height() - 40)
        self.resize(w, h)
        self.move(g.x() + (g.width() - w) // 2, g.y() + max(0, (g.height() - h) // 2 - 10))
        if g.width() < 1500 or g.height() < 900:
            self.setWindowState(Qt.WindowMaximized)

    def apply_mode(self, mode):
        if mode == 'Własna':
            return
        for name, check in self.custom_checks.items():
            with QSignalBlocker(check):
                check.setChecked(mode == 'Pełna' or name in ('Beat This!', 'Librosa'))
        with QSignalBlocker(self.detailed):
            self.detailed.setChecked(mode == 'Pełna')

    def set_language(self, code):
        self.lang = code
        for c, b in self.lang_buttons.items():
            b.setChecked(c == code)
        self.refresh_summary()
        self.fill_segment_table()
        self.show_segment_detail()

    def t(self, key):
        return TR[self.lang][key]

    def make_summary(self):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(12)
        top = QHBoxLayout()
        self.metrics = {}
        self.metric_boxes = {}
        for key in ('duration', 'bpm', 'meter', 'key', 'genre'):
            card = QGroupBox(TR['PL'][key])
            box = QVBoxLayout(card)
            value = QLabel('—')
            value.setWordWrap(True)
            value.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            value.setStyleSheet('font-size: 15pt; font-weight: 600;')
            box.addWidget(value)
            top.addWidget(card, 1)
            self.metrics[key] = value
            self.metric_boxes[key] = card
        layout.addLayout(top)
        self.engine_status = QLabel()
        self.engine_status.setWordWrap(True)
        layout.addWidget(self.engine_status)
        self.character = QGroupBox(TR['PL']['character'])
        cv = QVBoxLayout(self.character)
        self.character_text = QLabel('—')
        self.character_text.setWordWrap(True)
        cv.addWidget(self.character_text)
        layout.addWidget(self.character)
        grid = QGridLayout()
        self.answer_labels, self.retry_buttons, self.answer_boxes = {}, {}, {}
        for i, field in enumerate(TR['PL']['fields']):
            card = QGroupBox(TR['PL']['fields'][field])
            box = QVBoxLayout(card)
            value = QLabel('Brak wyniku')
            value.setTextFormat(Qt.PlainText)
            value.setWordWrap(True)
            value.setTextInteractionFlags(Qt.TextSelectableByMouse)
            box.addWidget(value)
            retry = QPushButton('Ponów to pole')
            retry.setEnabled(False)
            retry.clicked.connect(lambda _, key=field: self.start(fields=[key]))
            box.addWidget(retry)
            self.answer_labels[field] = value
            self.retry_buttons[field] = retry
            self.answer_boxes[field] = card
            grid.addWidget(card, i // 2, i % 2)
        layout.addLayout(grid)
        self.visual_box = QGroupBox(TR['PL']['visual'])
        vv = QVBoxLayout(self.visual_box)
        self.palette_row = QHBoxLayout()
        vv.addLayout(self.palette_row)
        self.visual_text = QLabel(TR['PL']['no_qwen'])
        self.visual_text.setWordWrap(True)
        self.visual_text.setTextFormat(Qt.RichText)
        vv.addWidget(self.visual_text)
        layout.addWidget(self.visual_box)
        for title, attribute in [('Energia (RMS, Librosa)', 'energy_summary'), ('Struktura utworu', 'structure_summary')]:
            chart = pg.PlotWidget(title=title)
            chart.setLabel('bottom', 'Czas', 's')
            chart.setMinimumHeight(150)
            layout.addWidget(chart)
            setattr(self, attribute, chart)
        scroll.setWidget(panel)
        self.tabs.addTab(scroll, 'Podsumowanie')

    def make_rhythm(self):
        w = QWidget()
        v = QVBoxLayout(w)
        self.rhythm = pg.PlotWidget()
        self.rhythm.showGrid(x=True, y=True, alpha=.2)
        self.rhythm.setLabel('bottom', 'Czas', 's')
        self.rhythm.scene().sigMouseClicked.connect(lambda e: self.seek_plot(e, self.rhythm))
        v.addWidget(self.rhythm, 3)
        h = QHBoxLayout()
        self.ibi_plot = pg.PlotWidget(title='Odstępy między beatami [s] w czasie')
        self.ibi_plot.setLabel('bottom', 'Czas', 's')
        h.addWidget(self.ibi_plot, 1)
        self.rhythm_text = QTextEdit()
        self.rhythm_text.setReadOnly(True)
        h.addWidget(self.rhythm_text, 1)
        v.addLayout(h, 2)
        self.tabs.addTab(w, 'Rytm')

    def make_structure(self):
        w = QWidget()
        v = QVBoxLayout(w)
        bar = QHBoxLayout()
        self.show_cuts = QCheckBox('Pokaż kandydatów na punkty cięcia')
        self.show_cuts.setChecked(True)
        self.show_cuts.toggled.connect(lambda _: self.draw_structure(self.result) if self.result else None)
        bar.addWidget(self.show_cuts)
        self.cut_kinds = {}
        for kind, label in [('downbeat', 'takty'), ('strong_accent', 'akcenty'), ('segment_boundary', 'granice'),
                            ('dynamic_change', 'dynamika'), ('character_change', 'charakter'), ('beat', 'beaty')]:
            c = QCheckBox(label)
            c.setChecked(kind != 'beat')
            c.setStyleSheet(f'color:{CUT_COLORS[kind]}')
            c.toggled.connect(lambda _: self.draw_structure(self.result) if self.result else None)
            self.cut_kinds[kind] = c
            bar.addWidget(c)
        bar.addStretch()
        v.addLayout(bar)
        self.timeline = pg.PlotWidget()
        self.timeline.setMaximumHeight(110)
        self.timeline.hideAxis('left')
        self.timeline.setMouseEnabled(x=True, y=False)
        self.timeline.scene().sigMouseClicked.connect(self.timeline_clicked)
        v.addWidget(self.timeline)
        self.structure_energy = pg.PlotWidget()
        self.structure_energy.setLabel('bottom', 'Czas', 's')
        self.structure_energy.setLabel('left', 'Energia / siła')
        self.structure_energy.setXLink(self.timeline)
        self.structure_energy.setMaximumHeight(230)
        self.structure_energy.scene().sigMouseClicked.connect(lambda e: self.seek_plot(e, self.structure_energy))
        v.addWidget(self.structure_energy)
        split = QSplitter(Qt.Horizontal)
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        self.sections = QTableWidget(0, 13)
        self.sections.setHorizontalHeaderLabels(['ID', 'Początek [s]', 'Koniec [s]', 'Typ', 'BPM', 'Metrum', 'Beaty', 'Takty',
                                                 'Energia śr.', 'Energia maks.', 'Dynamika [dB]', 'Trend', 'Klimat'])
        self.sections.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.sections.horizontalHeader().setStretchLastSection(True)
        self.sections.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.sections.setSelectionMode(QAbstractItemView.SingleSelection)
        self.sections.itemSelectionChanged.connect(self.on_segment_selected)
        lv.addWidget(self.sections)
        save = QPushButton('Zapisz korekty granic segmentów (Początek / Koniec / Typ)')
        save.clicked.connect(self.manual_sections)
        lv.addWidget(save)
        split.addWidget(left)
        right = QScrollArea()
        right.setWidgetResizable(True)
        detail = QWidget()
        self.detail_layout = QVBoxLayout(detail)
        self.detail_title = QLabel('Wybierz segment na osi czasu lub w tabeli.')
        self.detail_title.setStyleSheet('font-size:13pt;font-weight:600;')
        self.detail_title.setWordWrap(True)
        self.detail_layout.addWidget(self.detail_title)
        buttons = QHBoxLayout()
        self.play_segment_btn = QPushButton('▶ Odtwórz segment')
        self.play_segment_btn.clicked.connect(self.play_segment)
        self.reanalyze_btn = QPushButton('↻ Ponów analizę segmentu')
        self.reanalyze_btn.clicked.connect(self.reanalyze_segment)
        for b in (self.play_segment_btn, self.reanalyze_btn):
            b.setEnabled(False)
            buttons.addWidget(b)
        self.detail_layout.addLayout(buttons)
        self.detail_text = QLabel('')
        self.detail_text.setWordWrap(True)
        self.detail_text.setTextFormat(Qt.RichText)
        self.detail_text.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.detail_layout.addWidget(self.detail_text)
        self.segment_palette = QHBoxLayout()
        self.detail_layout.addLayout(self.segment_palette)
        self.detail_reco = QLabel('')
        self.detail_reco.setWordWrap(True)
        self.detail_reco.setTextFormat(Qt.RichText)
        self.detail_layout.addWidget(self.detail_reco)
        self.detail_layout.addStretch()
        right.setWidget(detail)
        split.addWidget(right)
        split.setSizes([820, 560])
        v.addWidget(split, 1)
        self.tabs.addTab(w, 'Struktura')

    def make_lyrics(self):
        from src.gui.lyrics_tab import LyricsTab
        self.lyrics_tab = LyricsTab(self)
        self.tabs.addTab(self.lyrics_tab, 'Tekst piosenki')

    def make_director(self):
        from src.gui.director_tab import DirectorTab
        self.director_tab = DirectorTab(self)
        self.tabs.addTab(self.director_tab, 'Reżyser')
        self.tabs.currentChanged.connect(lambda i: self.director_tab.refresh()
                                         if self.tabs.widget(i) is self.director_tab and self.current else None)

    def make_images(self):
        from src.gui.images_tab import ImagesTab
        self.images_tab = ImagesTab(self)
        self.tabs.addTab(self.images_tab, 'Obrazy')
        self.tabs.currentChanged.connect(lambda i: self.images_tab.refresh()
                                         if self.tabs.widget(i) is self.images_tab and self.current else None)

    def make_video(self):
        from src.gui.video_tab import VideoTab
        self.video_tab = VideoTab(self)
        self.tabs.addTab(self.video_tab, 'Wideo')
        self.tabs.currentChanged.connect(lambda i: self.video_tab.refresh()
                                         if self.tabs.widget(i) is self.video_tab and self.current else None)

    def make_editing(self):
        from src.gui.editing_tab import EditingTab
        self.editing_tab = EditingTab(self)
        self.tabs.addTab(self.editing_tab, 'Montaż')
        self.tabs.currentChanged.connect(lambda i: self.editing_tab.refresh()
                                         if self.tabs.widget(i) is self.editing_tab and self.current else None)

    # ---------------------------------------------------------------- P7.1 simple / advanced modes
    def make_model_manager(self):
        from src.gui.clipbank_tab import ClipBankTab
        self.clipbank_tab = ClipBankTab(parent=self, auto_scan_incoming=True)
        self.tabs.addTab(self.clipbank_tab, 'Bank klipów')
        self.tabs.currentChanged.connect(lambda i: self.clipbank_tab.refresh()
                                         if self.tabs.widget(i) is self.clipbank_tab else None)
        from src.gui.models_panel import ModelsPanel
        self.models_panel = ModelsPanel(self)
        self.tabs.addTab(self.models_panel, 'Menedżer modeli')
        self.tabs.currentChanged.connect(lambda i: self.models_panel.refresh()
                                         if self.tabs.widget(i) is self.models_panel else None)

    def setup_modes(self):
        """Header with the mode switch (top right); simple mode = production view only, advanced = all tabs
        with the same production view as the first tab. Both read and write the same project data."""
        from src.gui.production_view import ProductionView
        from src.production import projects as PRJ
        adv = self.takeCentralWidget()
        shell = QWidget()
        v = QVBoxLayout(shell)
        v.setContentsMargins(6, 4, 6, 4)
        head = QHBoxLayout()
        title = QLabel(f'VClipMk {__version__}')
        title.setStyleSheet('font-size:13pt;font-weight:700;')
        head.addWidget(title)
        head.addStretch(1)
        head.addWidget(QLabel('Tryb:'))
        self.mode_buttons = {}
        grp = QButtonGroup(self)
        for key, label in (('simple', 'Prosty'), ('advanced', 'Zaawansowany')):
            b = QPushButton(label)
            b.setCheckable(True)
            b.clicked.connect(lambda _, k=key: self.set_ui_mode(k))
            grp.addButton(b)
            self.mode_buttons[key] = b
            head.addWidget(b)
        v.addLayout(head)
        self.mode_stack = QStackedWidget()
        self.simple_page = QWidget()
        QVBoxLayout(self.simple_page).setContentsMargins(0, 0, 0, 0)
        self.mode_stack.addWidget(self.simple_page)
        # 1.0.2: the advanced tabs are dense (P1 bar, P3–P7 editors): in a scroll area they never set the window's
        # minimum width (a QStackedWidget takes the largest page minimum, so they made the simple view overflow too)
        from src.gui.production_view import scroll as _scroll
        self.adv_scroll = _scroll(adv, horizontal=True)
        self.mode_stack.addWidget(self.adv_scroll)
        v.addWidget(self.mode_stack, 1)
        self.setCentralWidget(shell)
        self.production = ProductionView(self)
        self.production.project_changed.connect(self._production_project_changed)
        self.production.advanced_requested.connect(self._open_advanced_tab)
        self.tabs.currentChanged.connect(self._tab_changed_sync)
        self.ui_mode = None
        # VCLIPMK_UI_MODE: process-only override (automated GUI regression checks)
        # 1.0.2: the program always starts clean in simple mode (no project, no restored stage, no auto-resume).
        # The user opens a previous project with "Otwórz…" / "Ostatnie" and resumes interrupted work there.
        self.set_ui_mode(os.environ.get('VCLIPMK_UI_MODE') or 'simple')
        # P7.1: tasks left 'running' by a crashed / killed / slept-through process become 'interrupted' (resumable)
        try:
            self.recovered_tasks = PRJ.recover_all()
        except Exception:  # noqa: BLE001 — never block the start
            self.recovered_tasks = {}

    def set_ui_mode(self, mode):
        from src.production import projects as PRJ
        if mode == self.ui_mode:
            return
        self.ui_mode = mode
        for k, b in self.mode_buttons.items():
            b.setChecked(k == mode)
        idx = self.tabs.indexOf(self.production)
        if mode == 'simple':
            if idx >= 0:
                self.tabs.removeTab(idx)
            self.simple_page.layout().addWidget(self.production)
            self.production.show()
            self.mode_stack.setCurrentIndex(0)
        else:
            self.simple_page.layout().removeWidget(self.production)
            self.tabs.insertTab(0, self.production, 'Utwórz teledysk')
            self.production.show()
            self.mode_stack.setCurrentIndex(1)
            self.tabs.setCurrentIndex(0)
        self.production.refresh_all()
        if not os.environ.get('VCLIPMK_UI_MODE'):
            PRJ.save_ui_state(mode=mode)

    def _open_advanced_tab(self, name):
        self.set_ui_mode('advanced')
        for i in range(self.tabs.count()):
            if self.tabs.tabText(i) == name:
                self.tabs.setCurrentIndex(i)
                return

    def _production_project_changed(self, pdir, audio):
        if str(Path(audio)) != self.current and not (self.worker and self.worker.isRunning()):
            self.set_file(audio)

    def _tab_changed_sync(self, i):
        # advanced mode: a file picked in the P1 bar becomes the production project too (same folder rules)
        if self.tabs.widget(i) is self.production:
            if self.current and (self.production.audio is None or str(self.production.audio) != self.current):
                try:
                    self.production._new_from_audio(self.current, keep_inputs=False)
                except Exception as exc:  # noqa: BLE001
                    self.log(f'Projekt: {exc}')
            else:
                self.production.refresh_all()

    def closeEvent(self, e):
        try:
            self.production.shutdown()
        except Exception as exc:  # noqa: BLE001
            print(f'Produkcja: zamykanie: {exc}', file=sys.stderr)
        # image & video generation run in separate processes with their own ComfyUI server:
        # cancel them so the server is stopped and VRAM released before exit
        for name, attr in (('Obrazy', 'images_tab'), ('Wideo', 'video_tab'), ('Montaż', 'editing_tab')):
            try:
                if hasattr(self, attr):
                    getattr(self, attr).shutdown()
            except Exception as exc:  # noqa: BLE001
                print(f'{name}: zamykanie: {exc}', file=sys.stderr)
        super().closeEvent(e)

    def make_dsp(self):
        w = QWidget()
        v = QVBoxLayout(w)
        self.dsp_plot = pg.PlotWidget()
        self.dsp_plot.setLabel('bottom', 'Czas', 's')
        self.dsp_plot.addLegend()
        v.addWidget(self.dsp_plot)
        self.extra_plot = pg.PlotWidget()
        self.extra_plot.setLabel('bottom', 'Klasa wysokości (C…B)')
        v.addWidget(self.extra_plot)
        self.tabs.addTab(w, 'Analiza DSP')

    def make_models(self):
        w = QWidget()
        v = QVBoxLayout(w)
        self.model_table = QTableWidget(0, 6)
        self.model_table.setHorizontalHeaderLabels(['Model', 'Instalacja', 'Backend', 'Precyzja', 'Licencja', 'Akcje'])
        self.model_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        v.addWidget(self.model_table)
        self.refresh_models()
        self.tabs.addTab(w, 'Modele')

    def make_bench(self):
        w = QWidget()
        v = QVBoxLayout(w)
        self.bench_summary = QLabel('')
        self.bench_summary.setWordWrap(True)
        v.addWidget(self.bench_summary)
        self.bench_table = QTableWidget(0, 11)
        self.bench_table.setHorizontalHeaderLabels(['Etap', 'Cache', 'Ładowanie [s]', 'Inferencja [s]', 'Proces [s]',
                                                    'PyTorch alloc. (szczyt)', 'PyTorch reserved (szczyt)',
                                                    'VRAM procesu (NVML)', 'VRAM globalny (szczyt)', 'RAM procesu (szczyt)',
                                                    'Zwolnienie VRAM'])
        self.bench_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        v.addWidget(self.bench_table)
        self.warn_box = QTextEdit()
        self.warn_box.setReadOnly(True)
        v.addWidget(self.warn_box)
        self.tabs.addTab(w, 'Benchmark')

    def make_log(self):
        w = QWidget()
        v = QVBoxLayout(w)
        bar = QHBoxLayout()
        copy = QPushButton('Kopiuj')
        copy.clicked.connect(lambda: QApplication.clipboard().setText(self.log_box.toPlainText()))
        save = QPushButton('Zapisz log')
        save.clicked.connect(self.save_log)
        bar.addWidget(copy)
        bar.addWidget(save)
        v.addLayout(bar)
        self.log_box = QTextEdit()
        self.log_box.setReadOnly(True)
        v.addWidget(self.log_box)
        self.tabs.addTab(w, 'Log')

    def log(self, s):
        self.log_box.append(s)

    # ---------------------------------------------------------------- files
    def pick(self):
        p, _ = QFileDialog.getOpenFileName(self, 'Wybierz plik audio', str(ROOT), 'Audio (*.mp3 *.wav *.flac *.m4a *.ogg)')
        if p:
            self.set_file(p)

    def set_file(self, p):
        if Path(p).suffix.lower() not in SUPPORTED:
            return
        if self.worker and self.worker.isRunning():
            return
        self.result = None
        self.selected_segment = None
        for label in [*self.metrics.values(), *self.answer_labels.values()]:
            label.setText('Brak wyniku')
        for retry in self.retry_buttons.values():
            retry.setEnabled(False)
        for chart in (self.rhythm, self.ibi_plot, self.energy_summary, self.structure_summary, self.timeline,
                      self.structure_energy, self.dsp_plot, self.extra_plot):
            chart.clear()
        self.engine_status.clear()
        self.sections.setRowCount(0)
        self.detail_text.clear()
        self.detail_reco.clear()
        clear_layout(self.palette_row)
        clear_layout(self.segment_palette)
        self.media_duration = 0
        self.current = str(Path(p))
        self.file.setText(self.current)
        try:
            m = inspect_audio(p)
            self.media_duration = round(1000 * (m['duration'] or 0))
            self.info.setText(f"{Path(p).name} · {m['duration'] or 0:.1f} s")
        except Exception as e:
            self.info.setText(Path(p).name)
            self.log(f'Metadane: {e}')
        with QSignalBlocker(self.monitor):
            self.monitor.setCurrentIndex(0)
        self.monitor_mode = 'original'
        self.lyrics_tab.reset_for_file()
        self.director_tab.audio_changed()
        self.images_tab.audio_changed()
        self.editing_tab.audio_changed()
        self.player.setSource(QUrl.fromLocalFile(self.current))
        self.sync_cursor(0)
        self.log('Wybrano ' + self.current)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        if e.mimeData().hasUrls():
            self.set_file(e.mimeData().urls()[0].toLocalFile())

    # ------------------------------------------------------------- analysis
    def selected_engines(self):
        return {name for name, check in self.custom_checks.items() if check.isChecked()}

    def start(self, checked=False, fields=None, segment_ids=None):
        if self.worker and self.worker.isRunning():
            return
        if not self.current:
            QMessageBox.information(self, 'Brak pliku', 'Najpierw wybierz plik audio.')
            return
        self.retrying_fields = fields
        engines = self.selected_engines() | {'Librosa'}
        detailed = self.detailed.isChecked()
        override = (self.result or {}).get('manual_corrections', {}).get('sections') or None
        if fields:
            engines = (engines - {'Qwen'}) | {'Music Flamingo'}
        if segment_ids:
            engines |= {'Music Flamingo', 'Beat This!', 'SongFormer'}
            detailed = True
        for retry in self.retry_buttons.values():
            retry.setEnabled(False)
        self.progress.setValue(0)
        self.analyze_btn.setEnabled(False)
        self.reanalyze_btn.setEnabled(False)
        self.cancel_btn.setEnabled(True)
        self.status.setText('Uruchamianie…')
        self.started_at = time.perf_counter()
        umode = self.analyzer_mode.currentData() if hasattr(self, 'analyzer_mode') else None
        if fields or segment_ids:
            umode = 'music_flamingo'
        self.worker = AnalysisWorker(self.current, engines, self.precision.currentData(), fields=fields,
                                     detailed_segments=detailed, segment_ids=segment_ids,
                                     sections_override=override if (fields or segment_ids) else None,
                                     understanding_mode=umode)
        self.worker.progress.connect(self.on_progress)
        self.worker.log_line.connect(self.log)
        self.worker.finished_result.connect(self.on_result)
        self.worker.failed.connect(self.on_failed)
        self.worker.start()

    def cancel(self):
        if self.worker:
            self.worker.cancel()
            self.status.setText('Anulowanie — przerwanie aktywnej inferencji i zamknięcie procesu modelu…')

    def on_progress(self, s, p):
        self.status.setText(s)
        self.progress.setValue(p)
        self.log(s)

    def on_failed(self, s):
        self.analyze_btn.setEnabled(True)
        self.cancel_btn.setEnabled(False)
        self.status.setText(s.splitlines()[0])
        self.log(s)
        self.refresh_summary()
        self.show_segment_detail()

    def on_result(self, r):
        if self.retrying_fields and self.result:
            r['manual_corrections'] = self.result.get('manual_corrections', r['manual_corrections'])
        self.result = r
        self.analyze_btn.setEnabled(True)
        self.cancel_btn.setEnabled(False)
        states = {item['status'] for item in r['model_metadata'].values()} - {'success', 'skipped', 'available'}
        took = time.perf_counter() - getattr(self, 'started_at', time.perf_counter())
        self.status.setText(('Analiza ma niepełne wyniki' if states else 'Analiza zakończona') + f' · {took:.1f} s')
        self.render(r)
        self.log('Silniki: ' + ', '.join(f"{k}: {STATUS_PL.get(v['status'], v['status'])}" for k, v in r['model_metadata'].items()))
        for wmsg in r['warnings']:
            self.log('Uwaga: ' + wmsg)
        folder = self.analysis_folder()
        try:
            export(r, folder)
            self.log(f'Automatyczny eksport: {folder}')
        except Exception as e:
            self.log(f'Błąd eksportu: {e}')
        if self.monitor_mode != 'original' and not self.monitor_mode.startswith('lyrics_'):
            self.change_monitor()

    def constraints_html(self, r):
        pc = r.get('production_constraints')
        if not pc:
            return ''
        prof = pc.get('suggested_editing_profile') or {}
        p = pc['editing_profiles'].get(prof.get('value') or '', {})
        gen = pc['generated_clip_seconds']
        issues = {f['issue'] for f in pc.get('qwen_conflicts') or []}
        warn = []
        if 'sub_second_base_shots' in issues:
            warn.append('Qwen proponuje ujęcia &lt; 1 s jako tempo bazowe — takie cięcia tylko jako akcenty.')
        if 'strobe_or_flash_mentioned' in issues:
            warn.append('Qwen wspomina o błyskach/stroboskopie — nie rekomendowane automatycznie.')
        return ("<hr><p><b>Ograniczenia produkcyjne (P3):</b> klip generowany "
                f"{gen['min']:.0f}–{gen['max']:.0f} s; profil montażu: {p.get('label_pl', '—')} "
                f"({p.get('shot_seconds', {}).get('min', '—')}–{p.get('shot_seconds', {}).get('max', '—')} s, {prof.get('basis', '')}); "
                "nie każdy beat to cięcie.</p>" + ''.join(f"<p style='color:#e9c46a'>⚠ {w}</p>" for w in warn))

    def render(self, r):
        self.refresh_summary()
        self.draw_rhythm(r)
        self.draw_structure(r)
        self.fill_segment_table()
        self.show_segment_detail()
        self.draw_dsp(r)
        self.fill_bench(r)

    # -------------------------------------------------------------- summary
    def text_for(self, en, pl):
        if self.lang == 'EN':
            return en
        if pl:
            return pl
        return (en + '\n' + self.t('no_translation')) if en else None

    def refresh_summary(self, *_):
        for key, box in self.metric_boxes.items():
            box.setTitle(self.t(key))
        for field, box in self.answer_boxes.items():
            box.setTitle(self.t('fields')[field])
        self.visual_box.setTitle(self.t('visual'))
        self.character.setTitle(self.t('character'))
        if not self.result:
            return
        r = self.result
        answers = (r.get('music_flamingo') or {}).get('answers', {})
        tr = (r.get('translations_pl') or {}).get('track') or {}
        for field, label in self.answer_labels.items():
            value = self.text_for(answers.get(field), tr.get(field))
            label.setText(value or self.t('none'))
            self.retry_buttons[field].setVisible(not bool(answers.get(field)))
            self.retry_buttons[field].setEnabled(not bool(answers.get(field)) and self.analyze_btn.isEnabled())
        rv = r.get('rhythm_verification') or {}
        bpm = (rv.get('bpm') or {}).get('from_median_interval') or r['tempo']['bpm']['value']
        meter = r['meter']['value']
        if isinstance(meter, dict):
            meter = meter.get('value')
        genre = self.text_for(answers.get('genre'), tr.get('genre'))
        values = {'duration': f"{r['audio']['duration_seconds']:.1f} s", 'bpm': f"{bpm:.1f}" if bpm else None,
                  'meter': (f"{meter} beaty/takt" if self.lang == 'PL' else f"{meter} beats/bar") if meter else None,
                  'key': key_label(r['musical_key']['value'], self.lang), 'genre': genre.split('\n')[0] if genre else None}
        for key, label in self.metrics.items():
            label.setText(str(values[key]) if values[key] else self.t('none'))
        self.engine_status.setText('Silniki: ' + '  ·  '.join(f"{name}: {STATUS_PL.get(data['status'], data['status'])}"
                                                               for name, data in r['model_metadata'].items()))
        cr = (r.get('creative_suggestions') or {}).get('track')
        clear_layout(self.palette_row)
        if cr:
            sfx = '_pl' if self.lang == 'PL' else '_en'
            self.character_text.setText(cr.get('track_character' + sfx) or '—')
            for c in cr.get('palette') or []:
                self.palette_row.addWidget(Swatch(c.get('hex', '#000000'), c.get('name' + sfx, '')))
            self.palette_row.addStretch()
            shot = cr.get('shot_length_seconds') or {}
            rows = [(self.t('aesthetic'), cr.get('aesthetic' + sfx)), (self.t('pace'), cr.get('editing_pace' + sfx)),
                    (self.t('shots'), f"{shot.get('min')}–{shot.get('max')} s" if shot else None),
                    (self.t('lighting'), cr.get('lighting' + sfx)), (self.t('camera'), cr.get('camera_movement' + sfx))]
            roles = ''.join(f"<li><b>{c.get('hex')}</b> — {c.get('role_pl') if self.lang == 'PL' else c.get('name_en')}</li>"
                            for c in cr.get('palette') or [])
            self.visual_text.setText(''.join(f"<p><b>{k}:</b> {v}</p>" for k, v in rows if v) +
                                     (f"<p><b>{self.t('palette')}:</b></p><ul>{roles}</ul>" if roles else '') +
                                     self.constraints_html(r))
        else:
            self.character_text.setText(self.t('no_qwen'))
            self.visual_text.setText(self.t('no_qwen'))
        self.energy_summary.clear()
        energy = r['energy_curve']
        if energy['time_seconds']:
            self.energy_summary.plot(energy['time_seconds'], energy['rms'], pen='#45a0cb')
        self.structure_summary.clear()
        for s in self.segments():
            self.structure_summary.addItem(pg.BarGraphItem(x0=[s['start']], x1=[s['end']], height=[1], brush=type_color(s['type'])))
            label = pg.TextItem(s['type'], color='#111', anchor=(0, 0.5))
            label.setPos(s['start'], .5)
            self.structure_summary.addItem(label)

    # --------------------------------------------------------------- rhythm
    def draw_rhythm(self, r):
        self.rhythm.clear()
        wave = r.get('_waveform')
        peak = 1
        if wave:
            top = self.rhythm.plot(wave['seconds'], wave['high'], pen='#69b5ff')
            bottom = self.rhythm.plot(wave['seconds'], wave['low'], pen='#69b5ff')
            self.rhythm.addItem(pg.FillBetweenItem(top, bottom, brush=(105, 181, 255, 90)))
            peak = max(wave['high'], default=1)
        beats = r['beats']['items'] or []
        if beats:
            self.rhythm.addItem(pg.ScatterPlotItem(beats, [peak * .9] * len(beats), symbol='|', size=10, pen=pg.mkPen('#ffb14d')))
        for x in r.get('downbeats', {}).get('items') or []:
            self.rhythm.addLine(x=x, pen=pg.mkPen('#ef5c75', width=1))
        self.playhead = self.rhythm.addLine(x=self.player.position() / 1000, pen=pg.mkPen('#ffffff', width=2))
        self.ibi_plot.clear()
        if len(beats) > 2:
            ibi = [b - a for a, b in zip(beats, beats[1:])]
            self.ibi_plot.plot(beats[1:], ibi, pen=None, symbol='o', symbolSize=4, symbolBrush='#ffb14d')
        rv = r.get('rhythm_verification') or {}
        self.rhythm_text.setHtml(self.rhythm_html(rv))

    def rhythm_html(self, rv):
        if rv.get('status') != 'verified':
            return '<p>Weryfikacja rytmu niedostępna (brak wyników Beat This!).</p>'
        b, i, c = rv['bpm'], rv['intervals'], rv['interval_classes']
        oa = rv.get('onset_agreement') or {}
        octave = rv.get('tempo_octave_check') or {}
        runs = [x for x in rv.get('double_time_runs', []) if x['intervals'] > 2]
        parts = [f"<h3>Weryfikacja rytmu</h3><p>{rv['beat_count']} beatów, {rv['downbeat_count']} downbeatów.</p>",
                 '<table cellpadding=3>',
                 f"<tr><td>BPM z mediany odstępów</td><td><b>{b['from_median_interval']}</b></td></tr>",
                 f"<tr><td>BPM ze średniej odstępów</td><td><b>{b['from_mean_interval']}</b></td></tr>",
                 f"<tr><td>BPM z liczby beatów / czasu trwania</td><td>{b['from_beat_count_over_duration']}</td></tr>",
                 f"<tr><td>Librosa beat_track</td><td>{b['librosa_beat_track']:.1f}</td></tr>" if b.get('librosa_beat_track') else '',
                 f"<tr><td>Odstęp: mediana / średnia / min / maks</td><td>{i['median_seconds']} / {i['mean_seconds']} / {i['min_seconds']} / {i['max_seconds']} s</td></tr>",
                 f"<tr><td>Odstępy regularne / ½ okresu / 2× okresu</td><td>{c['regular_0_8_to_1_25x']} / {c['half_period_0_35_to_0_65x']} / {c['double_period_1_6_to_2_4x']}</td></tr>",
                 f"<tr><td>Zgodność z onsetami Librosa (≤50 ms)</td><td>{oa.get('within_50ms_share', 0):.0%}, mediana |Δ| {oa.get('median_abs_offset_ms')} ms</td></tr>" if oa else '',
                 '</table>']
        if octave:
            parts.append('<p><b>Half/double-time (autokorelacja obwiedni onset):</b> ' + ', '.join(
                f"{k.replace('_', '-')}: {v['bpm']} BPM ({v['onset_autocorrelation']})" for k, v in octave.items()) + '</p>')
        if runs:
            parts.append('<p><b>Fragmenty w podwójnym tempie:</b> ' + ', '.join(
                f"{x['start']:.1f}–{x['end']:.1f} s ({x['bpm_in_run']} BPM)" for x in runs) + '</p>')
        parts.append('<p><b>Wyjaśnienie różnic:</b></p><ul>' + ''.join(f'<li>{x}</li>' for x in rv.get('explanation_pl', [])) + '</ul>')
        parts.append(f"<p><small>{i['resolution_note']}</small></p>")
        return ''.join(parts)

    def seek_plot(self, event, plot):
        if event.button() == Qt.LeftButton:
            pt = plot.plotItem.vb.mapSceneToView(event.scenePos())
            self.player.setPosition(int(max(0, pt.x()) * 1000))

    # ------------------------------------------------------------ structure
    def segments(self):
        return ((self.result or {}).get('segments_detailed') or {}).get('items') or []

    def draw_structure(self, r):
        self.timeline.clear()
        self.structure_energy.clear()
        if not r:
            return
        segs = self.segments()
        for s in segs:
            sel = s['id'] == self.selected_segment
            item = pg.BarGraphItem(x0=[s['start']], x1=[s['end']], y0=[0], height=[1], brush=type_color(s['type']),
                                   pen=pg.mkPen('#ffffff' if sel else '#15171c', width=3 if sel else 1))
            self.timeline.addItem(item)
            label = pg.TextItem(f"{s['id']} {s['type']}", color='#111', anchor=(0, 0.5))
            label.setPos(s['start'] + .2, .5)
            self.timeline.addItem(label)
        self.timeline.setTitle('' if segs else 'Brak segmentów — SongFormer nie zwrócił segmentacji (brak segmentacji zastępczej).')
        self.timeline.setYRange(0, 1)
        e = r['energy_curve']
        rms = e.get('rms') or []
        if rms:
            ref = sorted(rms)[int(.95 * (len(rms) - 1))] or 1
            self.structure_energy.plot(e['time_seconds'], [x / ref for x in rms], pen=pg.mkPen('#45a0cb', width=1))
        for x in r.get('downbeats', {}).get('items') or []:
            self.structure_energy.addLine(x=x, pen=pg.mkPen((239, 92, 117, 70), width=1))
        if self.show_cuts.isChecked():
            for kind, check in self.cut_kinds.items():
                if not check.isChecked():
                    continue
                pts = [c for c in (r.get('cut_candidates') or {}).get('items', []) if c['kind'] == kind]
                if not pts:
                    continue
                self.structure_energy.addItem(pg.ScatterPlotItem(
                    [c['time'] for c in pts], [c.get('relative_strength') or 0 for c in pts],
                    symbol={'beat': '|', 'downbeat': 't', 'strong_accent': 'o', 'segment_boundary': 's',
                            'dynamic_change': 'd', 'character_change': 'star'}[kind],
                    size=9, brush=CUT_COLORS[kind], pen=pg.mkPen(CUT_COLORS[kind])))
                if kind in ('segment_boundary', 'character_change', 'dynamic_change'):
                    for c in pts:
                        self.timeline.addLine(x=c['time'], pen=pg.mkPen(CUT_COLORS[kind], width=1, style=Qt.DashLine))
        self.structure_playhead = self.structure_energy.addLine(x=self.player.position() / 1000, pen=pg.mkPen('#ffffff', width=2))
        self.timeline_playhead = self.timeline.addLine(x=self.player.position() / 1000, pen=pg.mkPen('#ffffff', width=2))

    def fill_segment_table(self):
        segs = self.segments()
        cr = ((self.result or {}).get('creative_suggestions') or {}).get('segments') or {}
        with QSignalBlocker(self.sections):
            self.sections.setRowCount(0)
            for s in segs:
                row = self.sections.rowCount()
                self.sections.insertRow(row)
                mood = (cr.get(s['id']) or {}).get('mood_label_pl' if self.lang == 'PL' else 'mood_label_en')
                if not mood:
                    mood = STATUS_PL.get(s['music_flamingo'].get('status'), s['music_flamingo'].get('status'))
                vals = [s['id'], f"{s['start']:.2f}", f"{s['end']:.2f}", s['type'], s['local_bpm'] or '—', s['meter'] or '—',
                        s['beat_count'], s['bar_count'], f"{s['energy_mean_relative']:.2f}", f"{s['energy_max_relative']:.2f}",
                        f"{s['dynamics_range_db']:.1f}", self.t('trend').get(s['intensity_trend'], s['intensity_trend']), mood]
                for col, val in enumerate(vals):
                    it = QTableWidgetItem(str(val))
                    if col not in (1, 2, 3):
                        it.setFlags(it.flags() & ~Qt.ItemIsEditable)
                    if col == 3:
                        it.setBackground(QColor(type_color(s['type'])))
                        it.setForeground(QColor('#111'))
                    self.sections.setItem(row, col, it)
                if s['id'] == self.selected_segment:
                    self.sections.selectRow(row)

    def timeline_clicked(self, event):
        if event.button() != Qt.LeftButton:
            return
        x = self.timeline.plotItem.vb.mapSceneToView(event.scenePos()).x()
        self.select_segment_at(x)

    def select_segment_at(self, x):
        for row, s in enumerate(self.segments()):
            if s['start'] <= x < s['end']:
                self.sections.selectRow(row)
                self.player.setPosition(int(s['start'] * 1000))
                return s['id']
        return None

    def on_segment_selected(self):
        rows = self.sections.selectionModel().selectedRows()
        segs = self.segments()
        if not rows or rows[0].row() >= len(segs):
            return
        sid = segs[rows[0].row()]['id']
        if sid != self.selected_segment:
            self.selected_segment = sid
            self.draw_structure(self.result)
        self.show_segment_detail()

    def show_segment_detail(self):
        seg = next((s for s in self.segments() if s['id'] == self.selected_segment), None)
        clear_layout(self.segment_palette)
        busy = bool(self.worker and self.worker.isRunning())
        self.play_segment_btn.setEnabled(seg is not None)
        self.reanalyze_btn.setEnabled(seg is not None and not busy and not seg.get('silent'))
        if not seg:
            return
        mfs = seg['music_flamingo']
        en = mfs.get('answers_en') or {}
        pl = seg.get('translation_pl') or {}
        self.detail_title.setText(f"{seg['id']} · {seg['type']} · {fmt_time(seg['start'])}–{fmt_time(seg['end'])} ({seg['duration']:.1f} s)")
        rows = []
        for field, title in self.t('seg_fields').items():
            value = self.text_for(en.get(field), pl.get(field))
            if value:
                rows.append(f"<p><b>{title}:</b> {value.replace(chr(10), '<br>')}</p>")
        if not rows:
            rows.append(f"<p><i>Music Flamingo: {STATUS_PL.get(mfs.get('status'), mfs.get('status'))}. "
                        + (mfs.get('reason') or 'Włącz „Szczegółowa analiza segmentów” albo użyj „Ponów analizę segmentu”.') + '</i></p>')
        acc = ', '.join(f"{a['time']:.2f} s ({a['relative_strength']:.2f})" for a in seg['strong_accents'][:5]) or '—'
        rng = mfs.get('inference_audio_range')
        win = seg['inference_window']
        rows.append('<p><b>Pomiary (Librosa / Beat This!):</b><br>'
                    f"BPM lokalne {seg['local_bpm'] or '—'} · metrum {seg['meter'] or '—'} ({seg['meter_status']}) · "
                    f"{seg['beat_count']} beatów · {seg['bar_count']} taktów<br>"
                    f"energia śr. {seg['energy_mean_relative']:.2f} / maks. {seg['energy_max_relative']:.2f} (wzgl. p95 utworu) · "
                    f"dynamika {seg['dynamics_range_db']:.1f} dB · trend {self.t('trend').get(seg['intensity_trend'])} "
                    f"({seg['intensity_change_db']:+.1f} dB)<br>silne akcenty: {acc}</p>")
        bad = [c for c in mfs.get('claims_vs_measurement') or [] if c.get('agrees') is False]
        if bad:
            rows.append('<p><small><b>⚠ Liczby podane przez Music Flamingo różnią się od pomiaru:</b> '
                        + '; '.join(f"{c['claim']} (pomiar: {c['measured']})" for c in bad)
                        + '. Opis modelu nie jest korygowany; wiążące są pomiary.</small></p>')
        if rng:
            rows.append(f"<p><small>Audio użyte do inferencji: {rng['start_seconds']:.2f}–{rng['end_seconds']:.2f} s"
                        + (f" (dodany kontekst: {win['context_before_seconds']:.1f} s przed, {win['context_after_seconds']:.1f} s po)" if win['context_added'] else '')
                        + f" · {mfs.get('precision')} · {'cache' if mfs.get('cache_hit') else 'nowa inferencja'}</small></p>")
        self.detail_text.setText(''.join(rows))
        cr = (((self.result or {}).get('creative_suggestions') or {}).get('segments') or {}).get(seg['id'])
        if cr:
            sfx = '_pl' if self.lang == 'PL' else '_en'
            for hx in cr.get('palette') or []:
                self.segment_palette.addWidget(Swatch(hx))
            self.segment_palette.addStretch()
            shot = cr.get('shot_length_seconds') or {}
            self.detail_reco.setText(
                f"<p><b>{'Klimat' if self.lang == 'PL' else 'Mood'}:</b> {cr.get('mood_label' + sfx)}</p>"
                f"<p><b>{self.t('shots')}:</b> {shot.get('min')}–{shot.get('max')} s</p>"
                f"<p><b>{'Rekomendacja wizualna' if self.lang == 'PL' else 'Visual recommendation'}:</b> {cr.get('visual' + sfx)}</p>"
                f"<p><b>{self.t('camera')}:</b> {cr.get('camera' + sfx)}</p><p><b>{self.t('lighting')}:</b> {cr.get('lighting' + sfx)}</p>"
                f"<p><small>{'Sugestia Qwen, nie wynik analizy audio.' if self.lang == 'PL' else 'Qwen suggestion, not an audio-analysis result.'}</small></p>")
        else:
            self.detail_reco.setText(f"<p><i>{self.t('no_qwen')}</i></p>")

    def play_segment(self):
        seg = next((s for s in self.segments() if s['id'] == self.selected_segment), None)
        if not seg:
            return
        self.player.setPosition(int(seg['start'] * 1000))
        self.player.play()
        self.segment_stop_at = seg['end']
        self.play.setText('Ⅱ')

    def reanalyze_segment(self):
        if self.selected_segment:
            self.log(f'Ponowna analiza segmentu {self.selected_segment} (pozostałe wyniki z cache).')
            self.start(segment_ids=[self.selected_segment])

    def manual_sections(self):
        if not self.result:
            return
        segs = self.segments()
        corrections = []
        for row in range(self.sections.rowCount()):
            try:
                start = float(self.sections.item(row, 1).text().replace(',', '.'))
                end = float(self.sections.item(row, 2).text().replace(',', '.'))
                label = self.sections.item(row, 3).text().strip() or 'unknown'
            except Exception:
                QMessageBox.warning(self, 'Granice segmentów', f'Nieprawidłowa liczba w wierszu {row + 1}.')
                return
            orig = segs[row] if row < len(segs) else {}
            # The table shows 0.01 s; an unedited cell keeps the exact value so
            # unchanged segments keep their Music Flamingo/Qwen results and cache.
            if orig.get('start') is not None and abs(start - orig['start']) < 0.006:
                start = orig['start']
            if orig.get('end') is not None and abs(end - orig['end']) < 0.006:
                end = orig['end']
            corrections.append({'index': row + 1, 'start': start, 'end': end, 'label': label, 'source': 'manual',
                                'original': {'start': orig.get('start'), 'end': orig.get('end'), 'type': orig.get('type')}})
        dur = self.result['audio']['duration_seconds']
        if any(not (0 <= x['start'] < x['end'] <= dur + .05) or (i and x['start'] < corrections[i - 1]['end'] - 1e-6)
               for i, x in enumerate(corrections)):
            QMessageBox.warning(self, 'Granice segmentów', 'Sprawdź zakresy i kolejność segmentów (bez nakładania).')
            return
        self.apply_sections(corrections)

    def apply_sections(self, corrections):
        """Recompute measured segment values for edited bounds. Music Flamingo
        results stay valid only for segments whose audio range is unchanged."""
        r = self.result
        dsp, beat = r['_dsp_runtime'], r['_beat_runtime']
        old = {(round(s['start'], 3), round(s['end'], 3)): s for s in self.segments()}
        stats = segment_stats(corrections, dsp, beat, r['audio']['duration_seconds'])
        items = []
        creative = (r.get('creative_suggestions') or {}).get('segments') or {}
        new_creative = {}
        for s in stats:
            s['type_source'] = 'manual'
            prev = old.get((s['start'], s['end']))
            if prev:
                mf, tr = prev['music_flamingo'], prev.get('translation_pl', {})
                if prev['id'] in creative:
                    new_creative[s['id']] = creative[prev['id']]
            else:
                mf, tr = {'status': 'not_analyzed', 'answers_en': {},
                          'reason': 'Granice zmienione ręcznie — użyj „Ponów analizę segmentu”.'}, {}
            items.append({**s, 'music_flamingo': mf, 'translation_pl': tr,
                          'creative_suggestion_ref': s['id'] if s['id'] in new_creative else None})
        r['segments_detailed'] = {**r['segments_detailed'], 'items': items, 'basis': 'manual_corrections'}
        if isinstance(r.get('creative_suggestions'), dict) and 'segments' in r['creative_suggestions']:
            r['creative_suggestions']['segments'] = new_creative
        r['manual_corrections'] = {'sections': corrections}
        r['cut_candidates'] = cutmod.build(dsp, beat, stats, dsp.get('mel_spectrogram_db'))
        folder = self.analysis_folder()
        try:
            export(r, folder)
        except Exception as e:
            self.log(f'Błąd eksportu: {e}')
        self.render(r)
        self.log('Zapisano ręczne korekty granic; oryginalne wyjście SongFormer pozostaje w sections.')

    # ------------------------------------------------------------- playback
    def change_monitor(self, *_):
        mode = self.monitor.currentData()
        if not self.current:
            return
        if mode != 'original' and not (self.result and self.result['beats']['items']):
            QMessageBox.information(self, 'Odsłuch', 'Najpierw wykonaj analizę z Beat This!.')
            with QSignalBlocker(self.monitor):
                self.monitor.setCurrentIndex(0)
            return
        r = self.result or {}
        beats = r.get('beats', {}).get('items') or []
        downs = r.get('downbeats', {}).get('items') or []
        accents = [c['time'] for c in (r.get('cut_candidates') or {}).get('items', []) if c['kind'] == 'strong_accent']
        sha = (r.get('audio') or {}).get('sha256', 'none')
        path = self.current
        self.status.setText('Przygotowanie zsynchronizowanej ścieżki PCM…')
        job = Job(lambda: metronome.render(path, sha, mode, beats, downs, accents))
        job.signals.done.connect(self.monitor_ready)
        job.signals.error.connect(lambda e: self.log(f'Odsłuch: {e}'))
        self.pool.start(job)

    def monitor_ready(self, info):
        pos = self.player.position()
        playing = self.player.playbackState() == QMediaPlayer.PlayingState
        self.monitor_mode = info['mode']
        self.lyrics_tab.monitor_switched()
        self.lyrics_tab._pending_seek = (pos, playing)  # re-applied once the new source is loaded
        self.player.setSource(QUrl.fromLocalFile(info['path']))
        self.lyrics_tab._apply_pending_seek(self.player.mediaStatus())
        self.status.setText(f"Odsłuch: {metronome.MODES[info['mode']]}" + (f" · {info.get('events')} klików" if info.get('events') else ''))
        self.log(f"Odsłuch: {metronome.MODES[info['mode']]} — {Path(info['path']).name}")

    def sync_cursor(self, pos):
        dur = self.player.duration() or self.media_duration
        self.seek.setRange(0, dur)
        if not self.seek.isSliderDown():
            self.seek.setValue(pos)
        self.clock.setText(f'{pos // 60000}:{(pos // 1000) % 60:02d} / {dur // 60000}:{(dur // 1000) % 60:02d}')
        for attr in ('playhead', 'structure_playhead', 'timeline_playhead'):
            line = getattr(self, attr, None)
            if line is not None:
                try:
                    line.setValue(pos / 1000)
                except RuntimeError:
                    setattr(self, attr, None)
        if self.segment_stop_at is not None and self.segment_stop_at <= pos / 1000 < self.segment_stop_at + 1.0:
            self.segment_stop_at = None
            self.player.pause()
            self.play.setText('▶')

    def play_pause(self):
        self.segment_stop_at = None
        if self.player.playbackState() == QMediaPlayer.PlayingState:
            self.player.pause()
            self.play.setText('▶')
        else:
            self.player.play()
            self.play.setText('Ⅱ')

    def stop_playback(self):
        self.segment_stop_at = None
        self.player.stop()
        self.play.setText('▶')

    # ------------------------------------------------------------------ dsp
    def draw_dsp(self, r):
        d = r['_dsp_runtime']
        self.dsp_plot.clear()
        t = d.get('time_axis', [])
        for key, label, color in [('rms', 'RMS', '#60a5fa'), ('onset_strength', 'Onset', '#f87171')]:
            y = d.get(key, [])
            if len(y):
                self.dsp_plot.plot(t[:len(y)], y, pen=pg.mkPen(color, width=1), name=label)
        self.extra_plot.clear()
        c = d.get('chroma', [])
        self.extra_plot.addItem(pg.BarGraphItem(x=list(range(len(c))), height=c, width=.7, brush='#a78bfa'))
        ax = self.extra_plot.getAxis('bottom')
        ax.setTicks([[(i, n) for i, n in enumerate(['C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B'])]])
        self.extra_plot.setTitle('Chroma (średnia 12 klas wysokości)')

    # ------------------------------------------------------------ benchmark
    def fill_bench(self, r):
        b = r.get('benchmark') or {}
        gm = b.get('gpu_memory') or {}
        self.bench_table.setRowCount(0)

        def release_text(rep):
            rel = (rep or {}).get('vram_release') or (rep or {}).get('vram_release_global')
            if not rel:
                return '—'
            state = {True: 'tak', False: 'NIE', None: 'brak NVML'}[rel.get('released')]
            return f"{state} (Δ {mb(rel.get('delta_vs_baseline_bytes') or 0)}, PID w NVML: {'tak' if rel.get('pid_listed_by_nvml') else 'nie'})"

        def sec(v):
            return f"{v:.1f}" if isinstance(v, (int, float)) else '—'
        for stage in ('Librosa', 'SongFormer', 'Beat This!', 'Music Flamingo', 'Qwen'):
            if stage not in b:
                continue
            s = b[stage] or {}
            rep = gm.get(stage) or s.get('process') or {}
            child = rep.get('child_sampler') or {}
            parent = rep.get('parent_sampler') or rep.get('sampler') or {}
            torch = rep.get('torch') or {}
            if 'cache_hit' in s:
                cache = 'tak' if s['cache_hit'] else 'nie'
            elif 'cache_hits' in s:  # Qwen: per-call cache
                n_new, n_hit = s.get('calls') or 0, s.get('cache_hits') or 0
                cache = 'tak' if n_hit and not n_new else (f'częściowo ({n_hit}/{n_hit + n_new})' if n_hit else 'nie')
            else:
                cache = 'tak' if s.get('cache_hit_track') and not s.get('segments_run') else 'nie'
            vals = [stage, cache, sec(s.get('load_seconds')),
                    sec(s.get('inference_seconds') if s.get('inference_seconds') is not None else s.get('total_seconds')),
                    sec(rep.get('wall_seconds') or s.get('process_wall_seconds') or s.get('wall_seconds')),
                    mb(torch.get('torch_allocated_peak_bytes') or s.get('torch_allocated_peak_bytes')),
                    mb(torch.get('torch_reserved_peak_bytes') or s.get('torch_reserved_peak_bytes')),
                    mb(parent.get('peak_process_vram_nvml_bytes')) if parent.get('peak_process_vram_nvml_bytes') else ('niedostępne (WDDM)' if rep else '—'),
                    mb(parent.get('peak_global_vram_bytes')),
                    mb(parent.get('peak_process_tree_rss_bytes') or child.get('peak_process_tree_rss_bytes') or s.get('peak_process_rss_bytes')),
                    release_text(rep)]
            row = self.bench_table.rowCount()
            self.bench_table.insertRow(row)
            for col, val in enumerate(vals):
                self.bench_table.setItem(row, col, QTableWidgetItem(str(val)))
        total = b.get('total_seconds')
        self.bench_summary.setText(f"Czas całej analizy: {total:.1f} s." if total else '')
        self.warn_box.setPlainText('Ostrzeżenia:\n' + ('\n'.join('• ' + w for w in r.get('warnings', [])) or 'brak'))

    # --------------------------------------------------------------- models
    def toggle_theme(self):
        dark = self.theme.text() == 'Jasny motyw'
        self.setStyleSheet(LIGHT if dark else DARK)
        self.theme.setText('Ciemny motyw' if dark else 'Jasny motyw')

    def refresh_models(self):
        from src.llm.ollama_runtime import MODEL as QWEN, MODELS_DIR
        rows = [('Music Flamingo 2601', 'nvidia/music-flamingo-2601-hf', 'NVIDIA OneWay Noncommercial'),
                ('Beat This! final0', 'beat-this / final0', 'MIT'), ('SongFormer (WSL2)', 'ASLP-lab/SongFormer', 'CC BY 4.0'),
                ('Qwen3.5 9B Q4_K_M (Ollama)', 'ollama:' + QWEN, 'Apache-2.0')]
        repos = {}
        try:
            from huggingface_hub import scan_cache_dir
            for folder in (ROOT / 'cache' / 'huggingface', ROOT / 'cache' / 'huggingface' / 'hub'):
                repos.update({x.repo_id: x for x in scan_cache_dir(cache_dir=str(folder)).repos})
        except Exception:
            pass
        self.model_table.setRowCount(0)
        for name, repo, license in rows:
            row = self.model_table.rowCount()
            self.model_table.insertRow(row)
            precision = self.precision.currentText()
            if repo.startswith('beat-this'):
                ckpt = ROOT / 'cache' / 'torch' / 'hub' / 'checkpoints' / 'beat_this-final0.ckpt'
                status = 'Pobrany' if ckpt.exists() else 'Niepobrany'
                size = ckpt.stat().st_size if ckpt.exists() else 0
                precision = 'FP32'
            elif repo.startswith('ollama:'):
                name_, tag = QWEN.split(':')
                manifest = MODELS_DIR / 'manifests' / 'registry.ollama.ai' / 'library' / name_ / tag
                status = 'Pobrany (J:)' if manifest.exists() else 'Niepobrany'
                size = sum(p.stat().st_size for p in (MODELS_DIR / 'blobs').glob('*')) if manifest.exists() else 0
                precision = 'Q4_K_M'
            else:
                info = repos.get(repo)
                status = 'Pobrany' if info else 'Niepobrany'
                size = info.size_on_disk if info else 0
                if 'SongFormer' in name:
                    precision = 'FP32'
            backend = 'Ollama (proces serwera)' if repo.startswith('ollama:') else ('WSL2 CUDA' if 'SongFormer' in name else
                                                                                   ('CUDA (proces roboczy)' if self.cuda_available() else 'CPU'))
            fields = [name, status, backend, precision, license + (f' · {size / 1024 ** 3:.2f} GB' if size else '')]
            for col, val in enumerate(fields):
                self.model_table.setItem(row, col, QTableWidgetItem(val))
            box = QWidget()
            bar = QHBoxLayout(box)
            bar.setContentsMargins(0, 0, 0, 0)
            for title, fn in [('Pobierz', self.download_model), ('Usuń', self.remove_model)]:
                btn = QPushButton(title)
                btn.clicked.connect(lambda _, r=repo, f=fn: f(r))
                bar.addWidget(btn)
            self.model_table.setCellWidget(row, 5, box)

    def cuda_available(self):
        try:
            import torch
            return torch.cuda.is_available()
        except Exception:
            return False

    def download_model(self, repo):
        def work():
            # P3.0: downloads only into the project — verify locations before fetching anything
            paths.require_env(context='pobieranie modelu')
            paths.ensure_inside(ROOT / 'cache', 'pobieranie modelu')
            if repo.startswith('beat-this'):
                import torch
                torch.hub.load_state_dict_from_url('https://cloud.cp.jku.at/public.php/dav/files/7ik4RrBKTS273gp/final0.ckpt',
                                                   file_name='beat_this-final0.ckpt', map_location='cpu')
            elif repo.startswith('ollama:'):
                from src.llm.ollama_runtime import OllamaRuntime
                rt = OllamaRuntime()
                rt.start()
                try:
                    rt.pull()
                finally:
                    rt.stop()
            else:
                from huggingface_hub import snapshot_download
                # SongFormer (WSL worker) reads HF_HOME; transformers models read HF_HUB_CACHE.
                # Downloading into the wrong one created a second 16.5 GB Music Flamingo copy (removed in P3.0).
                cache = ROOT / 'cache' / 'huggingface' if repo == 'ASLP-lab/SongFormer' else ROOT / 'cache' / 'huggingface' / 'hub'
                snapshot_download(repo_id=repo, cache_dir=str(paths.ensure_inside(cache, 'pobieranie modelu')))
            return repo
        job = Job(work)
        job.signals.done.connect(lambda r: (self.log(f'Pobrano: {r}'), self.refresh_models()))
        job.signals.error.connect(lambda e: self.log(f'Błąd pobierania {repo}: {e}'))
        self.pool.start(job)
        self.log('Pobieranie w tle do lokalnego katalogu na J: ' + repo)

    def remove_model(self, repo):
        if QMessageBox.question(self, 'Usuń model', f'Usunąć lokalne pliki modelu {repo}?') != QMessageBox.Yes:
            return
        try:
            if repo.startswith('beat-this'):
                target = ROOT / 'cache' / 'torch' / 'hub' / 'checkpoints' / 'beat_this-final0.ckpt'
                if target.exists():
                    target.unlink()
            elif repo.startswith('ollama:'):
                from src.llm.ollama_runtime import OllamaRuntime
                import urllib.request
                rt = OllamaRuntime()
                rt.start()
                try:
                    req = urllib.request.Request(rt.base + '/api/delete', data=json.dumps({'model': rt.model}).encode(),
                                                 method='DELETE', headers={'Content-Type': 'application/json'})
                    urllib.request.urlopen(req, timeout=60)
                finally:
                    rt.stop()
            else:
                from huggingface_hub import scan_cache_dir
                for folder in (ROOT / 'cache' / 'huggingface', ROOT / 'cache' / 'huggingface' / 'hub'):
                    info = scan_cache_dir(cache_dir=str(folder))
                    for item in [x for x in info.repos if x.repo_id == repo]:
                        if item.revisions:
                            info.delete_revisions(*[r.commit_hash for r in item.revisions]).execute()
            self.log('Usunięto: ' + repo)
            self.refresh_models()
        except Exception as e:
            self.log(f'Nie udało się usunąć {repo}: {e}')

    def save_log(self):
        p, _ = QFileDialog.getSaveFileName(self, 'Zapisz log', str(ROOT / 'logs' / 'vclipmk.log'), 'Log (*.log *.txt)')
        if p:
            try:
                paths.ensure_inside(p, 'zapis logu')
            except paths.ProjectWriteViolation as e:
                QMessageBox.warning(self, 'Zapis poza projektem', str(e))
                return
            Path(p).write_text(self.log_box.toPlainText(), encoding='utf-8')

    def analysis_folder(self):
        """Results of the current audio: projects/<stem>_<sha8> inside J:\VClipMk (P3.0)."""
        return paths.project_dir(self.current)


def _install_excepthook():
    """1.0.2: pythonw has no console: an exception in a GUI handler is written to logs/gui_errors.log and shown,
    instead of silently doing nothing."""
    import traceback

    def hook(et, ev, tb):
        text = ''.join(traceback.format_exception(et, ev, tb))
        try:
            log = paths.ensure_inside(paths.ROOT / 'logs' / 'gui_errors.log', 'log błędów GUI')
            with open(log, 'a', encoding='utf-8') as fh:
                fh.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} VClipMk {__version__}\n{text}\n")
        except Exception:  # noqa: BLE001
            pass
        print(text, file=sys.stderr)
        try:
            QMessageBox.warning(QApplication.activeWindow(), 'Błąd programu',
                                f'{ev}\n\nSzczegóły zapisano w logs\\gui_errors.log.')
        except Exception:  # noqa: BLE001
            pass
    sys.excepthook = hook


def main():
    _install_excepthook()
    app = QApplication(sys.argv)
    # 1.0.2: Qt's own texts in Polish (Tak / Nie / Anuluj in message boxes and dialogs)
    from PySide6.QtCore import QTranslator, QLibraryInfo, QLocale
    app._translators = []
    for name in ('qtbase', 'qtmultimedia'):
        tr = QTranslator(app)
        if tr.load(QLocale('pl_PL'), name, '_', QLibraryInfo.path(QLibraryInfo.TranslationsPath)):
            app.installTranslator(tr)
            app._translators.append(tr)
    w = MainWindow()
    w.show()
    return app.exec()
