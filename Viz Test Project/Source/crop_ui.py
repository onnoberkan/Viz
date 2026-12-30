"""Participant review window: the neuron, typed EMG spans and good ECoG channels."""

import json
from pathlib import Path
import sqlite3

import pyqtgraph as pg
from PySide6.QtCore import Qt, QEvent, Signal, QTimer
from PySide6.QtGui import QColor, QIcon, QKeySequence, QPainter, QPixmap, QShortcut
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QComboBox, QDialog, QFileDialog, QFrame, QHBoxLayout,
    QLabel, QListView, QListWidget, QListWidgetItem, QMessageBox, QPushButton, QSpinBox, QDoubleSpinBox, QSplitter, QVBoxLayout, QWidget, QScrollArea, QLayout, QSizePolicy)

import alpha_reader as reader
from crop_data import CropStore, SPAN_TYPES, use_selected_cluster, canonical_span_type
from channel_roles import ChannelRoleStore, role_for
from recording_flags import MIN_GOOD_SPAN_SECONDS
from recording_spans import SpanStore
from spike_sort_ui import SpikeOverlay
from spike_sorting import SpikeSortStore, channel_identity
from unit_acceptance import UnitAcceptanceStore
from emg_processing import validate_settings, context_seconds, process_emg, trim_pieces, trim_processed
from emg_power import validate_power_band
from emg_display import upper_envelope_display, UPPER_ENVELOPE_MS


def titled(name,detail):
    return f'<b>{name}</b> &nbsp; <span style="color:#5F6672">{detail}</span>'


class SpanBox(pg.ViewBox):
    """A plot area where, while editing, dragging marks or moves a span instead of moving along the recording."""
    dragged=Signal(float,float,bool)
    editing=False
    selecting=False
    def mouseDragEvent(self, event, axis=None):
        if not (self.editing or self.selecting) or axis is not None or event.button()!=Qt.LeftButton:return super().mouseDragEvent(event,axis)
        event.accept()
        self.dragged.emit(self.mapToView(event.buttonDownPos()).x(),self.mapToView(event.pos()).x(),event.isFinish())


class TracePanel(QWidget):
    """One titled waveform. All the traces in the window show the same time range."""
    def __init__(self, dialog, channel=None, box=None):
        super().__init__()
        self.dialog=dialog;self.channel=channel;self.curves=[]
        layout=QVBoxLayout(self);layout.setContentsMargins(0,0,0,8);layout.setSpacing(4)
        self.row=QHBoxLayout();self.title=QLabel();self.row.addWidget(self.title,1);layout.addLayout(self.row)
        self.plot=pg.PlotWidget(background='w',viewBox=box);self.plot.setMinimumHeight(86);self.plot.setMaximumHeight(260)
        # Without a vertical axis every trace starts at the same place, so times line up down the page.
        self.plot.hideAxis('left');self.plot.hideButtons();self.plot.setMouseEnabled(x=True,y=False)
        self.plot.setDownsampling(auto=True,mode='peak');self.plot.setClipToView(True)
        self.plot.getViewBox().sigXRangeChanged.connect(dialog.match_range)
        self.plot.viewport().installEventFilter(self);layout.addWidget(self.plot,1)
        self.load_status=QLabel('Loading trace…');layout.addWidget(self.load_status)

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
        return start,end

    def set_pieces(self, pieces, error=None):
        for curve in self.curves:self.plot.removeItem(curve)
        self.curves=[]
        for piece in pieces:
            self.curves.append(self.plot.plot(piece['x'],piece['y'],pen=pg.mkPen('#2B303B',width=1)))
        self.apply_range()
        self.load_status.setText(f'Could not load this trace: {error}' if error else '');self.load_status.setVisible(bool(error))


class NeuronPanel(TracePanel):
    """The spike channel, with the sorted neuron's spikes in red as in the main window."""
    def __init__(self, dialog):
        super().__init__(dialog)
        self.saved=None;self.overlay=SpikeOverlay(self.plot);self.plot.setFixedHeight(104)

    def set_channel(self, channel, saved, decision):
        self.channel=channel;self.saved=saved;self.overlay.clear();name=channel.name.replace('ContinuousChannel','Channel ') if channel else ''
        self.title.setText(titled('Neuron','No spike channel in this recording' if channel is None else
            f'{name} · {len(saved.spike_times):,} spikes, in red · Unit {decision}' if saved else f'{name} · Not sorted yet'))

    def set_pieces(self, pieces, error=None):
        self.overlay.clear();super().set_pieces(pieces,error)
        if pieces and self.saved:self.overlay.show(pieces,self.saved.spike_times,self.channel.fs,self.saved.span)


POWER_AXIS_WIDTH=84
EMG_DEFAULT_HEIGHT=220
EMG_MIN_HEIGHT=100
EMG_MAX_HEIGHT=1200


class EmgHeightGrip(QWidget):
    """A separate resize strip, outside the trace's annotation and PSD selection area."""
    def __init__(self,panel):
        super().__init__(panel);self.panel=panel;self.origin=None;self.hover=False
        self.setFixedHeight(12);self.setCursor(Qt.SplitVCursor)
        self.setToolTip('Drag up or down to resize this EMG plot. Double-click to restore its default height.')

    def paintEvent(self,event):
        painter=QPainter(self);color=QColor('#4A6FA5' if self.hover or self.origin is not None else '#CDD1D9')
        painter.setPen(color);middle=self.width()//2
        for y in (4,7):painter.drawLine(middle-16,y,middle+16,y)

    def enterEvent(self,event):self.hover=True;self.update()
    def leaveEvent(self,event):self.hover=False;self.update()

    def mousePressEvent(self,event):
        if event.button()==Qt.LeftButton:
            self.origin=(event.globalPosition().y(),self.panel.plot.height());self.update();event.accept()

    def mouseMoveEvent(self,event):
        if self.origin is not None:
            self.panel.set_plot_height(self.origin[1]+event.globalPosition().y()-self.origin[0]);event.accept()

    def mouseReleaseEvent(self,event):
        if event.button()==Qt.LeftButton:self.origin=None;self.update();event.accept()

    def mouseDoubleClickEvent(self,event):
        if event.button()==Qt.LeftButton:
            self.origin=None;self.panel.set_plot_height(None);self.update();event.accept()


