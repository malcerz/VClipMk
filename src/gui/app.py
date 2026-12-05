from PySide6.QtWidgets import *
from PySide6.QtCore import Qt,QUrl,QTimer,QSignalBlocker
from PySide6.QtGui import QDragEnterEvent,QDropEvent
from PySide6.QtMultimedia import QMediaPlayer,QAudioOutput
from bisect import bisect_left
import pyqtgraph as pg, json, os, sys, importlib.util, shutil
from pathlib import Path
from src.audio.io import inspect_audio,SUPPORTED
from src.workers.analysis import AnalysisWorker
from src.project.result import export
ROOT=Path(__file__).resolve().parents[2]
DARK='QMainWindow,QWidget {background:#15171c;color:#e8eaf0;font:10pt "Segoe UI";} QLineEdit,QComboBox,QTableWidget,QTextEdit {background:#20232b;border:1px solid #363b46;padding:6px;color:#f5f6fa;} QPushButton {background:#343a48;border:0;border-radius:6px;padding:8px 13px;color:white;} QPushButton:hover {background:#48516a;} QTabBar::tab {padding:9px 16px;} QProgressBar {height:13px;border:0;background:#292d35;text-align:center;} QProgressBar::chunk {background:#69b5ff;} QHeaderView::section {background:#242832;padding:5px;border:0;}'
LIGHT='QMainWindow,QWidget {background:#f4f6fa;color:#1b2230;font:10pt "Segoe UI";} QLineEdit,QComboBox,QTableWidget,QTextEdit {background:white;border:1px solid #ccd3de;padding:6px;color:#151a22;} QPushButton {background:#e2e8f2;border:0;border-radius:6px;padding:8px 13px;color:#111;} QTabBar::tab {padding:9px 16px;} QProgressBar {height:13px;background:#d9e0eb;} QProgressBar::chunk {background:#2d78c8;}'
class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__();self.setWindowTitle('VClipMk — Music Analyzer 0.1.1');self.resize(1440,920);self.setAcceptDrops(True);self.result=None;self.worker=None;self.current='';self.setStyleSheet(DARK)
        self.player=QMediaPlayer(self);self.audio=QAudioOutput(self);self.player.setAudioOutput(self.audio);self.player.positionChanged.connect(self.sync_cursor);self.player.durationChanged.connect(lambda _:self.sync_cursor(self.player.position()));self.media_duration=0;self.last_position=0
        root=QWidget();lay=QVBoxLayout(root);self.setCentralWidget(root)
        top=QHBoxLayout();self.file=QLineEdit();self.file.setPlaceholderText('Upuść plik audio albo wybierz…');self.file.setReadOnly(True);pick=QPushButton('Wybierz plik');pick.clicked.connect(self.pick);top.addWidget(self.file,1);top.addWidget(pick);self.info=QLabel('');top.addWidget(self.info);lay.addLayout(top)
        row=QHBoxLayout();self.mode=QComboBox();self.mode.addItems(['Szybka','Pełna','Własna']);row.addWidget(QLabel('Tryb'));row.addWidget(self.mode);row.addWidget(QLabel('Precyzja AI'));self.precision=QComboBox();[(self.precision.addItem(label,data)) for label,data in [('Auto · 4-bit NF4','auto'),('8-bit','8-bit'),('BF16','bf16'),('CPU','cpu')]];row.addWidget(self.precision)
        self.custom_checks={}
        for name in ('Beat This!','Librosa','SongFormer','Music Flamingo'):
            c=QCheckBox(name);c.setChecked(name in ('Beat This!','Librosa'));self.custom_checks[name]=c;row.addWidget(c)
        self.mode.currentTextChanged.connect(self.apply_mode)
        for check in self.custom_checks.values():
            check.toggled.connect(lambda _:self.mode.setCurrentText('Własna'))
        self.analyze_btn=QPushButton('Analizuj');self.analyze_btn.clicked.connect(self.start);row.addWidget(self.analyze_btn);self.cancel_btn=QPushButton('Anuluj');self.cancel_btn.clicked.connect(self.cancel);self.cancel_btn.setEnabled(False);row.addWidget(self.cancel_btn)
        self.theme=QPushButton('Jasny motyw');self.theme.clicked.connect(self.toggle_theme);row.addWidget(self.theme);lay.addLayout(row)
        self.status=QLabel('Gotowy');self.progress=QProgressBar();lay.addWidget(self.status);lay.addWidget(self.progress)
        playback=QHBoxLayout();self.play=QPushButton('▶');self.play.clicked.connect(self.play_pause);playback.addWidget(self.play);stop=QPushButton('■');stop.clicked.connect(self.player.stop);playback.addWidget(stop);self.seek=QSlider(Qt.Horizontal);self.seek.sliderMoved.connect(self.player.setPosition);playback.addWidget(self.seek,1);self.clock=QLabel('0:00 / 0:00');playback.addWidget(self.clock);self.vol=QSlider(Qt.Horizontal);self.vol.setMaximumWidth(110);self.vol.setRange(0,100);self.vol.setValue(75);self.vol.valueChanged.connect(lambda v:self.audio.setVolume(v/100));playback.addWidget(QLabel('Głośność'));playback.addWidget(self.vol);lay.addLayout(playback)
        self.tabs=QTabWidget();lay.addWidget(self.tabs,1);self.make_summary();self.make_rhythm();self.make_structure();self.make_dsp();self.make_models();self.make_bench();self.make_log()
        self.log_box.append('VClipMk 0.1.1 — wyniki DSP i modeli są rozdzielone źródłem. Pełny tryb wykonuje silniki sekwencyjnie.')
    def apply_mode(self, mode):
        if mode == 'Własna':
            return
        for name, check in self.custom_checks.items():
            with QSignalBlocker(check):
                check.setChecked(mode == 'Pełna' or name in ('Beat This!', 'Librosa'))

    def make_summary(self):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(12)
        top = QHBoxLayout()
        self.metrics = {}
        for title in ('Czas trwania', 'BPM', 'Metrum', 'Tonacja', 'Gatunek'):
            card = QGroupBox(title)
            box = QVBoxLayout(card)
            value = QLabel('—')
            value.setWordWrap(True)
            value.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Preferred)
            value.setStyleSheet('font-size: 15pt; font-weight: 600;')
            box.addWidget(value)
            top.addWidget(card, 1)
            self.metrics[title] = value
        layout.addLayout(top)
        languages = QHBoxLayout()
        languages.addWidget(QLabel('Język wyników'))
        self.language = QComboBox()
        self.language.addItems(['EN', 'PL'])
        self.language.currentTextChanged.connect(self.refresh_summary)
        languages.addWidget(self.language)
        languages.addStretch()
        layout.addLayout(languages)
        self.engine_status = QLabel()
        self.engine_status.setWordWrap(True)
        layout.addWidget(self.engine_status)
        grid = QGridLayout()
        self.answer_labels = {}
        self.retry_buttons = {}
        titles = {'genre':'Gatunki i podgatunki','mood':'Klimat i emocje','instruments':'Instrumenty',
                  'vocals':'Wokal','production':'Charakter produkcji','dynamics':'Dynamika',
                  'summary':'Opis muzyki'}
        for i, (field, title) in enumerate(titles.items()):
            card = QGroupBox(title)
            box = QVBoxLayout(card)
            value = QLabel('Brak wyniku')
            value.setTextFormat(Qt.PlainText)
            value.setWordWrap(True)
            value.setTextInteractionFlags(Qt.TextSelectableByMouse)
            box.addWidget(value)
            retry = QPushButton('Ponów to pole')
            retry.setEnabled(False)
            retry.clicked.connect(lambda _, key=field:self.start(fields=[key]))
            box.addWidget(retry)
            self.answer_labels[field] = value
            self.retry_buttons[field] = retry
            grid.addWidget(card, i//2, i%2)
        layout.addLayout(grid)
        for title, attribute in [('Energia','energy_summary'),('Struktura utworu','structure_summary')]:
            chart = pg.PlotWidget(title=title)
            chart.setLabel('bottom','Czas','s')
            chart.setMinimumHeight(155)
            layout.addWidget(chart)
            setattr(self, attribute, chart)
        visual = QGroupBox('Sugestie wizualne')
        v = QVBoxLayout(visual)
        for title in ('Estetyka', 'Paleta kolorów', 'Tempo montażu', 'Ruch kamery'):
            v.addWidget(QLabel(title + ' · Brak wyniku'))
        layout.addWidget(visual)
        scroll.setWidget(panel)
        self.tabs.addTab(scroll, 'Podsumowanie')

    def refresh_summary(self, *_):
        if not self.result:
            return
        r = self.result
        answers = (r.get('music_flamingo') or {}).get('answers', {})
        polish = self.language.currentText() == 'PL'
        for field, label in self.answer_labels.items():
            value = answers.get(field)
            label.setText((value + ('\n[EN · brak tłumaczenia]' if polish else '')) if value else 'Brak wyniku')
            self.retry_buttons[field].setVisible(not bool(value))
            self.retry_buttons[field].setEnabled(not bool(value) and self.analyze_btn.isEnabled())
        bpm = r['tempo']['bpm']['value']
        meter = r['meter']['value']
        if isinstance(meter, dict):
            meter = meter.get('value')
        values = (f"{r['audio']['duration_seconds']:.1f} s", f"{bpm:.1f}" if bpm is not None else None,
                  meter, r['musical_key']['value'], answers.get('genre'))
        for label, value in zip(self.metrics.values(), values):
            label.setText(str(value) if value else 'Brak wyniku')
        self.engine_status.setText('  ·  '.join(f"{name}: {data['status']}" for name,data in r['model_metadata'].items()))
        self.energy_summary.clear()
        energy = r['energy_curve']
        if energy['time_seconds']:
            self.energy_summary.plot(energy['time_seconds'], energy['relative_energy'], pen='#45a0cb')
        self.structure_summary.clear()
        segments = r['manual_corrections']['sections'] or r['sections']['items'] or []
        for i, segment in enumerate(segments):
            start, end = segment['start'], segment['end']
            brush = ('#4c91c5','#cf9855','#51a994')[i%3]
            self.structure_summary.addItem(pg.BarGraphItem(x0=[start], x1=[end],height=[1],brush=brush))

    def make_rhythm(self):
        w=QWidget();v=QVBoxLayout(w);self.rhythm=pg.PlotWidget();self.rhythm.showGrid(x=True,y=True,alpha=.2);self.rhythm.setLabel('bottom','Czas','s');v.addWidget(self.rhythm);self.metro=QCheckBox('Metronom (beepy wykryte przez Beat This!)');self.metro.stateChanged.connect(self.toggle_metro);v.addWidget(self.metro);self.metro_timer=QTimer(self);self.metro_timer.timeout.connect(self.tick_metro);self.metro_times=[];self.metro_index=0;self.rhythm.scene().sigMouseClicked.connect(self.seek_plot);self.tabs.addTab(w,'Rytm')
    def make_structure(self):
        w=QWidget();v=QVBoxLayout(w);self.structure_plot=pg.PlotWidget();self.structure_plot.setLabel('bottom','Czas','s');v.addWidget(self.structure_plot);self.sections=QTableWidget(0,7);self.sections.setHorizontalHeaderLabels(['#','Początek','Koniec','Długość','Typ / etykieta','Śr. BPM','Śr. energia']);self.sections.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch);v.addWidget(self.sections);save=QPushButton('Zapisz korekty segmentów');save.clicked.connect(self.manual_sections);v.addWidget(save);self.tabs.addTab(w,'Struktura')
    def make_dsp(self):
        w=QWidget();v=QVBoxLayout(w);self.dsp_plot=pg.PlotWidget();self.dsp_plot.setLabel('bottom','Czas','s');self.dsp_plot.addLegend();v.addWidget(self.dsp_plot);self.extra_plot=pg.PlotWidget();self.extra_plot.setLabel('bottom','Czas','s');v.addWidget(self.extra_plot);self.tabs.addTab(w,'Analiza DSP')
    def make_models(self):
        w=QWidget();v=QVBoxLayout(w);self.model_table=QTableWidget(0,6);self.model_table.setHorizontalHeaderLabels(['Model','Instalacja','Backend','Precyzja','Licencja','Akcje']);self.model_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch);v.addWidget(self.model_table);self.refresh_models();self.tabs.addTab(w,'Modele')
    def make_bench(self):
        w=QWidget();v=QVBoxLayout(w);self.bench_box=QTextEdit();self.bench_box.setReadOnly(True);v.addWidget(self.bench_box);self.tabs.addTab(w,'Benchmark')
    def make_log(self):
        w=QWidget();v=QVBoxLayout(w);bar=QHBoxLayout();copy=QPushButton('Kopiuj');copy.clicked.connect(lambda:QApplication.clipboard().setText(self.log_box.toPlainText()));save=QPushButton('Zapisz log');save.clicked.connect(self.save_log);bar.addWidget(copy);bar.addWidget(save);v.addLayout(bar);self.log_box=QTextEdit();self.log_box.setReadOnly(True);v.addWidget(self.log_box);self.tabs.addTab(w,'Log')
    def log(self,s):self.log_box.append(s)
    def pick(self):
        p,_=QFileDialog.getOpenFileName(self,'Wybierz plik audio',str(ROOT), 'Audio (*.mp3 *.wav *.flac *.m4a *.ogg)')
        if p:self.set_file(p)
    def set_file(self,p):
        if Path(p).suffix.lower() not in SUPPORTED:return
        if self.worker and self.worker.isRunning():return
        self.result=None
        for label in [*self.metrics.values(), *self.answer_labels.values()]:
            label.setText('Brak wyniku')
        for retry in self.retry_buttons.values():
            retry.setEnabled(False)
        for chart in (self.rhythm,self.energy_summary,self.structure_summary,self.structure_plot,self.dsp_plot,self.extra_plot):
            chart.clear()
        self.engine_status.clear()
        self.sections.setRowCount(0)
        self.toggle_metro(False)
        self.media_duration=0;self.current=str(Path(p));self.file.setText(self.current)
        try:m=inspect_audio(p);self.media_duration=round(1000*(m['duration'] or 0));self.info.setText(f"{Path(p).name} · {m['duration'] or 0:.1f} s")
        except Exception as e:self.info.setText(Path(p).name);self.log(f'Metadane: {e}')
        self.player.setSource(QUrl.fromLocalFile(self.current));self.sync_cursor(0);self.log('Wybrano '+self.current)
    def dragEnterEvent(self,e):
        if e.mimeData().hasUrls():e.acceptProposedAction()
    def dropEvent(self,e):
        if e.mimeData().hasUrls():self.set_file(e.mimeData().urls()[0].toLocalFile())
    def start(self, checked=False, fields=None):
        if self.worker and self.worker.isRunning():return
        self.retrying_fields=fields
        if not self.current:QMessageBox.information(self,'Brak pliku','Najpierw wybierz plik audio.');return
        engines = {'Music Flamingo'} if fields else {name for name, check in self.custom_checks.items() if check.isChecked()}
        for retry in self.retry_buttons.values():
            retry.setEnabled(False)
        self.progress.setValue(0);self.analyze_btn.setEnabled(False);self.cancel_btn.setEnabled(True);self.status.setText('Uruchamianie…');self.worker=AnalysisWorker(self.current,engines,self.precision.currentData(),fields=fields);self.worker.progress.connect(self.on_progress);self.worker.finished_result.connect(self.on_result);self.worker.failed.connect(self.on_failed);self.worker.start()
    def cancel(self):
        if self.worker:self.worker.cancel();self.status.setText('Anulowanie po bezpiecznej granicy etapu…')
    def on_progress(self,s,p):self.status.setText(s);self.progress.setValue(p);self.log(s)
    def on_failed(self,s):self.analyze_btn.setEnabled(True);self.cancel_btn.setEnabled(False);self.status.setText(s.splitlines()[0]);self.log(s);self.refresh_summary()
    def on_result(self,r):
        if self.retrying_fields and self.result:
            from src.project.result import build
            from types import SimpleNamespace
            previous = self.result
            old = previous.get('music_flamingo') or {}
            new = r.get('music_flamingo') or {}
            merged = {**old, **new}
            merged['answers'] = {**old.get('answers', {}), **new.get('answers', {})}
            merged['attempts'] = {**old.get('attempts', {}), **new.get('attempts', {})}
            merged['status'] = 'success' if len(merged['answers']) == 7 else 'partial' if merged['answers'] else new.get('status','failed')
            metadata = previous['audio']
            audio = SimpleNamespace(path=Path(metadata['path']), duration=metadata['duration_seconds'],
                sr=metadata['analysis_sample_rate'], sample_rate_original=metadata['sample_rate_original'],
                channels=metadata['channels'], sha256=metadata['sha256'])
            r = build(audio, previous['_dsp_runtime'], previous['_beat_runtime'], previous['_song_runtime'],
                      merged, {**previous['benchmark'], **r['benchmark']}, r['warnings'])
            for key in ('_dsp_runtime','_beat_runtime','_song_runtime','_waveform'):
                r[key] = previous[key]
            r['model_metadata'] = previous['model_metadata']
            r['model_metadata']['Music Flamingo 2601']['status'] = merged['status']
            r['manual_corrections'] = previous['manual_corrections']
        self.result=r
        self.analyze_btn.setEnabled(True)
        self.cancel_btn.setEnabled(False)
        states = {item['status'] for item in r['model_metadata'].values()} - {'success','skipped'}
        self.status.setText('Analiza ma niepełne wyniki' if states else 'Analiza zakończona')
        self.render(r)
        self.log(json.dumps({'audio':r['audio'],'models':r['model_metadata'],'warnings':r['warnings']},ensure_ascii=False))
        folder=Path(self.current).parent/(Path(self.current).stem+'_analysis')
        try:export(r,folder);self.log(f'Automatyczny eksport: {folder}')
        except Exception as e:self.log(f'Błąd eksportu: {e}')
    def render(self,r):
        self.refresh_summary();self.draw_rhythm(r);self.draw_structure(r);self.draw_dsp(r);self.bench_box.setPlainText(json.dumps(r.get('benchmark',{}),indent=2,ensure_ascii=False)+'\n\n'+ '\n'.join(r.get('warnings',[])))
    def draw_rhythm(self,r):
        self.rhythm.clear()
        wave = r.get('_waveform')
        if wave:
            top = self.rhythm.plot(wave['seconds'],wave['high'],pen='#69b5ff')
            bottom = self.rhythm.plot(wave['seconds'],wave['low'],pen='#69b5ff')
            self.rhythm.addItem(pg.FillBetweenItem(top,bottom,brush=(105,181,255,90)))
            peak = max(wave['high'],default=1)
        else:
            d=r['_dsp_runtime']
            self.rhythm.plot(d['time_axis'],d['rms'],pen='#69b5ff')
            peak=max(d['rms'],default=1)
        beats = r['beats']['items'] or []
        if beats:
            self.rhythm.addItem(pg.ScatterPlotItem(beats,[peak*.9]*len(beats),symbol='|',
                                size=10,pen=pg.mkPen('#ffb14d'),name='Beat'))
        for x in r.get('downbeats',{}).get('items') or []:self.rhythm.addLine(x= x,pen=pg.mkPen('#ef5c75',width=2))
        self.playhead=self.rhythm.addLine(x=self.player.position()/1000,pen=pg.mkPen("#ffffff",width=2));self.toggle_metro(self.metro.isChecked())
    def seek_plot(self,event):
        if event.button()==Qt.LeftButton:
            pt=self.rhythm.plotItem.vb.mapSceneToView(event.scenePos());self.player.setPosition(int(max(0,pt.x())*1000))
    def draw_structure(self,r):
        self.structure_plot.clear();self.structure_plot.setTitle("");self.sections.setRowCount(0);secs=r.get('sections',{}).get('items') or [];colors=['#5aa9e6','#f28f3b','#70c1b3','#c77dff','#f2cc8f']
        for i,s in enumerate(secs):
            x=s.get('start',0);dur=s.get('duration',s.get('end',x)-x);bar=pg.BarGraphItem(x=[x+dur/2],height=[1],width=[max(.01,dur)],brush=colors[i%len(colors)]);self.structure_plot.addItem(bar);row=self.sections.rowCount();self.sections.insertRow(row)
            vals=[i+1,x,s.get('end'),dur,s.get('label'),None,None]
            for col,val in enumerate(vals):it=QTableWidgetItem('' if val is None else str(val));self.sections.setItem(row,col,it)
        if not secs:self.structure_plot.setTitle('SongFormer nie zwrócił segmentów — brak segmentacji zastępczej.')
    def draw_dsp(self,r):
        d=r['_dsp_runtime'];self.dsp_plot.clear();t=d.get('time_axis',[])
        for key,label,color in [('rms','RMS','#60a5fa'),('energy','Energia','#f59e0b'),('onset_strength','Onset','#f87171')]:
            y=d.get(key,[])
            if len(y):self.dsp_plot.plot(t[:len(y)],y,pen=pg.mkPen(color,width=1),name=label)
        self.extra_plot.clear();c=d.get('chroma',[]);self.extra_plot.plot(range(len(c)),c,pen=pg.mkPen('#a78bfa',width=2));self.extra_plot.setTitle('Chroma (średnia 12 klas wysokości) · widmo mel dostępne w analysis.json')
    def manual_sections(self):
        if not self.result:return
        old=self.result['sections'].get('items') or []; corrections=[]
        for row in range(self.sections.rowCount()):
            try:
                orig=old[row] if row<len(old) else {}; start=float(self.sections.item(row,1).text());end=float(self.sections.item(row,2).text());label=self.sections.item(row,4).text();corrections.append({'index':row+1,'start':start,'end':end,'label':label,'original':orig,'source':'manual'})
            except Exception:continue
        if len(corrections)!=len(old) or any(not (0 <= x['start'] < x['end'] <= self.result['audio']['duration_seconds']+.05)
                or i and x['start'] < corrections[i-1]['end'] for i,x in enumerate(corrections)):
            QMessageBox.warning(self,'Granice segmentów','Sprawdź zakresy i kolejność segmentów.')
            return
        self.result['manual_corrections']={'sections':corrections};folder=Path(self.current).parent/(Path(self.current).stem+'_analysis');export(self.result,folder);self.refresh_summary();self.log('Zapisano ręczne korekty bez nadpisywania oryginalnego wyjścia SongFormer.')
    def sync_cursor(self,pos):
        dur = self.player.duration() or self.media_duration
        self.seek.setRange(0, dur)
        if not self.seek.isSliderDown():
            self.seek.setValue(pos)
        self.clock.setText(f'{pos//60000}:{(pos//1000)%60:02d} / {dur//60000}:{(dur//1000)%60:02d}')
        if getattr(self,'playhead',None):
            self.playhead.setValue(pos/1000)
        if abs(pos-self.last_position)>300 and hasattr(self,'metro_times'):
            self.metro_index=bisect_left(self.metro_times,pos/1000)
        self.last_position=pos

    def play_pause(self):
        if self.player.playbackState()==QMediaPlayer.PlayingState:self.player.pause();self.play.setText('▶')
        else:self.player.play();self.play.setText('Ⅱ')
    def toggle_metro(self,state):
        self.metro_times=(self.result or {}).get('beats',{}).get('items') or []
        if state and self.metro_times:self.metro_index=bisect_left(self.metro_times,self.player.position()/1000);self.metro_timer.start(25)
        else:self.metro_timer.stop()
    def tick_metro(self):
        if self.player.playbackState()!=QMediaPlayer.PlayingState:return
        now=self.player.position()/1000
        while self.metro_index<len(self.metro_times) and self.metro_times[self.metro_index]<now:
            if abs(self.metro_times[self.metro_index]-now)<.04: QApplication.beep()
            self.metro_index+=1
    def toggle_theme(self):
        dark=self.theme.text()=='Jasny motyw';self.setStyleSheet(LIGHT if dark else DARK);self.theme.setText('Ciemny motyw' if dark else 'Jasny motyw')
    def refresh_models(self):
        rows=[('Music Flamingo 2601','nvidia/music-flamingo-2601-hf','NVIDIA OneWay Noncommercial'),('Beat This! final0','beat-this / final0','MIT'),('SongFormer','ASLP-lab/SongFormer','sprawdź LICENSE repozytorium')]
        repos={};
        try:
            from huggingface_hub import scan_cache_dir
            for folder in (ROOT/'cache'/'huggingface', ROOT/'cache'/'huggingface'/'hub'):
                repos.update({x.repo_id:x for x in scan_cache_dir(cache_dir=str(folder)).repos})
        except Exception:pass
        self.model_table.setRowCount(0)
        for name,repo,license in rows:
            row=self.model_table.rowCount();self.model_table.insertRow(row)
            if repo.startswith('beat-this'):
                ckpt=ROOT/'cache'/'torch'/'hub'/'checkpoints'/'beat_this-final0.ckpt';status='Pobrany' if ckpt.exists() else 'Niepobrany';size=ckpt.stat().st_size if ckpt.exists() else 0
            else:
                info=repos.get(repo);status='Pobrany' if info else 'Niepobrany';size=info.size_on_disk if info else 0
            fields=[name,status,('CUDA SM 12.0' if self.cuda_available() else 'CPU'),self.precision.currentText(),license+(f' · {size/1024**3:.2f} GB' if size else '')]
            for col,val in enumerate(fields):self.model_table.setItem(row,col,QTableWidgetItem(val))
            box=QWidget();bar=QHBoxLayout(box);bar.setContentsMargins(0,0,0,0)
            for title,fn in [('Pobierz',self.download_model),('Przetestuj',self.test_model),('Usuń',self.remove_model)]:
                btn=QPushButton(title);btn.clicked.connect(lambda _,r=repo,f=fn:f(r));bar.addWidget(btn)
            self.model_table.setCellWidget(row,5,box)
    def cuda_available(self):
        try:import torch;return torch.cuda.is_available()
        except Exception:return False
    def download_model(self,repo):
        from PySide6.QtCore import QRunnable,QThreadPool
        class Job(QRunnable):
            def run(job):
                try:
                    if repo.startswith('beat-this'):
                        import torch
                        torch.hub.load_state_dict_from_url('https://cloud.cp.jku.at/public.php/dav/files/7ik4RrBKTS273gp/final0.ckpt',file_name='beat_this-final0.ckpt',map_location='cpu')
                    else:
                        from huggingface_hub import snapshot_download
                        snapshot_download(repo_id=repo,cache_dir=str(ROOT/'cache'/'huggingface'))
                    QTimer.singleShot(0,lambda:(self.log(f'Pobrano: {repo}'),self.refresh_models()))
                except Exception as e:QTimer.singleShot(0,lambda:self.log(f'Błąd pobierania {repo}: {e}'))
        if not hasattr(self,'pool'):self.pool=QThreadPool()
        self.pool.start(Job());self.log('Pobieranie w tle do lokalnego cache J: '+repo)
    def test_model(self,repo):
        if not self.current:QMessageBox.information(self,'Test modelu','Najpierw wybierz plik audio do testu.');return
        engine='Beat This!' if repo.startswith('beat-this') else ('SongFormer' if repo=='ASLP-lab/SongFormer' else 'Music Flamingo')
        worker=AnalysisWorker(self.current,{engine,'Librosa'},self.precision.currentData());worker.finished_result.connect(lambda result:self.log(f"Test {engine}: zakończony; benchmark={json.dumps(result.get('benchmark',{}).get(engine,{}),ensure_ascii=False)}; ostrzeżenia={result.get('warnings',[])}"));worker.failed.connect(lambda error:self.log(f'Test {engine} nieudany: {error.splitlines()[0]}'));worker.progress.connect(lambda text,_:self.status.setText('Test modelu: '+text));worker.finished.connect(lambda:self.refresh_models());self.model_workers=getattr(self,'model_workers',[]);self.model_workers.append(worker);worker.start();self.log(f'Uruchomiono rzeczywisty test {engine} na {Path(self.current).name}.')
    def remove_model(self,repo):
        if QMessageBox.question(self,'Usuń model',f'Usunąć lokalny cache modelu {repo}?')!=QMessageBox.Yes:return
        try:
            if repo.startswith('beat-this'):
                target=ROOT/'cache'/'torch'/'hub'/'checkpoints'/'beat_this-final0.ckpt'
                if target.exists():target.unlink()
            else:
                from huggingface_hub import scan_cache_dir
                info=scan_cache_dir(cache_dir=str(ROOT/'cache'/'huggingface'));matches=[x for x in info.repos if x.repo_id==repo]
                for item in matches:
                    if item.revisions:info.delete_revisions(*[r.commit_hash for r in item.revisions]).execute()
            self.log('Usunięto cache: '+repo);self.refresh_models()
        except Exception as e:self.log(f'Nie udało się usunąć {repo}: {e}')
    def save_log(self):
        p,_=QFileDialog.getSaveFileName(self,'Zapisz log',str(ROOT/'logs'/'vclipmk.log'),'Log (*.log *.txt)')
        if p:Path(p).write_text(self.log_box.toPlainText(),encoding='utf-8')
def main():
    app=QApplication(sys.argv);w=MainWindow();w.show();return app.exec()
