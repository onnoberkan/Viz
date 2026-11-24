"""Participant review window for spike crops, EMG tremor spans and ECoG choices."""

import json
from pathlib import Path
import sqlite3

import pyqtgraph as pg
from PySide6.QtCore import Qt, QEvent
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFileDialog, QHBoxLayout,
    QLabel, QListWidget, QListWidgetItem, QMessageBox, QPushButton, QSpinBox, QSplitter, QVBoxLayout, QWidget, QScrollArea, QLayout)

import alpha_reader as reader
from crop_data import CropStore, use_selected_cluster
from channel_roles import ChannelRoleStore, role_for
from recording_spans import SpanStore
from spike_sorting import SpikeSortStore, channel_identity
from unit_acceptance import UnitAcceptanceStore


class EmgPanel(QWidget):
    """One channel's waveform and saved tremor annotations."""
    def __init__(self, dialog, channel):
        super().__init__()
        self.dialog=dialog;self.channel=channel;self.key=channel_identity(channel)
        self.regions=[];self.curves=[]
        layout=QVBoxLayout(self)
        row=QHBoxLayout();self.title=QLabel();row.addWidget(self.title,1)
        self.add_button=QPushButton('Add tremor segment');row.addWidget(self.add_button)
        layout.addLayout(row)
        self.plot=pg.PlotWidget(background='w');self.plot.setMinimumHeight(220)
        self.plot.setMaximumHeight(280);self.plot.showGrid(x=True,y=True,alpha=.1)
        self.plot.setLabel('bottom','Recorded time (s)');self.plot.setLabel('left','EMG (native counts)')
        self.plot.setDownsampling(auto=True,mode='peak');self.plot.setClipToView(True)
        self.plot.viewport().installEventFilter(self);layout.addWidget(self.plot)
        self.load_status=QLabel('Loading EMG trace…');layout.addWidget(self.load_status)
        row=QHBoxLayout();row.addWidget(QLabel('Tremor segments (seconds)'),1)
        self.remove_button=QPushButton('Remove selected segment');row.addWidget(self.remove_button)
        layout.addLayout(row)
        self.segments=QListWidget();self.segments.setFixedHeight(85);layout.addWidget(self.segments)
        self.add_button.clicked.connect(self.add_segment);self.remove_button.clicked.connect(self.remove_segment)
        for start,end in dialog.review.tremors.get(self.key,[]):self.make_region(start,end)
        self.update_segment_labels()
        self.apply_range()

    def eventFilter(self, watched, event):
        if event.type()==QEvent.Wheel and watched is self.plot.viewport() and not event.modifiers():
            delta=event.pixelDelta().y() or event.angleDelta().y()/120*60
            if delta:
                bar=self.dialog.emg_scroll.verticalScrollBar();bar.setValue(bar.value()-round(delta))
                event.accept();return True
        return super().eventFilter(watched,event)

    def apply_range(self):
        span=self.dialog.store.effective_crop(self.dialog.view,self.dialog.review)
        start,end=(span.start,span.end) if span else (0.,max(self.dialog.view.duration,1e-6))
        self.plot.setLimits(xMin=start,xMax=end);self.plot.setXRange(start,end,padding=0)
        self.add_button.setEnabled(self.dialog.view.duration>0)
        return start,end

    def set_pieces(self, pieces, error=None):
        for curve in self.curves:self.plot.removeItem(curve)
        self.curves=[]
        for piece in pieces:
            self.curves.append(self.plot.plot(piece['x'],piece['y'],pen=pg.mkPen('#4A6FA5',width=1)))
        self.apply_range()
        self.load_status.setText(f'Could not load EMG: {error}' if error else 'Drag a shaded segment or its edges to adjust its times. Control-scroll zooms this graph.')

    def make_region(self,start,end):
        region=pg.LinearRegionItem((start,end),bounds=(0.,self.dialog.view.duration),movable=True)
        region.setZValue(10);self.plot.addItem(region);self.regions.append(region)
        self.segments.addItem(QListWidgetItem())
        region.sigRegionChangeFinished.connect(self.save_regions)
        self.update_segment_labels()

    def update_segment_labels(self):
        for i,region in enumerate(self.regions):
            start,end=region.getRegion();self.segments.item(i).setText(f'{start:.3f}–{end:.3f} s')
        self.title.setText(f'{self.channel.name} · {len(self.regions)} saved tremor segment(s)')

    def save_regions(self):
        intervals=sorted((list(map(float,r.getRegion())) for r in self.regions),key=lambda pair:pair[0])
        self.dialog.review.tremors[self.key]=[pair for pair in intervals if pair[1]>pair[0]]
        self.update_segment_labels()
        if self.dialog.save():self.dialog.message.setText(f'Tremor segments saved for {self.channel.name}.')

    def add_segment(self):
        if self.dialog.view.duration<=0:return
        lo,hi=self.plot.getViewBox().viewRange()[0]
        start=max(0.,min(self.dialog.view.duration,lo+(hi-lo)*.4))
        end=min(self.dialog.view.duration,lo+(hi-lo)*.6)
        if end<=start:return
        self.make_region(start,end);self.save_regions()

    def remove_segment(self):
        index=self.segments.currentRow()
        if index<0 or index>=len(self.regions):return
        region=self.regions.pop(index);self.plot.removeItem(region)
        self.segments.takeItem(index);self.save_regions()


