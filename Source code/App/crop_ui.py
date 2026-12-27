"""Participant review: the neuron, typed EMG spans and good ECoG channels, in a tab of the main window."""

import json
from pathlib import Path
import sqlite3

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt, QSize, Signal
from PySide6.QtGui import QColor, QIcon, QKeySequence, QPainter, QPixmap, QShortcut
import in_window
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QComboBox, QDialog, QFileDialog, QFrame, QHBoxLayout,
    QLabel, QListView, QListWidget, QListWidgetItem, QPushButton, QSpinBox, QSplitter, QVBoxLayout, QWidget, QScrollArea, QLayout)

import alpha_reader as reader
import emg_movement
import emg_overlay
from crop_data import CropStore, SPAN_TYPES, use_selected_cluster
from emg_processing import validate_settings
from emg_psd_ui import EmgSpectra
from plot_view import FreeBox, Heights, PageScroll, draw_curve, fit_height, new_plot
from shift_zoom import ShiftXWheelFilter
import theme
from channel_roles import ChannelRoleStore, role_for
from recording_spans import SpanStore
from spike_sort_ui import SpikeOverlay
from spike_sorting import SpikeSortStore, channel_identity
from unit_acceptance import UnitAcceptanceStore

# Short names for the line above each trace. The color key has the full ones.
SHORT={'rest':'Rest','tremor':'Tremor','voluntary':'Voluntary','unclear':'Unclear'}


def titled(name,detail):
    return f'<b>{name}</b> &nbsp; <span style="color:{theme.MUTED}">{detail}</span>'


class StatusLine(QLabel):
    """Takes no space while it has nothing to say."""
    def __init__(self):super().__init__();self.setWordWrap(True);self.setObjectName('muted');self.hide()
    def setText(self,text):super().setText(text);self.setVisible(bool(text))


class SpanBox(FreeBox):
    """A plot area where dragging marks or moves a span while editing, and picks a stretch for Spectrum otherwise.
    Shift-drag then moves along the recording."""
    dragged=Signal(float,float,bool)
    editing=False;selecting=False;moving_view=False
    def mouseDragEvent(self, event, axis=None):
        if event.isStart():self.moving_view=bool(event.modifiers()&Qt.ShiftModifier)
        if not(self.editing or self.selecting) or self.moving_view or axis is not None or event.button()!=Qt.LeftButton:return super().mouseDragEvent(event,axis)
        event.accept()
        self.dragged.emit(self.mapToView(event.buttonDownPos()).x(),self.mapToView(event.pos()).x(),event.isFinish())


class TracePanel(QWidget):
    """One titled waveform. All the traces in the window show the same time range."""
    INK=theme.ACCENT
    def __init__(self, dialog, channel=None, box=None):
        super().__init__()
        self.dialog=dialog;self.channel=channel;self.curves=[];self.extent=(0.,0.)
        layout=QVBoxLayout(self);layout.setContentsMargins(0,0,0,8);layout.setSpacing(4)
        self.row=QHBoxLayout();self.title=QLabel();self.row.addWidget(self.title,1);layout.addLayout(self.row)
        self.plot=new_plot(box);self.shift_zoom=ShiftXWheelFilter(self.plot);self.plot.setMinimumHeight(182);self.plot.setMaximumHeight(320)
        # Without a vertical axis every trace starts at the same place, so times line up down the page.
        self.plot.hideAxis('left');self.plot.hideButtons()
        self.plot.setDownsampling(auto=True,mode='peak');self.plot.setClipToView(True)
        self.plot.getViewBox().sigXRangeChanged.connect(dialog.match_range)
        layout.addWidget(self.plot,1)
        self.load_status=QLabel('Loading…');layout.addWidget(self.load_status)

    def apply_range(self):
        span=self.dialog.store.effective_crop(self.dialog.view,self.dialog.review)
        start,end=(span.start,span.end) if span else (0.,max(self.dialog.view.duration,1e-6))
        # Spans stay inside these times wherever the view goes.
        self.extent=(start,end);self.plot.setXRange(start,end,padding=0);self.fit()
        return start,end

    def fit(self):fit_height(self.plot)

    def draw(self,pieces,ink=None):
        for curve in self.curves:self.plot.removeItem(curve)
        self.curves=[draw_curve(self.plot,piece['x'],piece['y'],ink or self.INK) for piece in pieces]

    def set_pieces(self, pieces, error=None):
        self.draw(pieces);self.apply_range()
        self.load_status.setText(f'Could not load this trace: {error}' if error else '');self.load_status.setVisible(bool(error))


class NeuronPanel(TracePanel):
    """The spike channel, with the sorted neuron's spikes in red as in the main window."""
    def __init__(self, dialog):
        super().__init__(dialog)
        self.saved=None;self.overlay=SpikeOverlay(self.plot);self.plot.setFixedHeight(130)

    def set_channel(self, channel, saved, decision):
        self.channel=channel;self.saved=saved;self.overlay.clear();name=channel.name.replace('ContinuousChannel','Channel ') if channel else ''
        self.title.setText(titled('Neuron','No spike channel' if channel is None else
            f'{name} · {len(saved.spike_times):,} spikes · {decision}' if saved else f'{name} · not sorted'))

    def set_pieces(self, pieces, error=None):
        self.overlay.clear();super().set_pieces(pieces,error)
        if pieces and self.saved:self.overlay.show(pieces,self.saved.spike_times,self.channel.fs,self.saved.span)