class EmgPanel(TracePanel):
    """One EMG channel and its saved spans, each with a type."""
    COLORS={'rest':(120,120,120,32),'tremor':(235,104,52,120),'voluntary':(42,120,214,105),'erase':(255,255,255,200)}
    def __init__(self, dialog, channel):
        self.box=SpanBox();super().__init__(dialog,channel,self.box)
        if not hasattr(dialog,'emg_plot_heights'):dialog.emg_plot_heights={}
        self.setSizePolicy(QSizePolicy.Expanding,QSizePolicy.Fixed)
        self.plot.setFixedHeight(dialog.emg_plot_heights.get(channel.name,EMG_DEFAULT_HEIGHT))
        self.height_grip=EmgHeightGrip(self);self.layout().insertWidget(self.layout().indexOf(self.plot)+1,self.height_grip)
        self.key=channel_identity(channel);self.regions=[];self.preview=None;self.moving=None
        self.processed_curves=[];self.raw_pieces=[];self.psd_preview=None;self.power_curves=[]
        self.power_view=pg.ViewBox(enableMenu=False);self.power_view.setMouseEnabled(x=False,y=False)
        self.power_view.setAcceptedMouseButtons(Qt.NoButton);self.plot.scene().addItem(self.power_view)
        self.power_view.enableAutoRange(x=False);self.power_view.setLimits(yMin=0)
        axis=self.plot.getAxis('right');axis.linkToView(self.power_view);axis.setWidth(POWER_AXIS_WIDTH)
        axis.setLabel('Power',units='native units²');axis.enableAutoSIPrefix(False);axis.setTextPen('#178F73')
        self.power_baseline=pg.InfiniteLine(pos=0.,angle=0,pen=pg.mkPen('#178F73',style=Qt.DashLine))
        self.power_view.addItem(self.power_baseline)
        self.box.sigResized.connect(self.align_power_view)
        self.box.sigXRangeChanged.connect(self.align_power_range)
        self.apply_power_visibility();self.align_power_view()
        self.box.dragged.connect(self.drag);self.plot.scene().sigMouseClicked.connect(self.pick)
        for interval in dialog.review.tremors.get(self.key,[]):self.make_region(*interval)
        self.apply_range();self.refresh()

    def set_plot_height(self,height):
        if height is None:
            self.dialog.emg_plot_heights.pop(self.channel.name,None);height=EMG_DEFAULT_HEIGHT
        else:
            height=max(EMG_MIN_HEIGHT,min(EMG_MAX_HEIGHT,round(height)))
            self.dialog.emg_plot_heights[self.channel.name]=height
        self.plot.setFixedHeight(height);self.updateGeometry()

    def clear_processing(self):
        for curve in self.processed_curves:self.plot.removeItem(curve)
        self.processed_curves=[]
        for curve in self.power_curves:self.power_view.removeItem(curve)
        self.power_curves=[]
        for curve in self.curves:curve.setPen(pg.mkPen('#2B303B',width=1))

    def align_power_view(self):
        self.power_view.setGeometry(self.box.sceneBoundingRect())
        self.align_power_range()

    def align_power_range(self,*_):
        self.power_view.setXRange(*self.box.viewRange()[0],padding=0)

    def apply_power_visibility(self):
        choice=getattr(self.dialog,'emg_power',None);master=getattr(self.dialog,'emg_filter',None)
        visible=bool(choice and choice.isChecked() and master and master.isChecked())
        self.plot.showAxis('right',visible);self.power_view.setVisible(visible)
        for curve in self.power_curves:curve.setVisible(visible)
        self.align_power_view()

    def set_pieces(self,pieces,error=None):
        self.clear_processing();self.raw_pieces=pieces
        super().set_pieces(pieces,error);self.redraw_raw()

    def redraw_raw(self):
        enabled=getattr(self.dialog,'emg_filter',None)
        center=getattr(self.dialog,'emg_center_raw',None)
        centered=bool(enabled and enabled.isChecked() and center and center.isChecked())
        for curve,piece in zip(self.curves,self.raw_pieces):
            values=piece['y']
            if centered and len(values):values=values.astype('float64')-values.mean()
            curve.setData(piece['x'],values)
        self.apply_trace_visibility()
        self.plot.enableAutoRange(axis='y')

    def apply_trace_visibility(self):
        choices=getattr(self.dialog,'emg_trace_checks',{})
        for curve in self.curves:curve.setVisible(not choices or choices['raw'].isChecked())
        for curve in self.processed_curves:
            curve.setVisible(not choices or choices[curve.emg_trace_kind].isChecked())
        self.apply_power_visibility()

    def set_processing(self,pieces,warnings=(),power_band=(1.,10.)):
        self.clear_processing()
        colors={'bandpass':'#2878B5','envelope':'#9467BD','rms':'#D55E00','upper_envelope':'#D62728'}
        for piece in pieces:
            for name,color in colors.items():
                curve=self.plot.plot(piece['x'],piece[name],pen=pg.mkPen(color,width=2 if name in ('rms','upper_envelope') else 1.2))
                curve.emg_trace_kind=name
                curve.setZValue(2 if name=='rms' else 1);self.processed_curves.append(curve)
            if 'power' in piece:
                curve=pg.PlotDataItem(piece['x'],piece['power'],connect='finite',pen=pg.mkPen('#178F73',width=2))
                self.power_view.addItem(curve);self.power_curves.append(curve)
                curve.setDownsampling(auto=True,method='peak');curve.setClipToView(True)
        self.plot.getAxis('right').setToolTip(f'Local 1-second {power_band[0]:g}–{power_band[1]:g} Hz bandpassed EMG PSD integral in native amplitude units². Absolute band power; zero means zero power.')
        self.power_view.enableAutoRange(axis=pg.ViewBox.YAxis)
        if pieces:
            for curve in self.curves:curve.setPen(pg.mkPen('#9AA0A9',width=1))
        self.apply_trace_visibility()
        self.plot.enableAutoRange(axis='y')
        self.load_status.setText(' '.join(warnings));self.load_status.setVisible(bool(warnings))

    def make_region(self,start,end,kind=None):
        kind=canonical_span_type(kind)
        region=pg.LinearRegionItem((start,end),bounds=(0.,self.dialog.view.duration),movable=False)
        region.kind=kind;region.saved=(start,end);self.paint(region)
        region.setZValue(-10);self.plot.addItem(region);self.regions.append(region)
        region.sigRegionChangeFinished.connect(self.move_region)
        return region

    def paint(self,region):
        if region.kind is not None:region.setBrush(self.COLORS[region.kind]);region.update()

    def refresh(self):
        """Match the edges and the title to the saved spans, the lock and the selection."""
        selecting=self.box.selecting=bool(getattr(self.dialog,'emg_psd_select',None) and self.dialog.emg_psd_select.isChecked())
        editing=self.box.editing=not self.dialog.locked and not selecting
        self.plot.viewport().setCursor(Qt.CrossCursor if editing or selecting else Qt.ArrowCursor)
        first,last=self.trace();seconds={};chosen=None
        for region in self.regions:
            start,end=region.saved=region.getRegion();seconds[region.kind]=seconds.get(region.kind,0)+end-start
            selected=region is self.dialog.selected
            region.setCursor(Qt.OpenHandCursor if self.can_move(region) else Qt.CrossCursor if editing else Qt.ArrowCursor)
            if selected:chosen=f'Selected: {SPAN_TYPES.get(region.kind,"No type")}, {start:.3f}–{end:.3f} s'
            # Edges show and move only while editing. Those at the ends of the trace stay put, so a drag can start there.
            for line in region.lines:
                line.setPen(pg.mkPen(None) if not editing else pg.mkPen('#1C2028',width=3) if selected else pg.mkPen('#8A909C',width=1))
                line.setMovable(editing and first+1e-3<line.value()<last-1e-3)
                line.setCursor(Qt.SizeHorCursor if line.movable else Qt.CrossCursor if editing else Qt.ArrowCursor)
        totals=[f'{SPAN_TYPES.get(kind,"No type")} {seconds[kind]:.0f} s' for kind in (*SPAN_TYPES,None) if kind in seconds]
        self.describe(chosen or ' · '.join(totals) or 'Nothing marked')

    def describe(self,text):self.title.setText(titled(self.channel.name.replace('ContinuousChannel','EMG channel '),text))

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
            if self.dialog.save():self.dialog.message.setText(f'Spans saved for {self.channel.name}.')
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

    def trace(self):return self.box.state['limits']['xLimits']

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
        low,high=self.box.viewRange()[0];edges=[low,high,*(e for region in self.regions for e in region.getRegion())]
        edge=min((e for e in edges if low<=e<=high and all(abs(e-old)>1e-6 for old in skip)),key=lambda e:abs(e-x),default=x)
        return edge if abs(edge-x)<=6*(high-low)/max(self.plot.width(),1) else x

    def select_psd(self,a,b,done):
        if not self.dialog.traces_ready:return
        low,high=self.box.viewRange()[0];first,last=self.trace()
        start,end=sorted(min(max(x,max(low,first)),min(high,last)) for x in (a,b))
        if self.psd_preview is None:
            self.psd_preview=pg.LinearRegionItem((start,end),movable=False,
                brush=pg.mkBrush(40,120,181,45),pen=pg.mkPen('#2878B5',width=2))
            self.psd_preview.setZValue(50);self.plot.addItem(self.psd_preview,ignoreBounds=True)
        self.psd_preview.setRegion((start,end))
        if not done:return
        self.clear_psd_selection()
        if end-start>4*(high-low)/max(self.plot.width(),1):self.dialog.add_emg_psd(self.channel,start,end)

    def clear_psd_selection(self):
        if self.psd_preview is not None:self.plot.removeItem(self.psd_preview);self.psd_preview=None

    def drag(self,a,b,done):
        if self.box.selecting:return self.select_psd(a,b,done)
        if self.preview is None:
            self.moving=next((r for r in self.regions if r.saved[0]<=a<=r.saved[1] and self.can_move(r)),None)
            if self.moving is None:self.dialog.select_span(None)
            else:self.moving.hide()
            self.preview=pg.LinearRegionItem((a,a),movable=False,pen=pg.mkPen('#1C2028',width=1))
            self.preview.kind=self.moving.kind if self.moving else self.dialog.kind
            self.paint(self.preview);self.preview.setZValue(-5);self.plot.addItem(self.preview,ignoreBounds=True)
        kind=self.preview.kind
        if self.moving:
            first,last=self.trace();old=self.moving.saved;width=old[1]-old[0]
            start=old[0]+b-a;shift=min((self.nearest_edge(x,old)-x for x in (start,start+width)),key=lambda d:abs(d) or 1e9)
            start=min(max(start+shift,min(first,old[0])),max(last,old[1])-width);end=start+width
        else:
            low,high=self.box.viewRange()[0];start,end=sorted(self.nearest_edge(min(max(x,low),high)) for x in (a,b))
        self.preview.setRegion((start,end));self.describe(f'{SPAN_TYPES.get(kind,"Erase" if kind else "No type")}, {start:.1f}–{end:.1f} s')
        if not done:return
        self.plot.removeItem(self.preview);self.preview=None;region,self.moving=self.moving,None
        if region:
            region.show()
            if abs(start-region.saved[0])>1e-3:self.move_to(region,start,end)
            else:self.refresh()
        elif end-start>4*(high-low)/max(self.plot.width(),1):self.mark(start,end,kind)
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
        if self.dialog.locked or self.box.selecting or event.button()!=Qt.LeftButton:return
        x=self.box.mapSceneToView(event.scenePos()).x()
        # Rest is the background, so a click on it only clears the selection.
        self.dialog.select_span(next((region for region in self.regions if region.kind!='rest' and region.saved[0]<=x<=region.saved[1]),None))

    def drop(self,region):self.regions.remove(region);self.plot.removeItem(region)


