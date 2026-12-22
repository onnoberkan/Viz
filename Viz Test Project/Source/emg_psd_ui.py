"""One session-wide, nonmodal window for spectra from multiple EMG selections."""
from collections import deque
import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt, QItemSelectionModel
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QDialog, QDoubleSpinBox,
    QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPushButton, QSplitter, QVBoxLayout, QWidget)

from emg_psd import read_segment_psds
from shift_zoom import ShiftXWheelFilter


STAGES = (('raw','Raw EMG',Qt.DashLine), ('bandpass','Bandpassed',Qt.SolidLine),
          ('envelope','Hilbert envelope',Qt.DotLine), ('rms','RMS',Qt.DashDotLine))
COLORS = ('#2878B5','#D55E00','#238B45','#9467BD','#A83B75','#927331','#168B91','#5C60BF')


class EmgPsdDialog(QDialog):
    def __init__(self, viewer):
        super().__init__(viewer)
        self.viewer=viewer;self.entries={};self.queue=deque();self.active=None;self.serial=0;self.closing=False
        self.setWindowTitle('EMG PSD comparison');self.resize(1190,700)
        layout=QVBoxLayout(self)
        note=QLabel('In Crop Data, enable Select PSD segment and drag across an EMG trace. '
            'Add more selections from this or another recording; each keeps the filter settings used when added. '
            'Closing this window clears all segments and cancels pending calculations.')
        note.setWordWrap(True);layout.addWidget(note)
        controls=QHBoxLayout();controls.addWidget(QLabel('Show:'));self.stage_checks={}
        for name,label,style in STAGES:
            check=QCheckBox(label);check.setChecked(name in ('raw','bandpass'))
            check.setToolTip(label+': '+{Qt.DashLine:'dashed',Qt.SolidLine:'solid',Qt.DotLine:'dotted',Qt.DashDotLine:'dash-dot'}[style]+' line. Segment color identifies its recording and interval.')
            check.toggled.connect(self.redraw);self.stage_checks[name]=check;controls.addWidget(check)
        self.db=QCheckBox('dB');self.db.setChecked(True);self.db.toggled.connect(self.redraw);controls.addWidget(self.db)
        controls.addStretch(1);controls.addWidget(QLabel('Max frequency'))
        self.max_frequency=QDoubleSpinBox();self.max_frequency.setRange(.1,100000.);self.max_frequency.setValue(500.)
        self.max_frequency.setSuffix(' Hz');self.max_frequency.setKeyboardTracking(False)
        self.max_frequency.valueChanged.connect(self.set_frequency_range);controls.addWidget(self.max_frequency)
        fit=QPushButton('Fit view');fit.setAutoDefault(False);fit.clicked.connect(lambda:self.redraw(reset=True));controls.addWidget(fit)
        layout.addLayout(controls)
        split=QSplitter(Qt.Horizontal);left=QWidget();ll=QVBoxLayout(left);ll.setContentsMargins(0,0,0,0)
        ll.addWidget(QLabel('Segments · tick to compare'))
        self.list=QListWidget();self.list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.list.itemChanged.connect(self.redraw);self.list.currentItemChanged.connect(self.describe)
        ll.addWidget(self.list,1);buttons=QHBoxLayout()
        for label,action in (('Remove selected',self.remove_selected),('Clear all',self.clear_entries)):
            button=QPushButton(label);button.setAutoDefault(False);button.clicked.connect(action);buttons.addWidget(button)
        ll.addLayout(buttons);split.addWidget(left)
        right=QWidget();rl=QVBoxLayout(right);rl.setContentsMargins(0,0,0,0)
        self.plot=pg.PlotWidget(background='w');self.plot.showGrid(x=True,y=True,alpha=.15)
        self.plot.getViewBox().setAutoVisible(y=True)
        self.plot.setLabel('bottom','Frequency (Hz)');self.plot.setMenuEnabled(False)
        self.legend=self.plot.addLegend(offset=(10,10));self.shift_zoom_filter=ShiftXWheelFilter(self.plot)
        for axis in ('left','bottom'):self.plot.getAxis(axis).enableAutoSIPrefix(False)
        rl.addWidget(self.plot,1)
        self.details=QLabel('No segments yet.');self.details.setWordWrap(True);self.details.setTextInteractionFlags(Qt.TextSelectableByMouse)
        rl.addWidget(self.details);split.addWidget(right);split.setSizes([370,820]);layout.addWidget(split,1)
        method=QLabel('Welch PSD: native samples, Hann windows up to 2 s, 50% overlap, mean removed per window. '
            'No window crosses a recording gap. Run estimates are weighted by complete window count. '
            'Power uses native amplitude units²/Hz; dB = 10·log₁₀(PSD), referenced to 1 native unit²/Hz. '
            'Raw dashed · Bandpassed solid · Hilbert envelope dotted · RMS dash-dot. No amplitude normalization.')
        method.setObjectName('muted');method.setWordWrap(True);layout.addWidget(method)
        self.status=QLabel();layout.addWidget(self.status);self.redraw(reset=True)
        self.finished.connect(lambda _:self.clear_entries())

    def add_segment(self, *, patient, recording, channel, start, end, duration, settings, source_cache, wave_cache):
        if self.closing:return
        self.serial+=1;key=self.serial
        color=COLORS[(key-1)%len(COLORS)]
        label=f'{key}. {patient} · {recording}\n{channel.name} · {start:.3f}–{end:.3f} s'
        item=QListWidgetItem();item.setData(Qt.UserRole,key)
        item.setFlags(Qt.ItemIsEnabled|Qt.ItemIsSelectable|Qt.ItemIsUserCheckable);item.setCheckState(Qt.Checked)
        item.setForeground(QColor(color))
        entry=dict(key=key,item=item,label=label,color=color,settings=tuple(settings),result=None,error=None,
                   cancelled=False,start=start,end=end)
        self.entries[key]=entry;self.update_item(entry);self.list.addItem(item)
        self.list.setCurrentItem(item,QItemSelectionModel.ClearAndSelect)
        self.queue.append((entry,channel,duration,source_cache,wave_cache));self.start_next()
        self.show();self.raise_();self.activateWindow()

    def update_item(self,entry):
        result=entry['result'];low,high,rms=entry['settings']
        state=(f"Δf {result['resolution_hz']:.3g} Hz" if result else 'Failed: '+entry['error'] if entry['error'] else 'Calculating…')
        text=f"{entry['label']}\n{low:g}–{high:g} Hz · RMS {rms:g} ms · {state}"
        entry['item'].setText(text);entry['item'].setToolTip(text)

    def start_next(self):
        if self.active is not None or self.closing:return
        if not self.queue:self.update_status();return
        entry,channel,duration,source_cache,wave_cache=self.queue.popleft();self.active=entry
        start,end,settings=entry['start'],entry['end'],entry['settings']
        def calculate():
            try:
                return read_segment_psds(channel,start,end,duration,settings,source_cache,wave_cache,
                                        cancelled=lambda:entry['cancelled']),None
            except Exception as error:return None,str(error)
        def loaded(value):
            self.active=None
            if entry['key'] in self.entries and not entry['cancelled']:
                entry['result'],entry['error']=value
                had_curves=bool(self.plot.listDataItems())
                self.update_item(entry);self.redraw(reset=not had_curves);self.describe()
            self.start_next()
        self.viewer.submit('emg_psd',calculate,loaded);self.update_status()

    def update_status(self):
        ready=sum(entry['result'] is not None for entry in self.entries.values())
        pending=sum(entry['result'] is None and entry['error'] is None for entry in self.entries.values())
        self.status.setText(f'{len(self.entries)} segments · {ready} ready'+(f' · {pending} calculating or queued' if pending else ''))

    def describe(self,*_):
        item=self.list.currentItem();entry=self.entries.get(item.data(Qt.UserRole)) if item else None
        if entry is None:self.details.setText('Select a segment to see its analysis details.');return
        result=entry['result']
        text=entry['label'].replace('\n',' · ')
        if result:
            text+=(f" · {result['used_seconds']:.3f} s analyzed in {result['runs']} continuous run(s), "
                f"{result['windows']} Welch windows of {result['window_seconds']:.3f} s · Δf {result['resolution_hz']:.3g} Hz.")
            if result['warnings']:text+=' '+ ' '.join(result['warnings'])
        else:text+=' · '+(entry['error'] or 'Calculating…')
        self.details.setText(text)

    def redraw(self,*_,reset=False):
        if not hasattr(self,'plot'):return
        box=self.plot.getViewBox();previous=box.viewRange() if self.plot.listDataItems() and not reset else None
        self.plot.clear();self.legend.clear()
        self.plot.setLabel('left','PSD (dB re 1 native unit²/Hz)' if self.db.isChecked() else 'PSD (native units²/Hz)')
        for entry in self.entries.values():
            result=entry['result']
            if result is None or entry['item'].checkState()!=Qt.Checked:continue
            for name,label,style in STAGES:
                if not self.stage_checks[name].isChecked() or name not in result['powers']:continue
                power=result['powers'][name]
                y=10*np.log10(np.maximum(power,np.finfo(float).tiny)) if self.db.isChecked() else power
                self.plot.plot(result['frequency'],y,pen=pg.mkPen(entry['color'],width=1.6,style=style),
                               name=f"{entry['key']} · {label}")
        if previous:
            self.plot.setXRange(*previous[0],padding=0)
            # Unit/visibility changes need a fresh power range, but keep frequency zoom.
            self.plot.enableAutoRange(axis='y')
        else:self.set_frequency_range()
        self.update_status()

    def set_frequency_range(self,*_):
        self.plot.setXRange(0,self.max_frequency.value(),padding=0);self.plot.enableAutoRange(axis='y')

    def remove_selected(self):
        self.remove_entries({item.data(Qt.UserRole) for item in self.list.selectedItems()})

    def clear_entries(self):self.remove_entries(set(self.entries))

    def remove_entries(self,keys):
        self.list.blockSignals(True)
        for key in keys:
            entry=self.entries.pop(key,None)
            if entry:
                entry['cancelled']=True;self.list.takeItem(self.list.row(entry['item']))
        self.list.blockSignals(False)
        self.queue=deque(job for job in self.queue if job[0]['key'] not in keys)
        self.redraw();self.describe();self.update_status()

    def shutdown(self):
        self.closing=True
        if self.active:self.active['cancelled']=True
        self.queue.clear();self.close()