class EmgPanel(TracePanel):
    """One EMG channel and its saved spans, each with a type."""
    COLORS={'rest':(120,120,120,28),'tremor':(235,104,52,85),'voluntary':(42,120,214,75),'unclear':(240,190,40,85),'erase':(255,255,255,200)};INK=theme.TEXT
    # Filtered shows what emg_movement compares: the rectified trace, its level and the threshold. Auto shows the spans it finds.
    # Those are never saved, so the ones in regions stay as they are.
    FAINT='#C4C4C4';LEVEL='#111111';THRESHOLD='#D0342C';auto=False;cautious=False;filtered=False;raw=();found=None
    # Overlay draws the stages of emg_processing over the raw trace. stages holds the settings, the traces and any warnings.
    stages=None;power=None;spectrum=False
    def __init__(self, dialog, channel):
        self.box=SpanBox();super().__init__(dialog,channel,self.box)
        self.key=channel_identity(channel);self.regions=[];self.marks=[];self.lines=[];self.overlays=[];self.preview=None;self.moving=None;self.picked=None
        self.box.dragged.connect(self.drag);self.plot.scene().sigMouseClicked.connect(self.pick)
        for interval in dialog.review.tremors.get(self.key,[]):self.make_region(*interval)
        self.apply_range();self.refresh()

    def set_pieces(self,pieces,error=None):
        self.raw=pieces;self.found=None;self.stages=None;self.show_trace(self.filtered);super().set_pieces(pieces,error);self.show_spans(self.auto,self.cautious)
        if self.dialog.overlaying():self.show_trace(self.filtered)

    def show_trace(self,filtered):
        self.filtered=filtered;found=self.found if filtered else None
        for line in (*self.lines,*self.overlays):self.plot.removeItem(line)
        self.lines=[];self.overlays=[]
        if self.power:self.power.show(False)
        if found:
            self.draw([{**piece,'y':np.abs(piece['y'])} for piece in found.pieces],self.FAINT)
            self.lines=[draw_curve(self.plot,level['x'],level['y'],self.LEVEL,2) for level in found.levels]
            if found.threshold is not None:
                self.lines.append(pg.InfiniteLine(found.threshold,angle=0,pen=pg.mkPen(self.THRESHOLD,width=2,style=Qt.DashLine)));self.plot.addItem(self.lines[-1],ignoreBounds=True)
            for line in self.lines:line.setZValue(10)
        elif self.dialog.overlaying():self.draw_overlay()
        else:self.draw(self.raw)
        for span in (*self.regions,*self.marks):span.setZValue(self.depth())
        self.fit();self.refresh()

    def draw_overlay(self):
        choice=self.dialog.viewer.emg_overlay;show=choice['show'];wanted,_=emg_overlay.settings(choice)
        self.draw([{**piece,'y':piece['y']-np.mean(piece['y'],dtype=float)} for piece in self.raw] if show['raw'] else [],emg_overlay.COLORS['raw'])
        if not self.stages or not emg_overlay.covers(self.stages[0],wanted):return
        _,pieces,warnings=self.stages;self.overlays=emg_overlay.draw_stages(self.plot,pieces,show)
        if wanted[3] and pieces:
            if self.power is None:self.power=emg_overlay.PowerTrace(self.plot)
            self.power.draw(pieces)
        self.load_status.setText(' '.join(warnings));self.load_status.setVisible(bool(warnings))

    def depth(self):
        """The filtered trace fills the plot from the bottom, so there the span colors go over it."""
        return 1 if self.lines else -10

    def fit(self):
        if not self.lines:super().fit();return
        # Leave room for the level and the threshold. Taller peaks run off the top.
        top=max(float(level['y'].max()) for level in self.found.levels);self.plot.setYRange(0,max(top*2,(self.found.threshold or 0)*3),padding=0)

    def show_spans(self,auto,cautious):
        self.auto=auto;self.cautious=cautious
        for mark in self.marks:self.plot.removeItem(mark)
        self.marks=[]
        for region in self.regions:region.setVisible(not auto)
        for start,end,kind in self.auto_spans() if auto else ():
            mark=pg.LinearRegionItem((start,end),movable=False,pen=pg.mkPen(None),brush=self.COLORS[kind])
            mark.setZValue(self.depth());self.plot.addItem(mark,ignoreBounds=True);self.marks.append(mark)
        self.refresh()

    def make_region(self,start,end,kind=None):
        region=pg.LinearRegionItem((start,end),bounds=(0.,self.dialog.view.duration),movable=False)
        region.kind=kind;region.saved=(start,end);self.paint(region)
        region.setZValue(self.depth());self.plot.addItem(region);self.regions.append(region)
        region.sigRegionChangeFinished.connect(self.move_region)
        return region

    def paint(self,region):
        if region.kind is not None:region.setBrush(self.COLORS[region.kind]);region.update()

    def refresh(self):
        """Match the edges and the title to the saved spans, the lock and the selection."""
        editing=self.box.editing=not self.dialog.locked;self.box.selecting=self.spectrum and not editing
        plain=Qt.CrossCursor if editing or self.box.selecting else Qt.ArrowCursor;self.plot.viewport().setCursor(plain)
        if self.auto:
            seconds={}
            for start,end,kind in self.auto_spans():seconds[kind]=seconds.get(kind,0)+end-start
            self.describe(self.totals(seconds) or ('' if not self.found else 'no clear movement' if self.found.threshold else 'barely changes (rest or steady contraction)'));return
        first,last=self.trace();seconds={};chosen=None
        for region in self.regions:
            start,end=region.saved=region.getRegion();seconds[region.kind]=seconds.get(region.kind,0)+end-start
            selected=region is self.dialog.selected
            region.setCursor(Qt.OpenHandCursor if self.can_move(region) else plain)
            if selected:chosen=f'Selected: {SHORT.get(region.kind,"No type")}, {start:.3f}–{end:.3f} s'
            # Edges show and move only while editing. Those at the ends of the trace stay put, so a drag can start there.
            for line in region.lines:
                line.setPen(pg.mkPen(None) if not editing else pg.mkPen(theme.TEXT,width=3) if selected else pg.mkPen('#8A8A8A',width=1))
                line.setMovable(editing and first+1e-3<line.value()<last-1e-3)
                line.setCursor(Qt.SizeHorCursor if line.movable else plain)
        self.describe(chosen or self.totals(seconds) or 'not marked')

    def totals(self,seconds):return ' · '.join(f'{SHORT.get(kind,"No type")} {seconds[kind]:.0f} s' for kind in (*SPAN_TYPES,'unclear',None) if kind in seconds)

    def name(self):return self.channel.name.replace('ContinuousChannel','EMG channel ')

    def auto_spans(self):return [] if not self.found else self.found.cautious if self.cautious else self.found.spans

    def spans(self):
        """The spans on screen."""
        if self.auto:return self.auto_spans()
        return [(*region.getRegion(),region.kind) for region in self.regions]

    def describe(self,text):self.title.setText(titled(self.name(),text))

    def can_move(self,region):
        """Dragging moves the selected span and spans of the chosen color. Elsewhere, and always on Rest, it marks."""
        return not self.dialog.locked and region.kind!='rest' and (region is self.dialog.selected or region.kind==self.dialog.kind)

    def save_regions(self,undoing=False,select=None):
        if not undoing:select=self.join(select)
        self.regions.sort(key=lambda r:r.getRegion()[0]);before=self.dialog.review.tremors.get(self.key,[])
        intervals=[[*map(float,r.getRegion()),*([r.kind] if r.kind else [])] for r in self.regions]
        intervals=[interval for interval in intervals if interval[1]>interval[0]]
        if intervals!=before:
            if not undoing:self.dialog.history.append((self,before))
            self.dialog.review.tremors[self.key]=intervals
            if self.dialog.save():self.dialog.message.setText('Saved')
        self.dialog.select_span(select)

    def restore(self,intervals):
        for region in list(self.regions):self.drop(region)
        for interval in intervals:self.make_region(*interval)
        self.save_regions(undoing=True)

    def move_region(self,region):
        before=region.saved;self.make_room(region,before)
        if region.getRegion()[1]-region.getRegion()[0]<=1e-3:self.remove(region);return
        if region.kind!='rest':self.uncover(*(self.trace() if self.blank(region) else before))
        self.save_regions()

    def trace(self):return self.extent

    def shown(self):
        """The part of the recording in view. The view can be moved past either end."""
        (low,high),(first,last)=self.box.viewRange()[0],self.extent
        return max(low,first),min(high,last)

    def reach(self,pixels):low,high=self.box.viewRange()[0];return pixels*(high-low)/max(self.plot.width(),1)

    def blank(self,apart_from=None):
        first,last=self.trace()
        return not any(a<last and b>first for a,b in (r.getRegion() for r in self.regions if r is not apart_from))

    def set_times(self,region,start,end):region.blockSignals(True);region.setRegion((start,end));region.blockSignals(False)

    def make_room(self,region,before=None):
        """Spans never overlap: the one just placed wins, and spans that touched it stay attached."""
        start,end=region.getRegion()
        for other in [r for r in self.regions if r is not region]:
            a,b=other.getRegion()
            if before and abs(b-before[0])<1e-6:b=start
            if before and abs(a-before[1])<1e-6:a=end
            pieces=[(x,y) for x,y in ((a,min(b,start)),(max(a,end),b)) if y-x>1e-3]
            if not pieces:self.drop(other);continue
            self.set_times(other,*pieces[0])
            if len(pieces)>1:self.make_region(*pieces[1],other.kind)

    def uncover(self,start,end):
        """Rest lies under the other spans, so it fills whatever is free here. Between two spans of one type, that type closes up."""
        free=[(start,end)]
        for a,b in [r.getRegion() for r in self.regions]:
            free=[(x,y) for low,high in free for x,y in ((low,min(high,a)),(max(low,b),high)) if y-x>1e-3]
        for x,y in free:
            left=[r.kind for r in self.regions if abs(r.getRegion()[1]-x)<=1e-3];right=[r.kind for r in self.regions if abs(r.getRegion()[0]-y)<=1e-3]
            self.make_region(x,y,left[0] if left and left==right else 'rest')

    def join(self,select=None):
        """Make touching spans of the same type one span. Returns the span that now holds the selected one."""
        last=None
        for region in sorted(self.regions,key=lambda r:r.getRegion()[0]):
            if last and last.kind==region.kind and region.getRegion()[0]-last.getRegion()[1]<=1e-3:
                self.set_times(last,last.getRegion()[0],max(last.getRegion()[1],region.getRegion()[1]));self.drop(region)
                if region is select:select=last
            else:last=region
        return select

    def nearest_edge(self,x,skip=()):
        """The edge within a few pixels of x, so spans join without slivers between them. Otherwise x."""
        low,high=self.shown();edges=[low,high,*(e for region in self.regions for e in region.getRegion())]
        edge=min((e for e in edges if low<=e<=high and all(abs(e-old)>1e-6 for old in skip)),key=lambda e:abs(e-x),default=x)
        return edge if abs(edge-x)<=self.reach(6) else x

    def pick_stretch(self,a,b,done):
        """Add the stretch between two times to Spectrum. No span changes."""
        low,high=self.shown()
        if not self.raw or high<=low:return
        start,end=sorted(min(max(x,low),high) for x in (a,b))
        if self.picked is None:
            self.picked=pg.LinearRegionItem((start,end),movable=False,brush=(74,111,165,45),pen=pg.mkPen(theme.ACCENT,width=1));self.picked.setZValue(20)
            self.plot.addItem(self.picked,ignoreBounds=True)
        self.picked.setRegion((start,end))
        if not done:return
        self.plot.removeItem(self.picked);self.picked=None
        if end-start>self.reach(4):self.dialog.add_spectrum(self.channel,start,end)

    def drag(self,a,b,done):
        if self.box.selecting:self.pick_stretch(a,b,done);return
        if self.preview is None:
            low,high=self.shown()
            if high<=low:return  # Only empty space is in view.
            self.moving=next((r for r in self.regions if r.saved[0]<=a<=r.saved[1] and self.can_move(r)),None)
            if self.moving is None:self.dialog.select_span(None)
            else:self.moving.hide()
            self.preview=pg.LinearRegionItem((a,a),movable=False,pen=pg.mkPen(theme.TEXT,width=1))
            self.preview.kind=self.moving.kind if self.moving else self.dialog.kind
            self.paint(self.preview);self.preview.setZValue(self.depth()+5);self.plot.addItem(self.preview,ignoreBounds=True)
        kind=self.preview.kind
        if self.moving:
            first,last=self.trace();old=self.moving.saved;width=old[1]-old[0]
            start=old[0]+b-a;shift=min((self.nearest_edge(x,old)-x for x in (start,start+width)),key=lambda d:abs(d) or 1e9)
            start=min(max(start+shift,min(first,old[0])),max(last,old[1])-width);end=start+width
        else:
            low,high=self.shown();start,end=sorted(self.nearest_edge(min(max(x,low),high)) for x in (a,b))
        self.preview.setRegion((start,end));self.describe(f'{SHORT.get(kind,"Erase" if kind else "No type")}, {start:.1f}–{end:.1f} s')
        if not done:return
        self.plot.removeItem(self.preview);self.preview=None;region,self.moving=self.moving,None
        if region:
            region.show()
            if abs(start-region.saved[0])>1e-3:self.move_to(region,start,end)
            else:self.refresh()
        elif end-start>self.reach(4):self.mark(start,end,kind)
        else:self.refresh()

    def move_to(self,region,start,end):
        selected=region is self.dialog.selected;self.drop(region)
        if not self.blank():self.uncover(*region.saved)
        self.mark(start,end,region.kind,selected)

    def mark(self,start,end,kind,select=False):
        """Give start–end this type. On a blank trace, a movement span makes everything around it Rest. Erase leaves it unmarked."""
        blank=self.blank();region=self.make_region(start,end,kind);self.make_room(region)
        if kind=='erase':self.drop(region)
        elif blank and kind!='rest':self.uncover(*self.trace())
        self.save_regions(select=region if select else None)

    def remove(self,region):
        """Take a span off the Rest under it. If it was alone on a blank trace, the trace is blank again."""
        self.drop(region)
        if not self.blank():self.uncover(*region.saved)
        self.save_regions()

    def pick(self,event):
        if self.dialog.locked or event.button()!=Qt.LeftButton:return
        x=self.box.mapSceneToView(event.scenePos()).x()
        # Rest is the background, so a click on it only clears the selection.
        self.dialog.select_span(next((region for region in self.regions if region.kind!='rest' and region.saved[0]<=x<=region.saved[1]),None))

    def drop(self,region):self.regions.remove(region);self.plot.removeItem(region)