class CropDialog(QDialog):
    def __init__(self, viewer, views):
        super().__init__(viewer)
        self.viewer=viewer;self.flags=viewer.flags;self.store=CropStore(self.flags)
        self.patient=viewer.patient;self.views=list(views)
        self.view=None;self.review=None;self.channels=[];self.sorted={};self.roles={};self.emg_panels={};self.emg_revision=0
        self.good_saved=False;self.good_filter_changed=False
        self.setWindowTitle(f'Crop Data · {self.patient}')
        self.resize(1180,760)
        layout=QVBoxLayout(self)
        intro=QLabel('Review each recording. Choose its saved spike channel, mark EMG tremor segments, and check good ECoG channels. Changes save to Viz Test automatically.')
        intro.setWordWrap(True);layout.addWidget(intro)
        split=QSplitter(Qt.Horizontal);layout.addWidget(split,1)
        left=QWidget();ll=QVBoxLayout(left);ll.addWidget(QLabel('Recordings'))
        self.recordings=QListWidget();ll.addWidget(self.recordings,1);split.addWidget(left)
        right=QWidget();rl=QVBoxLayout(right);split.addWidget(right);split.setSizes([290,890])
        crop_row=QHBoxLayout();crop_row.addWidget(QLabel('Spike channel'))
        self.spike_channel=QComboBox();crop_row.addWidget(self.spike_channel,1)
        self.good_recording=QCheckBox('Good recording');self.good_recording.setEnabled(False)
        self.good_recording.setToolTip('Mark the selected recording as good. Changes save automatically.')
        self.good_recording.toggled.connect(self.mark_good_recording);crop_row.addWidget(self.good_recording)
        rl.addLayout(crop_row)
        crop_row=QHBoxLayout();crop_row.addWidget(QLabel('Crop To'))
        self.crop_mode=QComboBox();self.crop_mode.addItem('Span','span')
        self.crop_mode.addItem('Whole recording','whole_recording')
        self.crop_mode.addItem('First N spikes in selected cluster','first_n_spikes');crop_row.addWidget(self.crop_mode)
        self.spike_count=QSpinBox();self.spike_count.setRange(2,1000000000);self.spike_count.setValue(1000)
        self.spike_count.setSuffix(' spikes');self.spike_count.setEnabled(False);crop_row.addWidget(self.spike_count)
        self.crop_mode.currentIndexChanged.connect(lambda: self.spike_count.setEnabled(self.crop_mode.currentData()=='first_n_spikes'))
        self.crop_button=QPushButton('Apply range');crop_row.addWidget(self.crop_button)
        rl.addLayout(crop_row)
        self.crop_status=QLabel();self.crop_status.setWordWrap(True);rl.addWidget(self.crop_status)
        rl.addWidget(QLabel('Good ECoG channels in this recording (choices shared within patient)'))
        self.ecog=QListWidget();self.ecog.setMaximumHeight(145);rl.addWidget(self.ecog)
        rl.addWidget(QLabel('EMG channels · scroll to inspect each waveform and its tremor segments'))
        self.emg_scroll=QScrollArea();self.emg_scroll.setWidgetResizable(True);rl.addWidget(self.emg_scroll,1)
        bottom=QHBoxLayout();self.message=QLabel();self.message.setWordWrap(True);bottom.addWidget(self.message,1)
        self.export_button=QPushButton('Export good_channels.json');bottom.addWidget(self.export_button)
        self.next_patient_button=QPushButton('Next patient');bottom.addWidget(self.next_patient_button)
        following=self.next_patient_name()
        self.next_patient_button.setEnabled(following is not None)
        self.next_patient_button.setToolTip(f'Open Crop Data for {following}.' if following else 'No later patient in the current patient list.')
        rl.addLayout(bottom)
        for view in self.views:self.recordings.addItem(view.label)
        self.recordings.currentRowChanged.connect(self.select_recording)
        self.spike_channel.currentIndexChanged.connect(self.choose_spike_channel)
        self.crop_button.clicked.connect(self.compute_crop)
        self.ecog.itemChanged.connect(self.mark_ecog)
        self.export_button.clicked.connect(self.export_json)
        self.next_patient_button.clicked.connect(self.next_patient)
        if self.views:
            active=self.flags.identity(viewer.view)[0] if viewer.view is not None else None
            index=next((i for i,view in enumerate(self.views) if self.flags.identity(view)[0]==active),0)
            self.recordings.setCurrentRow(index)

    def next_patient_name(self):
        patients=[]
        tree=self.viewer.tree
        for index in range(tree.topLevelItemCount()):
            item=tree.topLevelItem(index);data=item.data(0,Qt.UserRole)
            if not item.isHidden() and data and data[0]=='patient':patients.append(data[1])
        if self.patient not in patients:return None
        index=patients.index(self.patient)+1
        return patients[index] if index<len(patients) else None

    def next_patient(self):
        name=self.next_patient_name()
        if name is None:return
        if self.view is not None and not self.save():return
        viewer=self.viewer
        if not viewer.save_neuron_note():return
        geometry=self.geometry()
        viewer.open_patient(name)
        if viewer.patient!=name:return
        viewer.open_crop_data()
        if viewer.crop_dialog is not None:viewer.crop_dialog.setGeometry(geometry)

    def save(self):
        if self.view is None:return False
        try:self.store.save(self.view,self.patient,self.review)
        except (OSError,sqlite3.Error,ValueError,TypeError) as error:
            QMessageBox.warning(self,'Crop review not saved',str(error));return False
        self.message.setText('Saved for this recording.')
        if self.viewer.view and self.flags.identity(self.viewer.view)[0]==self.flags.identity(self.view)[0]:
            self.viewer.apply_crop_view()
        return True

    def sync_good_recording(self, view, good):
        if self.view is None or self.flags.identity(self.view)[0]!=self.flags.identity(view)[0]:return
        self.good_saved=bool(good)
        self.good_recording.blockSignals(True);self.good_recording.setChecked(self.good_saved);self.good_recording.blockSignals(False)

    def mark_good_recording(self, good):
        if self.view is None:return
        try:self.flags.set_good(self.view,self.patient,good)
        except (OSError,sqlite3.Error,ValueError,TypeError) as error:
            self.sync_good_recording(self.view,self.good_saved)
            QMessageBox.warning(self,'Recording flag not saved',str(error));return
        self.sync_good_recording(self.view,good);self.good_filter_changed=True
        if self.viewer.view is not None and self.flags.identity(self.viewer.view)[0]==self.flags.identity(self.view)[0]:
            self.viewer.good_saved=bool(good)
            self.viewer.good_recording.blockSignals(True);self.viewer.good_recording.setChecked(bool(good));self.viewer.good_recording.blockSignals(False)
            self.viewer.lock_rating()
        self.message.setText('Recording marked good and saved.' if good else 'Good recording mark removed and saved.')

    def select_recording(self,index):
        if index<0 or index>=len(self.views):return
        if not self.viewer.show_crop_recording(self.views[index]):
            previous=next((i for i,view in enumerate(self.views) if view is self.view),-1)
            self.recordings.blockSignals(True);self.recordings.setCurrentRow(previous);self.recordings.blockSignals(False)
            return
        self.emg_revision+=1
        self.good_recording.setEnabled(False)
        self.view=self.views[index]
        try:
            good=self.flags.is_good(self.view)
            self.review=self.store.load(self.view)
            # Opening a recording always starts at Span, regardless of its last crop choice.
            reset_range=self.review.crop_basis!='span'
            previous_count=self.review.requested_spikes
            self.review.crop_basis='span';self.review.crop=None;self.review.requested_spikes=None
            self.good_selectors=self.store.load_good_ecog(self.patient)
            self.channels=reader.channel_options(self.view,self.viewer.source_cache)
            self.roles=ChannelRoleStore(self.flags).load(self.view)
            span=SpanStore(self.flags).load(self.view)
            sorts=SpikeSortStore(self.flags)
            self.spike_candidates=[c for c in self.channels if role_for(c,self.roles)=='Spike']
            self.sorted={channel_identity(c):(c,saved) for c in self.spike_candidates
                         if c.fs>=reader.MIN_FS
                         if (saved:=sorts.load(self.view,c,span)) is not None}
            self.spike_candidates.sort(key=lambda c:channel_identity(c) not in self.sorted)
        except (OSError,sqlite3.Error,ValueError,TypeError,KeyError) as error:
            QMessageBox.warning(self,'Cannot load crop review',str(error));return
        if reset_range and not self.save():return
        self.sync_good_recording(self.view,good);self.good_recording.setEnabled(True)
        self.spike_channel.blockSignals(True);self.spike_channel.clear()
        for channel in self.spike_candidates:
            key=channel_identity(channel)
            saved=self.sorted.get(key)
            self.spike_channel.addItem(
                f'{channel.name} · Cluster {saved[1].selected+1}: {len(saved[1].spike_times):,} selected / {len(saved[1].times):,} detected'
                if saved else f'{channel.name} · sort needed',key)
        selected=self.spike_channel.findData(self.review.spike_channel)
        if selected>=0:self.spike_channel.setCurrentIndex(selected)
        self.spike_channel.blockSignals(False)
        self.crop_mode.setCurrentIndex(self.crop_mode.findData('span'))
        self.spike_count.setValue(previous_count or 1000)
        self.update_crop_status()
        self.ecog.blockSignals(True);self.ecog.clear()
        for channel in self.channels:
            if role_for(channel,self.roles)!='ECoG':continue
            item=QListWidgetItem(channel.name);item.setData(Qt.UserRole,channel_identity(channel))
            item.setFlags(Qt.ItemIsEnabled|Qt.ItemIsSelectable|Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked if self.flags.channel_selector(channel.key) in self.good_selectors else Qt.Unchecked)
            self.ecog.addItem(item)
        self.ecog.blockSignals(False)
        self.show_emg()

    def choose_spike_channel(self):
        if self.review is None:return
        key=self.spike_channel.currentData()
        if key==self.review.spike_channel:return
        self.review.spike_channel=key;self.review.crop=None;self.review.detected_spikes=0
        self.review.selected_cluster=None;self.review.selected_cluster_spikes=None
        self.review.crop_basis='span';self.review.requested_spikes=None
        self.crop_mode.setCurrentIndex(0)
        self.review.sort_updated_at=None
        self.save();self.update_crop_status();self.load_emg()

    def update_crop_status(self):
        if self.view is None:return
        key=self.spike_channel.currentData()
        self.crop_button.setEnabled(True)
        channel=self.sorted[key][0] if key in self.sorted else None
        review=UnitAcceptanceStore(self.flags).load(self.view,channel) if channel is not None else None
        decision=review.decision.replace('_',' ') if review is not None else 'needs review'
        if self.review.crop_basis=='span':
            span=SpanStore(self.flags).load(self.view)
            text=(f'Span used for spike sorting: {span.start:.6f}–{span.end:.6f} s.'
                  if span else 'No span is available for this recording.')
        elif self.review.crop_basis=='whole_recording':
            text=f'Whole recording: 0–{self.view.duration:.6f} s.'
        elif self.review.crop and self.store.effective_crop(self.view,self.review):
            text=f'First {self.review.requested_spikes:,} spikes in selected cluster {self.review.selected_cluster+1}: {self.review.crop.start:.6f}–{self.review.crop.end:.6f} s.'
        elif self.review.selected_cluster_spikes is not None and self.review.selected_cluster_spikes<(self.review.requested_spikes or 1000):
            text=f'Warning: only {self.review.selected_cluster_spikes:,} spikes available; {self.review.requested_spikes:,} requested. No crop applied. Choose a smaller count or Whole recording.'
        else:
            text='The saved crop is no longer current. Choose a compatible saved sort and apply the range again, or choose Whole recording.'
        self.crop_status.setText(text+f' Single-unit review: {decision}.')

    def compute_crop(self):
        key=self.spike_channel.currentData()
        if self.crop_mode.currentData()=='first_n_spikes' and key not in self.sorted:
            self.message.setText('A compatible saved spike sort is needed to crop to the first N spikes.');return
        self.review.spike_channel=key
        if self.crop_mode.currentData() in ('whole_recording','span'):
            self.review.crop=None;self.review.crop_basis=self.crop_mode.currentData();self.review.requested_spikes=None
            self.review.detected_spikes=0;self.review.selected_cluster=None
            self.review.selected_cluster_spikes=None;self.review.sort_updated_at=None
            if key in self.sorted:
                channel,saved=self.sorted[key]
                self.review.detected_spikes=len(saved.times);self.review.selected_cluster=saved.selected
                self.review.selected_cluster_spikes=len(saved.spike_times)
                self.review.sort_updated_at=self.store.sort_revision(self.view,channel)
        else:
            channel,saved=self.sorted[key]
            use_selected_cluster(self.review,saved,self.store.sort_revision(self.view,channel),self.spike_count.value())
        if self.save():
            self.update_crop_status()
            self.load_emg()
            if self.viewer.view is None or self.flags.identity(self.viewer.view)[0]!=self.flags.identity(self.view)[0]:
                self.viewer.select_view(self.view)
            else:self.viewer.apply_crop_view(force=True)

    def mark_ecog(self,_item):
        if self.view is None:return
        visible={self.flags.channel_selector(tuple(json.loads(self.ecog.item(i).data(Qt.UserRole))))
                 for i in range(self.ecog.count())}
        checked={self.flags.channel_selector(tuple(json.loads(self.ecog.item(i).data(Qt.UserRole))))
                 for i in range(self.ecog.count()) if self.ecog.item(i).checkState()==Qt.Checked}
        selectors=(self.good_selectors-visible)|checked
        try:self.store.save_good_ecog(self.patient,selectors)
        except (OSError,sqlite3.Error,ValueError,TypeError) as error:
            QMessageBox.warning(self,'Good ECoG channels not saved',str(error));return
        self.good_selectors=selectors
        self.message.setText('Good ECoG channels saved for this patient.')

    def show_emg(self):
        self.emg_revision+=1
        self.emg_panels={}
        page=QWidget();layout=QVBoxLayout(page);layout.setSizeConstraint(QLayout.SetMinimumSize)
        for channel in self.channels:
            if role_for(channel,self.roles)!='EMG':continue
            panel=EmgPanel(self,channel);self.emg_panels[panel.key]=panel;layout.addWidget(panel)
        if not self.emg_panels:layout.addWidget(QLabel('No channels labeled EMG in this recording.'))
        layout.addStretch(1)
        old=self.emg_scroll.takeWidget()
        if old:old.deleteLater()
        self.emg_scroll.setWidget(page)
        self.load_emg()

    def load_emg(self):
        self.emg_revision+=1;revision=self.emg_revision
        if not self.emg_panels:return
        panels=list(self.emg_panels.values());ranges={p.key:p.apply_range() for p in panels}
        for panel in panels:
            # Keep saved regions visible immediately; replace the previous range's waveform.
            panel.set_pieces([]);panel.load_status.setText('Loading EMG trace…')
        cache=self.viewer.source_cache;wave_cache=self.viewer.wave_cache;view=self.view
        def load():
            result=[]
            for panel in panels:
                if revision!=self.emg_revision:raise InterruptedError('Recording or range changed')
                try:
                    resolved=reader.resolve_channels([panel.channel],cache,lambda:revision!=self.emg_revision)[0]
                    start,end=ranges[panel.key]
                    pieces=reader.read_channel(resolved,start,end,wave_cache)
                    result.append((panel.key,pieces,None))
                except (OSError,ValueError,KeyError,TypeError) as error:
                    result.append((panel.key,[],str(error)))
            return result
        def loaded(result):
            if revision!=self.emg_revision or self.view is not view:return
            for key,pieces,error in result:self.emg_panels[key].set_pieces(pieces,error)
        self.viewer.submit('crop_emg',load,loaded)

    def export_json(self):
        from sharing_ui import export_markings
        export_markings(self.viewer,self,
            range_overrides={self.flags.identity(self.view)[0]} if self.view is not None else ())