class CropDialog(QDialog):
    def __init__(self, viewer, views, *, read_only=False, emg_focus=None):
        super().__init__(viewer)
        self.read_only=read_only;self.emg_focus=emg_focus
        self.viewer=viewer;self.flags=viewer.flags;self.store=CropStore(self.flags)
        self.patient=viewer.patient;self.views=[];self.pending_patient=None;self.changing_recording=False
        self.view=None;self.review=None;self.channels=[];self.sorted={};self.roles={};self.emg_panels={};self.emg_revision=0;self.locked=True;self.matching=False
        self.kind='voluntary';self.selected=None;self.history=[];self.traces_ready=False;self.emg_power_ready=False
        self.good_saved=False;self.good_filter_changed=False
        self.setWindowTitle(f'Crop Data · {self.patient}')
        self.resize(1180,min(880,viewer.screen().availableGeometry().height()-40))
        layout=QVBoxLayout(self)
        split=QSplitter(Qt.Horizontal);layout.addWidget(split,1)
        left=QWidget();ll=QVBoxLayout(left);ll.addWidget(QLabel('Recordings'))
        self.recordings=QListWidget();ll.addWidget(self.recordings,1);split.addWidget(left)
        right=QWidget();self.review_page=right;rl=QVBoxLayout(right);split.addWidget(right);split.setSizes([235,945])
        crop_row=QHBoxLayout();self.heading=QLabel();self.heading.setObjectName('heading');crop_row.addWidget(self.heading)
        self.recording_status=QLabel('Not a good recording');self.recording_status.setStyleSheet('color:#C62828;font-weight:bold;')
        self.recording_status.hide();crop_row.addWidget(self.recording_status,1)
        self.good_recording=QCheckBox('Good recording');self.good_recording.setEnabled(False)
        self.good_recording.setToolTip('Mark the selected recording as good. Spans below 10.0 s cannot be marked good. Changes save automatically.')
        self.good_recording.toggled.connect(self.mark_good_recording);crop_row.addWidget(self.good_recording)
        self.lock_button=QPushButton();self.lock_button.clicked.connect(lambda:self.set_locked(not self.locked));crop_row.addWidget(self.lock_button)
        self.lock_button.setToolTip('Unlock to change the EMG spans, the good ECoG channels or the spike channel. Everything locks again when you switch recordings.')
        rl.addLayout(crop_row)
        self.crop_status=QLabel();self.crop_status.setObjectName('muted');self.crop_status.setWordWrap(True);rl.addWidget(self.crop_status);rl.addSpacing(6)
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
        for kind,label in (*SPAN_TYPES.items(),('erase','Not marked')):
            swatch=QPixmap(52,30);swatch.setDevicePixelRatio(2);swatch.fill(Qt.white);painter=QPainter(swatch)
            r,g,b,a=EmgPanel.COLORS[kind];painter.setBrush(QColor(r,g,b,a));painter.setPen(QColor(150,155,165) if kind=='erase' else QColor(r,g,b,200))
            painter.drawRect(0,0,25,14);painter.end()
            button=QPushButton(QIcon(swatch),label);button.setIconSize(swatch.deviceIndependentSize().toSize());button.setCheckable(True);button.setAutoDefault(False)
            button.setChecked(kind==self.kind);button.clicked.connect(lambda _=False,kind=kind:self.choose_kind(kind))
            group.addButton(button);self.kinds[kind]=button;emg_row.addWidget(button)
        emg_row.addStretch(1);rl.addWidget(self.emg_key)
        self.emg_tools=QWidget();emg_row=QHBoxLayout(self.emg_tools);emg_row.setContentsMargins(0,0,0,0);rl.addWidget(self.emg_tools)
        self.emg_hint=QLabel();self.emg_hint.setObjectName('muted');self.emg_hint.setWordWrap(True);emg_row.addWidget(self.emg_hint,1)
        self.remove_button=QPushButton('Remove span');self.undo_button=QPushButton('Undo')
        for button,action,keys in ((self.remove_button,self.remove_span,(Qt.Key_Backspace,Qt.Key_Delete)),(self.undo_button,self.undo,(QKeySequence.Undo,))):
            button.setAutoDefault(False);button.clicked.connect(action);emg_row.addWidget(button)
            for key in keys:QShortcut(QKeySequence(key),self,activated=action)
        self.emg_filter_controls=QWidget();filter_row=QHBoxLayout(self.emg_filter_controls)
        filter_row.setContentsMargins(0,0,0,0)
        self.emg_filter=QCheckBox('Filter EMG');filter_row.addWidget(self.emg_filter)
        self.emg_filter.setToolTip('Overlay bandpass, Hilbert amplitude envelope, and RMS of that envelope on every EMG trace. Display only.')
        filter_row.addWidget(QLabel('Bandpass'))
        self.emg_low=QDoubleSpinBox();self.emg_high=QDoubleSpinBox()
        for box,value in ((self.emg_low,1.),(self.emg_high,500.)):
            box.setRange(.01,100000.);box.setDecimals(2);box.setValue(value);box.setSuffix(' Hz')
            box.setKeyboardTracking(False);box.setEnabled(False);filter_row.addWidget(box)
        filter_row.insertWidget(filter_row.indexOf(self.emg_high),QLabel('to'))
        filter_row.addWidget(QLabel('RMS window'))
        self.emg_rms_window=QDoubleSpinBox();self.emg_rms_window.setRange(1.,2000.)
        self.emg_rms_window.setValue(100.);self.emg_rms_window.setDecimals(0);self.emg_rms_window.setSuffix(' ms')
        self.emg_rms_window.setKeyboardTracking(False);self.emg_rms_window.setEnabled(False);filter_row.addWidget(self.emg_rms_window)
        self.emg_rms_window.setToolTip('Centered moving RMS of the Hilbert amplitude envelope, not RMS of the bandpassed voltage.')
        self.emg_center_raw=QCheckBox('Center raw');self.emg_center_raw.setChecked(True);self.emg_center_raw.setEnabled(False)
        self.emg_center_raw.setToolTip('Remove each displayed run’s mean from the gray trace only, to compare shapes around zero. Stored samples and derived traces are unchanged.')
        self.emg_center_raw.toggled.connect(self.refresh_emg_baselines);filter_row.addWidget(self.emg_center_raw)
        filter_row.addStretch(1);rl.addWidget(self.emg_filter_controls)
        self.emg_filter_legend=QWidget()
        if self.read_only:
            trace_layout=QVBoxLayout(self.emg_filter_legend);trace_layout.setContentsMargins(0,0,0,0)
            trace_row=QHBoxLayout();trace_layout.addLayout(trace_row)
        else:
            trace_row=QHBoxLayout(self.emg_filter_legend)
        trace_row.setContentsMargins(0,0,0,0);trace_row.addWidget(QLabel('Show:'))
        self.emg_trace_checks={}
        for name,label,color in (('raw','Raw EMG','#777D87'),('bandpass','Bandpassed','#2878B5'),
                                 ('envelope','Hilbert envelope','#9467BD'),('rms','RMS','#D55E00'),
                                 ('upper_envelope','Upper envelope','#D62728')):
            check=QCheckBox(label);check.setChecked(name!='upper_envelope');check.setEnabled(name=='raw')
            check.setStyleSheet(f'QCheckBox:enabled {{ color: {color}; }}')
            check.setToolTip('Show or hide this trace on every EMG channel. Visibility does not change processing or saved markings.' +
                             (' Enable Filter EMG to calculate this trace.' if name!='raw' else ''))
            if name=='upper_envelope':
                check.setToolTip(f'Smooth upper outline of the Hilbert amplitude: {UPPER_ENVELOPE_MS:g} ms centered local peaks followed by Gaussian smoothing. Display only; RMS and Power use their original inputs. Enable Filter EMG first.')
            self.emg_trace_checks[name]=check;trace_row.addWidget(check)
            check.toggled.connect(self.refresh_emg_visibility)
        self.emg_power=QCheckBox('Power');self.emg_power.setEnabled(False)
        self.emg_power.setStyleSheet('QCheckBox:enabled { color: #178F73; }')
        self.emg_power.setToolTip('Centered 1-second bandpassed EMG PSD integrated over the selected power frequency range. Shows absolute band power in native amplitude units². Mean removed before each spectrum; zero means zero power. No trace within 0.5 s of a run edge or across gaps.')
        self.emg_power.toggled.connect(self.request_emg_power);trace_row.addWidget(self.emg_power)
        self.emg_power_low=QDoubleSpinBox();self.emg_power_high=QDoubleSpinBox()
        for box,value,label in ((self.emg_power_low,1.,'Lower'),(self.emg_power_high,10.,'Upper')):
            box.setRange(0.,100000.);box.setDecimals(2);box.setValue(value);box.setSuffix(' Hz')
            box.setMinimumWidth(78);box.setMaximumWidth(95);box.setKeyboardTracking(False);box.setEnabled(False)
            box.setToolTip(f'{label} frequency for the absolute power trace. Separate from the EMG bandpass filter. Mean removed before each PSD; the window stays 1 second.')
            box.valueChanged.connect(self.power_band_changed);trace_row.addWidget(box)
        power_to=QLabel('to');trace_row.insertWidget(trace_row.indexOf(self.emg_power_high),power_to)
        trace_row.addStretch(1);rl.addWidget(self.emg_filter_legend)
        self.emg_filter_status=QLabel();self.emg_filter_status.setWordWrap(True);self.emg_filter_status.hide();rl.addWidget(self.emg_filter_status)
        self.emg_filter_timer=QTimer(self);self.emg_filter_timer.setSingleShot(True);self.emg_filter_timer.setInterval(200)
        self.emg_filter_timer.timeout.connect(lambda:self.load_emg(preserve_range=self.traces_ready))
        self.emg_filter.toggled.connect(self.request_emg_processing)
        for box in (self.emg_low,self.emg_high,self.emg_rms_window):box.valueChanged.connect(self.request_emg_processing)
        psd_row=QHBoxLayout()
        self.emg_psd_select=QCheckBox('Select PSD segment');self.emg_psd_select.toggled.connect(self.toggle_psd_selection)
        self.emg_psd_select.setToolTip('Drag across any EMG trace to add its raw and filtered PSDs to the comparison window. Saved movement spans are unchanged.')
        psd_row.addWidget(self.emg_psd_select)
        self.emg_psd_hint=QLabel('Drag on an EMG in PSD mode; selections can come from different recordings.')
        self.emg_psd_hint.setObjectName('muted');self.emg_psd_hint.setWordWrap(True);psd_row.addWidget(self.emg_psd_hint,1)
        self.emg_psd_button=QPushButton('PSD comparisons');self.emg_psd_button.setAutoDefault(False)
        self.emg_psd_button.clicked.connect(self.open_emg_psd);psd_row.addWidget(self.emg_psd_button);rl.addLayout(psd_row)
        self.emg_scroll=QScrollArea();self.emg_scroll.setWidgetResizable(True);self.emg_scroll.setFrameShape(QFrame.NoFrame);rl.addWidget(self.emg_scroll,1)
        # Keep the neuron as wide as the EMG traces when their scroll bar appears.
        bar=self.emg_scroll.verticalScrollBar()
        bar.rangeChanged.connect(lambda *_:self.align_neuron_width())
        self.ecog_title=QLabel();self.ecog_title.setWordWrap(True);rl.addWidget(self.ecog_title)
        self.ecog=QListWidget();self.ecog.setFlow(QListView.LeftToRight);self.ecog.setWrapping(True);self.ecog.setResizeMode(QListView.Adjust)
        self.ecog.setSpacing(4);rl.addWidget(self.ecog)
        bottom=QHBoxLayout();self.message=QLabel();self.message.setWordWrap(True);bottom.addWidget(self.message,1)
        from review_versions_ui import open_history
        history_button=QPushButton('Good Channels History…')
        history_button.clicked.connect(lambda:open_history(self));bottom.addWidget(history_button)
        self.export_button=QPushButton('Export good_channels.json');bottom.addWidget(self.export_button)
        self.next_recording_button=QPushButton('Next recording');bottom.addWidget(self.next_recording_button)
        self.next_patient_button=QPushButton('Next patient');bottom.addWidget(self.next_patient_button)
        for button in (self.next_recording_button,self.next_patient_button):button.setAutoDefault(False)
        rl.addLayout(bottom)
        if self.read_only:
            left.hide()
            self.lock_button.hide()
            for button in (history_button,self.export_button,self.next_recording_button,self.next_patient_button):
                button.hide()
            for widget in (self.emg_psd_select,self.emg_psd_hint,self.emg_psd_button):
                widget.hide()
            # Wrap the trace controls to fit one side of a comparison.
            power_row=QHBoxLayout()
            for widget in (self.emg_power,self.emg_power_low,power_to,self.emg_power_high):
                trace_row.removeWidget(widget);power_row.addWidget(widget)
            power_row.addStretch()
            trace_layout.addLayout(power_row)
            self.kinds['tremor'].setText('Tremor')
            self.kinds['tremor'].setToolTip(SPAN_TYPES['tremor'])
            self.heading.setWordWrap(True)
            self.emg_display_options=QCheckBox('EMG display options')
            self.emg_display_options.toggled.connect(self.emg_filter_controls.setVisible)
            self.emg_display_options.toggled.connect(self.emg_filter_legend.setVisible)
            rl.insertWidget(rl.indexOf(self.emg_filter_controls),self.emg_display_options)
        self.recordings.currentRowChanged.connect(self.select_recording)
        self.spike_channel.currentIndexChanged.connect(self.choose_spike_channel)
        self.crop_button.clicked.connect(self.compute_crop)
        self.ecog.itemChanged.connect(self.mark_ecog)
        self.export_button.clicked.connect(self.export_json)
        self.next_patient_button.clicked.connect(self.next_patient)
        self.next_recording_button.clicked.connect(self.next_recording)
        self.set_patient(viewer.patient,views,follow_active=True)

    def begin_patient(self,name):
        """Keep the existing window visible while the next patient's headers load."""
        self.emg_filter_timer.stop();self.traces_ready=False
        self.pending_patient=name;self.emg_revision+=1
        self.viewer.revisions['crop_emg']=self.viewer.revisions.get('crop_emg',0)+1
        self.recordings.setEnabled(False);self.review_page.setEnabled(False)
        self.message.setText(f'Loading {name}…')

    def resume_navigation(self, message):
        self.pending_patient = None
        self.recordings.setEnabled(True)
        self.review_page.setEnabled(True)
        if self.view is not None and not self.traces_ready:
            self.load_emg()
        self.update_navigation()
        self.message.setText(message)

    def patient_load_failed(self,error):
        # Manual patient changes can move the main window before the headers load.
        if self.viewer.patient != self.patient:
            self.pending_patient = None
            self.viewer.patient = self.patient
            self.viewer.list_views((list(self.views), []))
            if self.view is not None:
                self.viewer.show_crop_recording(self.view)
        self.resume_navigation(f'Could not open the next patient: {error}')

    def set_patient(self,name,views,follow_active=False, *, recording_index=None):
        updates=self.updatesEnabled();self.setUpdatesEnabled(False)
        try:
            self.emg_revision+=1;self.pending_patient=None
            self.patient=name;self.view=None;self.review=None;self.message.clear()
            self.views=[view for view in views if view.sources and
                        (self.read_only or all(source.path.suffix.lower() in ('.map','.plx') for source in view.sources))]
            self.setWindowTitle(f'Crop Data · {name}')
            self.recordings.blockSignals(True);self.recordings.clear()
            for view in self.views:self.recordings.addItem(view.label)
            self.recordings.blockSignals(False)
            self.recordings.setEnabled(True);self.review_page.setEnabled(True)
            self.lock_button.setEnabled(bool(self.views))
            if self.views:
                active=(self.flags.identity(self.viewer.view)[0]
                        if follow_active and self.viewer.view is not None else None)
                if recording_index is None:
                    recording_index = next((i for i,view in enumerate(self.views) if self.flags.identity(view)[0]==active),0)
                self.recordings.setCurrentRow(recording_index)
            else:
                self.channels=[];self.sorted={};self.emg_panels={};self.selected=None;self.history=[]
                self.good_recording.setEnabled(False);self.recording_status.hide();self.spike_channel.clear();self.ecog.clear()
                self.heading.setText(name);self.crop_status.setText('No MAP or PLX recordings for this patient. MPX recordings are skipped.')
                self.neuron.set_channel(None,None,'needs review');self.neuron.plot.clear();self.neuron.curves=[]
                self.neuron.load_status.hide()
                page=QWidget();layout=QVBoxLayout(page);layout.addWidget(QLabel('No recordings to review.'))
                old=self.emg_scroll.takeWidget()
                if old:old.deleteLater()
                self.emg_scroll.setWidget(page);self.emg_key.hide();self.emg_tools.hide()
                self.emg_psd_select.setEnabled(False)
                self.emg_filter_controls.hide();self.emg_filter_legend.hide();self.emg_filter_status.hide()
                self.ecog.hide();self.ecog_title.clear();self.message.clear()
            self.update_navigation()
        finally:self.setUpdatesEnabled(updates)

    def update_navigation(self):
        if self.read_only:return
        ready = self.pending_patient is None
        following = bool(self.later_patients())
        more_recordings = self.recordings.currentRow() + 1 < len(self.views)
        self.next_patient_button.setEnabled(ready and following)
        self.next_patient_button.setToolTip('Open the first recording with a span of at least 10 s in a later patient.')
        self.next_recording_button.setEnabled(ready and (more_recordings or following))
        self.next_recording_button.setToolTip('Open the next recording with a span of at least 10 s.')

    def next_eligible_index(self, views, start=0):
        for index in range(start, len(views)):
            view = views[index]
            if view.duration >= MIN_GOOD_SPAN_SECONDS and self.flags.has_good_span(view):
                return index
        return None

    def next_recording(self):
        if self.pending_patient is not None:
            return
        try:
            index = self.next_eligible_index(self.views, self.recordings.currentRow() + 1)
        except (OSError, sqlite3.Error, ValueError, TypeError) as error:
            self.message.setText(f'Could not check recording spans: {error}')
            return
        if index is not None:
            self.recordings.setCurrentRow(index)
        else:
            self.next_patient()

    def later_patients(self):
        patients=[]
        tree=self.viewer.tree
        for index in range(tree.topLevelItemCount()):
            item=tree.topLevelItem(index);data=item.data(0,Qt.UserRole)
            if not item.isHidden() and data and data[0]=='patient':patients.append(data[1])
        if self.patient not in patients:
            return []
        index = patients.index(self.patient) + 1
        return [name for name in patients[index:] if self.viewer.crop_files(name)]

    def next_patient(self):
        if self.pending_patient is not None:
            return
        patients = self.later_patients()
        if not patients:
            self.message.setText('No later recording has a span of at least 10 s.')
            return
        if self.view is not None and not self.save():
            return
        if not self.viewer.save_neuron_note():
            return
        self.scan_later_patients(iter(patients))

    def scan_later_patients(self, patients):
        name = next(patients, None)
        if name is None:
            self.resume_navigation('No later recording has a span of at least 10 s.')
            return
        self.begin_patient(name)
        paths = self.viewer.crop_files(name)
        cache = self.viewer.source_cache

        def loaded(result):
            if self.viewer.crop_dialog is not self or self.pending_patient != name:
                return
            try:
                index = self.next_eligible_index(result[0])
            except (OSError, sqlite3.Error, ValueError, TypeError) as error:
                self.patient_load_failed(error)
                return
            if index is None:
                self.scan_later_patients(patients)
            elif not self.viewer.open_patient(name, crop_destination=(result, index)):
                self.resume_navigation('Could not leave the current recording.')

        self.viewer.submit('library', lambda: reader.recordings(paths, cache), loaded)

    def save(self):
        if self.read_only:return False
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
        if self.good_saved != bool(good):self.good_filter_changed=True
        self.good_saved=bool(good)
        self.good_recording.blockSignals(True);self.good_recording.setChecked(self.good_saved);self.good_recording.blockSignals(False)
        self.recording_status.setVisible(not self.good_saved)

    def mark_good_recording(self, good):
        if self.read_only or self.view is None:return
        requested_good=good
        try:good=self.flags.set_good(self.view,self.patient,good)
        except (OSError,sqlite3.Error,ValueError,TypeError) as error:
            self.sync_good_recording(self.view,self.good_saved)
            QMessageBox.warning(self,'Recording flag not saved',str(error));return
        self.sync_good_recording(self.view,good);self.good_filter_changed=True
        if self.viewer.view is not None and self.flags.identity(self.viewer.view)[0]==self.flags.identity(self.view)[0]:
            self.viewer.good_saved=bool(good)
            self.viewer.good_recording.blockSignals(True);self.viewer.good_recording.setChecked(bool(good));self.viewer.good_recording.blockSignals(False)
            self.viewer.lock_rating()
        self.message.setText('Span is below 10.0 s; this recording cannot be marked good.' if requested_good and not good else
                             'Recording marked good and saved.' if good else 'Good recording mark removed and saved.')

    def select_recording(self,index):
        if self.changing_recording or self.pending_patient is not None or not 0<=index<len(self.views):return
        if self.view is not None and self.view is not self.views[index] and not self.save():
            previous=next((i for i,view in enumerate(self.views) if view is self.view),-1)
            self.recordings.blockSignals(True);self.recordings.setCurrentRow(previous);self.recordings.blockSignals(False)
            return
        updates=self.updatesEnabled();self.setUpdatesEnabled(False);self.changing_recording=True
        try:self._select_recording(index)
        finally:
            self.changing_recording=False;self.update_navigation();self.setUpdatesEnabled(updates)

    def _select_recording(self,index):
        if not self.viewer.show_crop_recording(self.views[index]):
            previous=next((i for i,view in enumerate(self.views) if view is self.view),-1)
            self.recordings.blockSignals(True);self.recordings.setCurrentRow(previous);self.recordings.blockSignals(False)
            return
        self.emg_filter_timer.stop();self.traces_ready=False
        self.emg_revision+=1
        self.good_recording.setEnabled(False);self.message.clear()
        self.view=self.views[index]
        try:
            good=self.flags.is_good(self.view)
            self.review=self.store.load(self.view)
            # Opening a recording always starts at Span, regardless of its last crop choice.
            reset_range=self.review.crop_basis!='span'
            previous_count=self.review.requested_spikes
            if not self.read_only or self.emg_focus:
                self.review.crop_basis='whole_recording' if self.read_only else 'span'
                self.review.crop=None;self.review.requested_spikes=None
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
        if not self.read_only and reset_range and not self.save():return
        self.heading.setText(Path(self.view.label).stem)
        self.sync_good_recording(self.view,good);self.good_recording.setEnabled(not self.read_only)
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
        if self.read_only or self.review is None:return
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
            text=(f'Showing the neuron’s span, {span.start:.1f}–{span.end:.1f} s.'
                  if span else 'No span is available for this recording.')
        elif self.review.crop_basis=='whole_recording':
            text=f'Whole recording: 0–{self.view.duration:.6f} s.'
        elif self.review.crop and self.store.effective_crop(self.view,self.review):
            text=f'First {self.review.requested_spikes:,} spikes in selected cluster {self.review.selected_cluster+1}: {self.review.crop.start:.6f}–{self.review.crop.end:.6f} s.'
        elif self.review.selected_cluster_spikes is not None and self.review.selected_cluster_spikes<(self.review.requested_spikes or 1000):
            text=f'Warning: only {self.review.selected_cluster_spikes:,} spikes available; {self.review.requested_spikes:,} requested. No crop applied. Choose a smaller count or Whole recording.'
        else:
            text='The saved crop is no longer current. Choose a compatible saved sort and apply the range again, or choose Whole recording.'
        self.crop_status.setText(text+' Control-scroll over a trace to zoom; all the traces zoom together.')
        self.neuron.set_channel(next((c for c in self.spike_candidates if channel_identity(c)==key),None),
                                self.sorted[key][1] if key in self.sorted else None,decision)

    def compute_crop(self):
        if self.read_only:return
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
        if self.read_only:return
        if self.view is None:return
        visible={self.flags.channel_selector(tuple(json.loads(self.ecog.item(i).data(Qt.UserRole))))
                 for i in range(self.ecog.count())}
        checked={self.flags.channel_selector(tuple(json.loads(self.ecog.item(i).data(Qt.UserRole))))
                 for i in range(self.ecog.count()) if self.ecog.item(i).checkState()==Qt.Checked}
        selectors=(self.good_selectors-visible)|checked
        try:self.store.save_good_ecog(self.patient,selectors)
        except (OSError,sqlite3.Error,ValueError,TypeError) as error:
            QMessageBox.warning(self,'Good ECoG channels not saved',str(error));return
        self.good_selectors=selectors;self.describe_ecog()
        self.message.setText('Good ECoG channels saved for this patient.')

    def show_emg(self):
        self.emg_revision+=1
        self.emg_panels={};self.selected=None;self.history=[]
        page=QWidget();layout=QVBoxLayout(page);layout.setSizeConstraint(QLayout.SetMinimumSize)
        for channel in self.channels:
            if role_for(channel,self.roles)!='EMG' and channel_identity(channel)!=self.emg_focus:continue
            panel=EmgPanel(self,channel);self.emg_panels[panel.key]=panel;layout.addWidget(panel)
        if self.emg_panels:panel.plot.setLabel('bottom','Time (s)')
        else:layout.addWidget(QLabel('No EMG in this recording.'))
        layout.addStretch(1);layout.setContentsMargins(0,0,8,0)
        old=self.emg_scroll.takeWidget()
        if old:old.deleteLater()
        self.emg_scroll.setWidget(page)
        self.emg_key.setVisible(bool(self.emg_panels));self.set_locked(True)
        self.emg_psd_select.setEnabled(bool(self.emg_panels))
        if self.read_only:self.emg_display_options.setVisible(bool(self.emg_panels))
        show_options=bool(self.emg_panels) and (not self.read_only or self.emg_display_options.isChecked())
        self.emg_filter_controls.setVisible(show_options)
        self.emg_filter_legend.setVisible(show_options)
        self.load_emg()

    def set_locked(self,locked):
        locked=locked or self.read_only
        if not locked and self.emg_psd_select.isChecked():self.emg_psd_select.setChecked(False)
        self.locked=locked;self.lock_button.setText('Unlock to edit' if locked else 'Lock')
        self.emg_tools.setVisible(not locked and bool(self.emg_panels));self.kinds['erase'].setText('Not marked' if locked else 'Erase')
        self.emg_key.setAttribute(Qt.WA_TransparentForMouseEvents,locked)
        self.emg_key.setStyleSheet('QPushButton{font-size:13px;padding:5px 7px;border:1px solid transparent}'+('' if locked else
            'QPushButton{border-color:#CDD1D9}QPushButton:checked{border:2px solid #1C2028;padding:4px 6px;background:#EDF0F5}'))
        for button in self.kinds.values():button.setFocusPolicy(Qt.NoFocus)
        self.spike_channel.setVisible(not locked and self.spike_channel.count()>1)
        self.ecog.setFixedHeight(34 if self.ecog.count()<9 else 64);self.ecog.setVisible(not locked and self.ecog.count()>0);self.describe_ecog()
        self.select_span(None)

    def select_span(self,region):
        self.selected=region;self.remove_button.setEnabled(region is not None);self.undo_button.setEnabled(bool(self.history))
        self.emg_hint.setText('Drag this span to move it, click a color to change it, or press Delete to turn it back to Rest.' if region else
                              'Pick a color, then drag across an EMG trace to add a span. Drag the span to move it, or its edge to resize it. Click a span to change or remove it.')
        for panel in self.emg_panels.values():panel.refresh()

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
        text=('No ECoG in this recording' if not items else f'All {len(items)} channels marked good' if not other else
              f'None of the {len(items)} channels marked good' if not good else f'{len(good)} of {len(items)} channels marked good')
        # Name whichever group is shorter.
        if good and other:text+=f': {", ".join(good)}' if len(good)<=len(other) else f', all but {", ".join(other)}'
        if items and not self.locked:text+=f'. Tick each channel with a good signal. The ticks apply to all of {self.patient}’s recordings.'
        self.ecog_title.setText(titled('ECoG',text))

    def match_range(self,source,limits):
        """Zooming or moving along one trace does the same to the others."""
        if self.matching or self.view is None:return
        self.matching=True
        for panel in (self.neuron,*self.emg_panels.values()):
            if panel.plot.getViewBox() is not source:panel.plot.setXRange(*limits,padding=0)
        self.matching=False

    def toggle_psd_selection(self,enabled):
        if enabled:self.set_locked(True)
        for panel in self.emg_panels.values():panel.clear_psd_selection();panel.refresh()
        self.emg_psd_hint.setText('Drag across an EMG to add a PSD comparison. Movement spans stay locked.' if enabled else
                                'Drag on an EMG in PSD mode; selections can come from different recordings.')

    def open_emg_psd(self):
        if self.viewer.emg_psd_dialog is None:
            from emg_psd_ui import EmgPsdDialog
            self.viewer.emg_psd_dialog=EmgPsdDialog(self.viewer)
        dialog=self.viewer.emg_psd_dialog;dialog.show();dialog.raise_();dialog.activateWindow()
        return dialog

    def add_emg_psd(self,channel,start,end):
        if self.view is None or self.pending_patient is not None or not self.traces_ready:return
        settings=(self.emg_low.value(),self.emg_high.value(),self.emg_rms_window.value())
        try:validate_settings(*settings)
        except ValueError as error:
            self.message.setText(f'PSD not added: {error}');return
        self.open_emg_psd().add_segment(patient=self.patient,recording=self.view.label,channel=channel,
            start=start,end=end,duration=self.view.duration,settings=settings,
            source_cache=self.viewer.source_cache,wave_cache=self.viewer.wave_cache)

    def processing_settings(self):
        if not self.emg_filter.isChecked():return None
        settings=(self.emg_low.value(),self.emg_high.value(),self.emg_rms_window.value())
        validate_settings(*settings)
        return settings

    def refresh_emg_baselines(self,*_):
        centered=self.emg_filter.isChecked() and self.emg_center_raw.isChecked()
        self.emg_trace_checks['raw'].setText('Raw EMG (centered)' if centered else 'Raw EMG')
        for panel in self.emg_panels.values():panel.redraw_raw()

    def align_neuron_width(self):
        bar=self.emg_scroll.verticalScrollBar()
        power=POWER_AXIS_WIDTH if self.emg_power.isChecked() and self.emg_filter.isChecked() else 0
        self.neuron.layout().setContentsMargins(0,0,8+(bar.sizeHint().width() if bar.maximum()>bar.minimum() else 0)+power,8)

    def request_emg_power(self,enabled):
        self.refresh_emg_visibility()
        if enabled and not self.emg_power_ready:self.request_emg_processing()

    def power_band_changed(self,*_):
        self.emg_power_ready=False
        if self.emg_filter.isChecked() and self.emg_power.isChecked():self.request_emg_processing()

    def refresh_emg_visibility(self,*_):
        self.emg_center_raw.setEnabled(self.emg_filter.isChecked() and self.emg_trace_checks['raw'].isChecked())
        for panel in self.emg_panels.values():panel.apply_trace_visibility()
        self.align_neuron_width()

    def request_emg_processing(self,*_):
        enabled=self.emg_filter.isChecked();self.emg_power_ready=False
        self.emg_power.setEnabled(enabled)
        for box in (self.emg_low,self.emg_high,self.emg_rms_window,self.emg_power_low,self.emg_power_high):box.setEnabled(enabled)
        for name,check in self.emg_trace_checks.items():check.setEnabled(name=='raw' or enabled)
        self.emg_filter_legend.setVisible(bool(self.emg_panels))
        self.refresh_emg_visibility()
        self.refresh_emg_baselines()
        self.emg_filter_timer.stop()
        if self.view is None or self.pending_patient is not None:return
        self.emg_revision+=1
        self.viewer.revisions['crop_emg']=self.viewer.revisions.get('crop_emg',0)+1
        for panel in self.emg_panels.values():panel.clear_processing()
        self.emg_filter_timer.start()

    def load_emg(self,preserve_range=False):
        if self.view is None or self.pending_patient is not None:return
        self.emg_revision+=1;revision=self.emg_revision;self.emg_power_ready=False
        power_requested=self.emg_power.isChecked() and self.emg_filter.isChecked()
        settings=None;problem=''
        try:settings=self.processing_settings()
        except ValueError as error:problem=str(error)
        power_band=(self.emg_power_low.value(),self.emg_power_high.value())
        if power_requested:
            try:validate_power_band(*power_band)
            except ValueError as error:
                power_requested=False;problem=' '.join(filter(None,(problem,str(error))))
        if not self.emg_panels:settings=None;problem=''
        self.emg_filter_status.setText(problem);self.emg_filter_status.setVisible(bool(problem))
        panels=list(self.emg_panels.values())
        visible=(tuple(panels[0].plot.getViewBox().viewRange()[0]) if preserve_range and panels else None)
        if not preserve_range:
            self.traces_ready=False
            if self.neuron.channel is None:self.neuron.set_pieces([])
            else:panels.append(self.neuron)
        # Snapshot data only: the worker never holds or accesses QWidget objects.
        jobs=[]
        for panel in panels:
            start,end=panel.apply_range()
            jobs.append((panel.channel,start,end,isinstance(panel,EmgPanel)))
            if not preserve_range:panel.set_pieces([])
            else:panel.clear_processing()
            panel.load_status.setText('Processing EMG…' if settings and isinstance(panel,EmgPanel) else 'Loading trace…');panel.load_status.show()
        if visible:self.match_range(None,visible)
        cache=self.viewer.source_cache;wave_cache=self.viewer.wave_cache;view=self.view
        def cancelled():return revision!=self.emg_revision
        def load():
            result=[]
            for channel,start,end,is_emg in jobs:
                if cancelled():raise InterruptedError('Recording, range or EMG filter changed')
                processed=[];warnings=[]
                try:
                    resolved=reader.resolve_channels([channel],cache,cancelled)[0]
                    padding=context_seconds(settings[0],settings[2]) if settings and is_emg else 0.
                    # Preserve whole-run filter context and identical local PSD estimates.
                    # No whole-recording power reference is calculated.
                    whole=bool(power_requested and settings and is_emg)
                    pieces=reader.read_channel(resolved,0. if whole else max(0.,start-padding),
                                               view.duration if whole else min(view.duration,end+padding),wave_cache)
                    raw=trim_pieces(pieces,start,end) if padding or whole else pieces
                    if settings and is_emg:
                        try:
                            processed,warnings=process_emg(pieces,channel.fs,*settings,cancelled=cancelled,include_power=power_requested,power_band=power_band)
                            processed=upper_envelope_display(processed,channel.fs)
                            processed=trim_processed(processed,start,end)
                        except InterruptedError:raise
                        except ValueError as error:warnings=[str(error)]
                    result.append((raw,None,processed,warnings))
                except InterruptedError:raise
                except (OSError,ValueError,KeyError,TypeError) as error:result.append(([],str(error),[],[]))
            return result
        def loaded(result):
            if cancelled() or self.view is not view:return
            for panel,(pieces,error,processed,warnings) in zip(panels,result):
                panel.set_pieces(pieces,error)
                if isinstance(panel,EmgPanel) and not error:panel.set_processing(processed,warnings,power_band)
            if visible:self.match_range(None,visible)
            self.traces_ready=True;self.emg_power_ready=bool(power_requested and settings and power_band==(self.emg_power_low.value(),self.emg_power_high.value()))
        self.viewer.submit('crop_emg',load,loaded)

    def export_json(self):
        from sharing_ui import export_markings
        export_markings(self.viewer,self,
            range_overrides={self.flags.identity(self.view)[0]} if self.view is not None else ())