class CropDialog(QDialog):
    def __init__(self, viewer, views):
        super().__init__(viewer)
        self.viewer=viewer;self.flags=viewer.flags;self.store=CropStore(self.flags)
        self.patient=viewer.patient;self.views=list(views)
        self.view=None;self.review=None;self.channels=[];self.sorted={};self.roles={};self.emg_panels={};self.emg_revision=0;self.overlay_revision=0;self.filtering=None;self.locked=True;self.matching=False
        self.kind='voluntary';self.selected=None;self.history=[]
        self.good_saved=False;self.good_filter_changed=False
        self.setWindowTitle(f'EMG spans · {self.patient}')
        self.resize(1180,min(880,viewer.screen().availableGeometry().height()-40))
        layout=QVBoxLayout(self)
        split=QSplitter(Qt.Horizontal);layout.addWidget(split,1)
        left=self.list_panel=QWidget();ll=QVBoxLayout(left);ll.addWidget(QLabel('Recordings'))
        self.recordings=QListWidget();ll.addWidget(self.recordings,1);split.addWidget(left)
        right=QWidget();rl=self.body=QVBoxLayout(right);split.addWidget(right);split.setSizes([235,945]);self.split=split
        self.head=QWidget();crop_row=QHBoxLayout(self.head);crop_row.setContentsMargins(0,0,0,0);self.heading=QLabel();self.heading.setObjectName('heading');crop_row.addWidget(self.heading,1)
        self.good_recording=QCheckBox('Good recording');self.good_recording.setEnabled(False)
        self.good_recording.setToolTip('Saved at once.')
        self.good_recording.toggled.connect(self.mark_good_recording);crop_row.addWidget(self.good_recording)
        self.lock_button=QPushButton();self.lock_button.setAutoDefault(False);self.lock_button.clicked.connect(lambda:self.set_locked(not self.locked))
        self.lock_button.setToolTip('Edit spans, good ECoG channels and the spike channel. Locks again when you switch recordings.')
        rl.addWidget(self.head);crop_row=QHBoxLayout()
        self.crop_status=QLabel();self.crop_status.setObjectName('muted');self.crop_status.setWordWrap(True);crop_row.addWidget(self.crop_status,1)
        self.lead_emg=QLabel();self.lead_emg.setStyleSheet('font-size:12px');crop_row.addWidget(self.lead_emg);crop_row.addSpacing(6)
        # Two choices that do not depend on each other: which trace, and whose spans.
        self.modes={}
        for name,choices in (('filtered',(('Raw','The recorded EMG.'),('Filtered','20–450 Hz without mains hum. Movement is where the level is over the threshold.'),('Overlay','Bandpass, envelope, RMS and power over the raw EMG, with your own settings.'))),
                             ('auto',(('Manual','The spans you marked.'),('Auto','Spans found in the filtered EMG. Your own are kept.')))):
            pair=QHBoxLayout();pair.setSpacing(0);group=QButtonGroup(self);self.modes[name]=[]
            for index,(label,tip) in enumerate(choices):
                place='first' if index==0 else 'last' if index==len(choices)-1 else 'middle'
                button=QPushButton(label);button.setObjectName('segment');button.setProperty('place',place);button.setCheckable(True);button.setFocusPolicy(Qt.NoFocus);button.setAutoDefault(False)
                button.setMinimumWidth(66);button.setToolTip(tip);group.addButton(button);pair.addWidget(button);self.modes[name].append(button)
                button.clicked.connect(lambda _=False,name=name,index=index:self.choose_mode(name,index))
            crop_row.addSpacing(6);crop_row.addLayout(pair)
        self.cautious=QCheckBox('Cautious');self.cautious.setFocusPolicy(Qt.NoFocus);self.cautious.setChecked(self.careful());crop_row.addWidget(self.cautious)
        self.cautious.setToolTip(f'Weak movement becomes Unclear: less than {emg_movement.CLEAR_DB:.0f} dB (2.5 times) over the rest of its channel.')
        self.cautious.toggled.connect(self.choose_cautious)
        self.spectrum_button=QPushButton('Spectrum');self.spectrum_button.setObjectName('segment');self.spectrum_button.setProperty('place','only');self.spectrum_button.setCheckable(True);self.spectrum_button.setFocusPolicy(Qt.NoFocus);self.spectrum_button.setAutoDefault(False)
        self.spectrum_button.setToolTip('Compare the spectra of stretches of EMG, also across recordings.');self.spectrum_button.clicked.connect(self.choose_spectrum);crop_row.addSpacing(6);crop_row.addWidget(self.spectrum_button)
        crop_row.addSpacing(6);crop_row.addWidget(self.lock_button);rl.addLayout(crop_row)
        self.neuron=NeuronPanel(self);self.spike_channel=QComboBox();self.neuron.row.addWidget(self.spike_channel);rl.addWidget(self.neuron)
        # Every recording uses its span, so the range controls stay off screen. The self-test and the export's other ranges still use them.
        self.crop_range=QWidget(self);self.crop_range.hide();crop_row=QHBoxLayout(self.crop_range)
        self.crop_mode=QComboBox();self.crop_mode.addItem('Span','span')
        self.crop_mode.addItem('Whole recording','whole_recording')
        self.crop_mode.addItem('First N spikes in selected cluster','first_n_spikes');crop_row.addWidget(self.crop_mode)
        self.spike_count=QSpinBox();self.spike_count.setRange(2,1000000000);self.spike_count.setValue(1000)
        self.spike_count.setSuffix(' spikes');crop_row.addWidget(self.spike_count)
        self.crop_button=QPushButton('Apply range');crop_row.addWidget(self.crop_button)
        # The color key. While editing, its colors are buttons that choose what a drag marks.
        self.emg_key=QWidget();emg_row=QHBoxLayout(self.emg_key);emg_row.setContentsMargins(0,0,0,0);emg_row.setSpacing(4)
        self.kinds={};group=QButtonGroup(self)
        for kind,label in (*SPAN_TYPES.items(),('unclear','Unclear'),('erase','Not marked')):
            swatch=QPixmap(52,30);swatch.setDevicePixelRatio(2);swatch.fill(Qt.white);painter=QPainter(swatch)
            r,g,b,a=EmgPanel.COLORS[kind];painter.setBrush(QColor(r,g,b,a));painter.setPen(QColor(150,155,165) if kind=='erase' else QColor(r,g,b,200))
            painter.drawRect(0,0,25,14);painter.end()
            button=QPushButton(QIcon(swatch),label);button.setIconSize(swatch.deviceIndependentSize().toSize());button.setCheckable(True);button.setAutoDefault(False)
            button.setChecked(kind==self.kind);button.clicked.connect(lambda _=False,kind=kind:self.choose_kind(kind))
            group.addButton(button);self.kinds[kind]=button;emg_row.addWidget(button)
        emg_row.addStretch(1);emg_row=QHBoxLayout();emg_row.addWidget(self.emg_key,1);rl.addLayout(emg_row)
        self.line_key=QLabel(f'<span style="color:{EmgPanel.LEVEL}"><b>—</b></span> Level &nbsp;&nbsp; <span style="color:{EmgPanel.THRESHOLD}"><b>- -</b></span> Threshold');self.line_key.setStyleSheet('font-size:12px');emg_row.addWidget(self.line_key)
        self.line_key.setToolTip('No threshold line: the level is too steady to split into rest and movement.')
        self.overlay_bar=emg_overlay.OverlayBar(viewer.emg_overlay);rl.addWidget(self.overlay_bar)
        self.overlay_bar.shown.connect(self.show_overlay);self.overlay_bar.changed.connect(self.show_overlay)
        self.emg_tools=QWidget();emg_row=QHBoxLayout(self.emg_tools);emg_row.setContentsMargins(0,0,0,0);rl.addWidget(self.emg_tools)
        self.emg_hint=QLabel();self.emg_hint.setObjectName('muted');self.emg_hint.setWordWrap(True);emg_row.addWidget(self.emg_hint,1)
        self.remove_button=QPushButton('Remove span');self.undo_button=QPushButton('Undo')
        for button,action,keys in ((self.remove_button,self.remove_span,(Qt.Key_Backspace,Qt.Key_Delete)),(self.undo_button,self.undo,(QKeySequence.Undo,))):
            button.setAutoDefault(False);button.clicked.connect(action);emg_row.addWidget(button)
            for key in keys:QShortcut(QKeySequence(key),self,activated=action)
        self.emg_scroll=QScrollArea();self.emg_scroll.setWidgetResizable(True);self.emg_scroll.setFrameShape(QFrame.NoFrame);self.page_scroll=PageScroll(self.emg_scroll)
        self.emg_split=QSplitter(Qt.Vertical);self.emg_split.setChildrenCollapsible(False);self.emg_split.addWidget(self.emg_scroll);rl.addWidget(self.emg_split,1)
        self.heights=Heights(viewer.tab_heights['spans'],self.heights_changed)
        # Keep the neuron as wide as the EMG traces when their scroll bar appears.
        bar=self.emg_scroll.verticalScrollBar()
        bar.rangeChanged.connect(lambda low,high:self.neuron.layout().setContentsMargins(0,0,8+(bar.sizeHint().width() if high>low else 0),8))
        self.ecog_title=QLabel();self.ecog_title.setWordWrap(True);rl.addWidget(self.ecog_title)
        self.ecog=QListWidget();self.ecog.setFlow(QListView.LeftToRight);self.ecog.setWrapping(True);self.ecog.setResizeMode(QListView.Adjust)
        self.ecog.setSpacing(4);rl.addWidget(self.ecog)
        bottom=QHBoxLayout();self.message=StatusLine();bottom.addWidget(self.message,1)
        self.export_button=QPushButton('Export everything');bottom.addWidget(self.export_button)
        self.next_patient_button=QPushButton('Next patient');bottom.addWidget(self.next_patient_button)
        following=self.viewer.next_patient_name()
        self.next_patient_button.setEnabled(following is not None)
        self.next_patient_button.setToolTip(following or 'This is the last patient listed.')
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

    def set_embedded(self,embedded):
        """In a tab, the main window already lists the recordings and has the title, rating, export and Next patient."""
        for widget in (self.list_panel,self.head,self.export_button,self.next_patient_button):widget.setVisible(not embedded)
        if not embedded:self.split.setSizes([235,945])
        margin=0 if embedded else 11
        self.layout().setContentsMargins(margin,margin,margin,margin);self.body.setContentsMargins(margin,margin,margin,margin)

    def next_patient(self):
        """Follows the main patient list and its filters. The next patient opens in this window too."""
        if self.view is not None and not self.save():return
        self.viewer.next_patient()

    def save(self):
        if self.view is None:return False
        try:self.store.save(self.view,self.patient,self.review)
        except (OSError,sqlite3.Error,ValueError,TypeError) as error:
            in_window.warn(self,'Crop review not saved',str(error));return False
        self.message.setText('Saved')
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
            in_window.warn(self,'Recording flag not saved',str(error));return
        self.sync_good_recording(self.view,good);self.good_filter_changed=True
        if self.viewer.view is not None and self.flags.identity(self.viewer.view)[0]==self.flags.identity(self.view)[0]:
            self.viewer.good_saved=bool(good)
            self.viewer.good_recording.blockSignals(True);self.viewer.good_recording.setChecked(bool(good));self.viewer.good_recording.blockSignals(False)
            self.viewer.lock_rating();self.viewer.update_header()
        self.message.setText('Marked good' if good else 'Good mark removed')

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
            in_window.warn(self,'Cannot load crop review',str(error));return
        if reset_range and not self.save():return
        self.heading.setText(Path(self.view.label).stem)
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
            item.setSizeHint(QSize(self.ecog.fontMetrics().horizontalAdvance(channel.name)+36,24));self.ecog.addItem(item)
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
            text=(f'{span.start:.1f}–{span.end:.1f} s' if span else 'No span')
        elif self.review.crop_basis=='whole_recording':
            text=f'Whole recording, 0–{self.view.duration:.6f} s'
        elif self.review.crop and self.store.effective_crop(self.view,self.review):
            text=f'First {self.review.requested_spikes:,} spikes of cluster {self.review.selected_cluster+1}, {self.review.crop.start:.6f}–{self.review.crop.end:.6f} s'
        elif self.review.selected_cluster_spikes is not None and self.review.selected_cluster_spikes<(self.review.requested_spikes or 1000):
            text=f'Not cropped: {self.review.requested_spikes:,} spikes requested, {self.review.selected_cluster_spikes:,} available.'
        else:
            text='The saved crop no longer matches the sort. Apply it again.'
        self.crop_status.setText(text)
        self.neuron.set_channel(next((c for c in self.spike_candidates if channel_identity(c)==key),None),
                                self.sorted[key][1] if key in self.sorted else None,decision)

    def compute_crop(self):
        key=self.spike_channel.currentData()
        if self.crop_mode.currentData()=='first_n_spikes' and key not in self.sorted:
            self.message.setText('Sort this channel first.');return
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
            in_window.warn(self,'Good ECoG channels not saved',str(error));return
        self.good_selectors=selectors;self.describe_ecog()
        self.message.setText('Saved')

    def show_emg(self):
        self.emg_revision+=1
        self.emg_panels={};self.selected=None;self.history=[]
        page=QWidget();layout=QVBoxLayout(page);layout.setSizeConstraint(QLayout.SetMinimumSize)
        for channel in self.channels:
            if role_for(channel,self.roles)!='EMG':continue
            panel=EmgPanel(self,channel);self.emg_panels[panel.key]=panel;layout.addWidget(panel,10)
        # The EMG traces share one time axis, so only the last one is numbered.
        for other in list(self.emg_panels.values())[:-1]:other.plot.getAxis('bottom').setStyle(showValues=False);other.plot.setMinimumHeight(160)
        if self.emg_panels:panel.plot.setLabel('bottom','Time (s)')
        else:layout.addWidget(QLabel('No EMG in this recording'))
        layout.addStretch(1);layout.setContentsMargins(0,0,8,0)
        old=self.emg_scroll.takeWidget()
        if old:old.deleteLater()
        self.emg_scroll.setWidget(page);self.heights.panels={}
        for box in self.boxes():box.partners=self.boxes
        self.page_scroll.watch(self.neuron.plot)
        for panel in self.emg_panels.values():self.page_scroll.watch(panel.plot);self.heights.add(panel.channel.name,panel.plot)
        self.heights.add('neuron',self.neuron.plot);self.heights.apply()
        for widget in (self.emg_key,self.spectrum_button,*self.modes['filtered'],*self.modes['auto']):widget.setVisible(bool(self.emg_panels))
        self.show_modes();self.show_spectra()
        self.load_emg()

    def boxes(self):return [panel.plot.getViewBox() for panel in (self.neuron,*self.emg_panels.values())]

    def heights_changed(self,resized):
        page=self.emg_scroll.widget()
        for panel in self.emg_panels.values():
            if page is not None and page.layout() is not None:page.layout().setStretchFactor(panel,0 if resized else 10)
        self.viewer.update_resets()

    def reset_view(self):
        for panel in (self.neuron,*self.emg_panels.values()):panel.apply_range()
        if self.viewer.emg_modes['spectrum'] and self.viewer.emg_spectra:self.viewer.emg_spectra.fit()

    def choose_mode(self,name,index):
        chosen={'auto':index==1} if name=='auto' else {'filtered':index==1,'overlay':index==2}
        if all(self.viewer.emg_modes[key]==on for key,on in chosen.items()):return
        self.viewer.emg_modes.update(chosen);self.show_modes(name)

    def overlaying(self):return self.viewer.emg_modes['overlay']

    def show_overlay(self):
        """Draw the chosen stages. Calculate first what is missing for the settings."""
        if not self.overlaying():return
        wanted,problem=emg_overlay.settings(self.viewer.emg_overlay);self.message.setText(problem)
        # The neuron leaves the same room on the right, so that times line up.
        axis=self.neuron.plot.getAxis('right');axis.setStyle(showValues=False);axis.setPen(pg.mkPen(None));axis.setTickPen(pg.mkPen(None));axis.setWidth(emg_overlay.AXIS_WIDTH)
        self.neuron.plot.showAxis('right',bool(wanted and wanted[3] and self.emg_panels))
        for panel in self.emg_panels.values():panel.show_trace(False)
        if not wanted:self.overlay_revision+=1;self.filtering=None;return
        panels=[panel for panel in self.emg_panels.values() if panel.raw and not emg_overlay.covers(panel.stages and panel.stages[0],wanted)]
        if not panels or (self.filtering and self.filtering[0]==self.emg_revision and emg_overlay.covers(self.filtering[1],wanted)):return
        self.overlay_revision+=1;revision=(self.emg_revision,self.overlay_revision);self.filtering=(self.emg_revision,wanted);view=self.view
        jobs=[(panel.channel,*panel.extent) for panel in panels];caches=(self.viewer.source_cache,self.viewer.wave_cache)
        for panel in panels:panel.load_status.setText('Filtering…');panel.load_status.show()
        def cancelled():return revision!=(self.emg_revision,self.overlay_revision)
        def work():
            try:return [emg_overlay.calculate(channel,start,end,view.duration,wanted,*caches,cancelled) for channel,start,end in jobs]
            except InterruptedError:return None
        def ready(result):
            if result is None or cancelled():return
            self.filtering=None
            for panel,(pieces,warnings) in zip(panels,result):
                panel.stages=(wanted,pieces,warnings);panel.load_status.hide()
                if self.overlaying():panel.show_trace(False)
        self.viewer.submit('emg_overlay',work,ready)

    def choose_spectrum(self,on):
        self.viewer.emg_modes['spectrum']=on
        if not on and self.viewer.emg_spectra:self.viewer.emg_spectra.clear_entries()
        self.show_spectra()

    def show_spectra(self):
        on=self.viewer.emg_modes['spectrum'] and bool(self.emg_panels);self.spectrum_button.setChecked(on);panel=self.viewer.emg_spectra
        if on and panel is None:panel=self.viewer.emg_spectra=EmgSpectra(self.viewer)
        if on and self.emg_split.indexOf(panel)<0:
            self.emg_split.addWidget(panel);self.emg_split.setSizes([330,250]);self.emg_split.setStretchFactor(0,1);self.emg_split.setStretchFactor(1,0)
            panel.closed.connect(self.close_spectra)
        if panel:panel.setVisible(on)
        self.neuron.setVisible(not on)  # Makes room. The spectra do not depend on the neuron.
        for trace in self.emg_panels.values():trace.spectrum=on;trace.refresh()

    def close_spectra(self):self.choose_spectrum(False)

    def release_spectra(self):
        """The stretches stay for the next patient, so the panel goes back to the main window before this page is deleted."""
        panel=self.viewer.emg_spectra
        if panel is not None and self.emg_split.indexOf(panel)>=0:panel.closed.disconnect(self.close_spectra);panel.hide();panel.setParent(self.viewer)

    def add_spectrum(self,channel,start,end):
        choice=self.viewer.emg_overlay;settings=(*choice['band'],choice['rms'])
        try:validate_settings(*settings)
        except ValueError as error:self.message.setText(str(error));return
        self.viewer.emg_spectra.add_segment(patient=self.patient,recording=Path(self.view.label).stem,channel=channel,start=start,end=end,duration=self.view.duration,
            settings=settings,source_cache=self.viewer.source_cache,wave_cache=self.viewer.wave_cache)

    def careful(self):return self.viewer.emg_modes.get('cautious',False)

    def choose_cautious(self,on):self.viewer.emg_modes['cautious']=on;self.show_modes('auto')

    def show_modes(self,changed=None):
        """Raw or filtered traces, and saved or found spans. Only the saved ones can be edited."""
        filtered,auto=self.viewer.emg_modes['filtered'],self.viewer.emg_modes['auto']
        self.modes['auto'][auto].setChecked(True);self.modes['filtered'][2 if self.overlaying() else 1 if filtered else 0].setChecked(True)
        if changed!='filtered':
            self.set_locked(True);self.lock_button.setVisible(not(auto and self.emg_panels))
            self.cautious.setVisible(auto and bool(self.emg_panels));self.kinds['unclear'].setVisible(auto and self.careful())
            for panel in self.emg_panels.values():panel.show_spans(auto,self.careful())
        if changed!='auto':
            self.line_key.setVisible(filtered and bool(self.emg_panels))
            self.overlay_bar.setVisible(self.overlaying() and bool(self.emg_panels));self.neuron.plot.showAxis('right',False)
            for panel in self.emg_panels.values():panel.load_status.hide();panel.show_trace(filtered)
            self.show_overlay()
        self.show_lead();self.detect_movement()

    def detect_movement(self):
        panels=[panel for panel in self.emg_panels.values() if panel.raw and panel.found is None]
        if not(self.viewer.emg_modes['filtered'] or self.viewer.emg_modes['auto']) or not panels:return
        revision=self.emg_revision;jobs=[(panel.raw,panel.channel.fs) for panel in panels]
        def find():return [emg_movement.detect(*job) for job in jobs if revision==self.emg_revision]
        def found(result):
            if revision!=self.emg_revision:return
            for panel,movement in zip(panels,result):
                panel.found=movement;panel.show_spans(panel.auto,panel.cautious)
                if panel.filtered:panel.show_trace(True)
            self.show_lead()
        self.viewer.submit('emg_movement',find,found)

    def show_lead(self):
        """Name the channel with clearly the most voluntary movement, from the spans on screen."""
        panels=self.emg_panels;auto=self.viewer.emg_modes['auto']
        self.lead_emg.setVisible(len(panels)>1 and all(panel.found for panel in panels.values()) if auto else len(panels)>1)
        key,reason=emg_movement.leading_channel({key:panel.spans() for key,panel in panels.items()})
        name=panels[key].name() if key else 'unclear'
        self.lead_emg.setText(f'<span style="color:{theme.MUTED}">Most voluntary movement:</span> <b>{name}</b>')
        self.lead_emg.setToolTip((reason or f'At least {emg_movement.LEAD_RATIO:.0f} times as much as any other channel.')+
                                 '\nThis does not show the side of the body.')

    def set_locked(self,locked):
        self.locked=locked;self.lock_button.setText('Unlock' if locked else 'Lock')
        self.emg_tools.setVisible(not locked and bool(self.emg_panels));self.kinds['erase'].setText('Not marked' if locked else 'Erase')
        self.emg_key.setAttribute(Qt.WA_TransparentForMouseEvents,locked)
        self.emg_key.setStyleSheet('QPushButton{font-size:12px;font-weight:400;padding:4px 7px;border:1px solid transparent;background:transparent}'+('' if locked else
            'QPushButton{border-color:#E1E1E1}QPushButton:checked{border:2px solid #4A6FA5;padding:3px 6px;background:#EDF1F6}'))
        for button in self.kinds.values():button.setFocusPolicy(Qt.NoFocus)
        self.spike_channel.setVisible(not locked and self.spike_channel.count()>1)
        self.ecog.setFixedHeight(34 if self.ecog.count()<9 else 64);self.ecog.setVisible(not locked and self.ecog.count()>0);self.describe_ecog()
        self.select_span(None)

    def select_span(self,region):
        self.selected=region;self.remove_button.setEnabled(region is not None);self.undo_button.setEnabled(bool(self.history))
        self.emg_hint.setText('Drag to move, pick a color to change, or press Delete.' if region else
                              'Pick a color and drag on a trace. Click a span to change it. Shift-drag moves the view.')
        for panel in self.emg_panels.values():panel.refresh()
        self.show_lead()

    def choose_kind(self,kind):
        """Choose what the next drag marks. With a span selected, change that span instead."""
        self.kind=kind
        if self.locked or self.selected is None:self.select_span(None);return
        panel=next(panel for panel in self.emg_panels.values() if self.selected in panel.regions)
        region=self.selected;panel.drop(region);panel.mark(*region.saved,kind)

    def remove_span(self):
        if self.locked or self.selected is None:return
        panel=next(panel for panel in self.emg_panels.values() if self.selected in panel.regions)
        panel.remove(self.selected)

    def undo(self):
        if self.locked or not self.history:return
        panel,intervals=self.history.pop();panel.restore(intervals)

    def describe_ecog(self):
        items=[self.ecog.item(i) for i in range(self.ecog.count())];good=[];other=[]
        for item in items:
            name=item.text().replace('ContinuousChannel','channel ').split(' - ')[0]
            (good if item.checkState()==Qt.Checked else other).append(name)
        text=('No ECoG in this recording' if not items else f'All {len(items)} good' if not other else
              f'0 of {len(items)} good' if not good else f'{len(good)} of {len(items)} good')
        # Name whichever group is shorter.
        if good and other:text+=f': {", ".join(good)}' if len(good)<=len(other) else f', all but {", ".join(other)}'
        if items and not self.locked:text+=f' · applies to every recording of {self.patient}'
        self.ecog_title.setText(titled('ECoG',text))

    def match_range(self,source,limits):
        """Zooming or moving along one trace does the same to the others."""
        if self.matching or self.view is None:return
        self.matching=True
        for panel in (self.neuron,*self.emg_panels.values()):
            if panel.plot.getViewBox() is not source:panel.plot.setXRange(*limits,padding=0)
        self.matching=False

    def load_emg(self):
        self.emg_revision+=1;revision=self.emg_revision
        panels=[*self.emg_panels.values(),self.neuron]
        if self.neuron.channel is None:self.neuron.set_pieces([]);panels.remove(self.neuron)
        # The loader gets channels and times only, not the panels, which must be freed on the main thread.
        jobs=[(panel.channel,*panel.apply_range()) for panel in panels]
        for panel in panels:
            # Keep saved regions visible immediately; replace the previous range's waveform.
            panel.set_pieces([]);panel.load_status.setText('Loading…');panel.load_status.show()
        cache=self.viewer.source_cache;wave_cache=self.viewer.wave_cache;view=self.view
        def load():
            result=[]
            for channel,start,end in jobs:
                if revision!=self.emg_revision:raise InterruptedError('Recording or range changed')
                try:
                    resolved=reader.resolve_channels([channel],cache,lambda:revision!=self.emg_revision)[0]
                    result.append((reader.read_channel(resolved,start,end,wave_cache),None))
                except (OSError,ValueError,KeyError,TypeError) as error:
                    result.append(([],str(error)))
            return result
        def loaded(result):
            if revision!=self.emg_revision or self.view is not view:return
            for panel,(pieces,error) in zip(panels,result):panel.set_pieces(pieces,error)
            self.detect_movement();self.show_overlay()
        self.viewer.submit('crop_emg',load,loaded)

    def export_json(self):
        from sharing_ui import export_markings
        export_markings(self.viewer,self,
            range_overrides={self.flags.identity(self.view)[0]} if self.view is not None else ())
