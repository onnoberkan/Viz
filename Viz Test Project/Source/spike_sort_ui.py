import numpy as np
from PySide6.QtCore import Qt, Signal, QEvent
from PySide6.QtWidgets import QApplication, QDialog, QVBoxLayout, QHBoxLayout, QLabel, QCheckBox, QComboBox, QToolButton, QDoubleSpinBox, QPlainTextEdit, QScrollArea, QWidget, QPushButton, QLayout
import pyqtgraph as pg
from signal_units import set_voltage_axis
from unit_acceptance import UnitReview, isi_summary

SPIKE_COLOR = '#CE514A'


def colored_snippets(pieces, times, fs, span, low=-np.inf, high=np.inf):
    before,after=max(1,round(.0005*fs)),max(1,round(.001*fs))
    xs=[];ys=[]
    for piece in pieces:
        x=piece['x'];y=piece['y']
        if not len(x):continue
        start=max(span.start,float(x[0]),low-after/fs)
        end=min(span.end,float(x[-1])+1/fs,high+before/fs)
        selected=times[(times>=start)&(times<end)]
        if not len(selected):continue
        peaks=np.searchsorted(x,selected)
        peaks=np.clip(peaks,0,len(x)-1)
        peaks=peaks[np.abs(x[peaks]-selected)<.25/fs]
        if not len(peaks):continue
        offsets=np.arange(-before,after+1)
        indices=peaks[:,None]+offsets
        valid=(indices>=0)&(indices<len(x));clipped=np.clip(indices,0,len(x)-1)
        valid &= (x[clipped]>=span.start)&(x[clipped]<span.end)
        shape=(len(peaks),len(offsets)+1)
        xx=np.full(shape,np.nan);yy=np.full(shape,np.nan)
        xx[:,:-1]=np.where(valid,x[clipped],np.nan)
        yy[:,:-1]=np.where(valid,y[clipped],np.nan)
        xs.append(xx.ravel());ys.append(yy.ravel())
    return (np.concatenate(xs),np.concatenate(ys)) if xs else (np.empty(0),np.empty(0))


class SpikeOverlay:
    def __init__(self, plot):
        self.plot=plot;self.pieces=[];self.times=np.empty(0);self.fs=0;self.span=None
        self.snippets=pg.PlotCurveItem(pen=pg.mkPen(SPIKE_COLOR,width=1.5),connect='finite')
        self.raster=pg.PlotCurveItem(pen=pg.mkPen(SPIKE_COLOR,width=1.3),connect='pairs')
        for item in (self.snippets,self.raster):item.setZValue(30)
        self.attached=False;self._xrange=None
        plot.getViewBox().sigRangeChanged.connect(self.redraw)

    def clear(self):
        if self.attached:
            self.plot.removeItem(self.snippets);self.plot.removeItem(self.raster)
        self.attached=False;self.pieces=[];self.times=np.empty(0);self.span=None;self._xrange=None
        self.plot.spike_sort_applied=False

    def show(self, pieces, times, fs, span):
        self.pieces=pieces;self.times=np.asarray(times);self.fs=fs;self.span=span;self._xrange=None
        if not self.attached:
            for item in (self.snippets,self.raster):self.plot.addItem(item,ignoreBounds=True)
            self.attached=True
        self.plot.spike_sort_applied=True;self.redraw()

    def redraw(self, *args):
        if not self.attached:return
        (low,high),(bottom,top)=self.plot.getViewBox().viewRange()
        visible=self.times[(self.times>=low)&(self.times<=high)]
        x=np.repeat(visible,2)
        y=np.tile([bottom+.90*(top-bottom),bottom+.985*(top-bottom)],len(visible))
        self.raster.setData(x,y,connect='pairs')
        if self._xrange!=(low,high):
            self._xrange=(low,high)
            x,y=colored_snippets(self.pieces,self.times,self.fs,self.span,low,high)
            self.snippets.setData(x,y,connect='finite')


class SortDialog(QDialog):
    rerun = Signal(bool)
    applyRequested = Signal(object,int,object)
    reviewRequested = Signal(object)
    clearRequested = Signal()

    def __init__(self, channel, span, parent=None, *, read_only=False):
        super().__init__(parent)
        self.read_only=read_only
        self.channel=channel;self.span=span;self.result=None;self.error='';self.unsorted=True;self.saved_cluster=None;self.persisted_review=None
        self.setWindowTitle(f'Sort spikes · {channel.name}')
        self.setWindowModality(Qt.WindowModal)
        screen=QApplication.primaryScreen().availableGeometry()
        self.resize(min(1100,screen.width()-40),min(850,screen.height()-60))
        layout=QVBoxLayout(self)
        self.scroll=QScrollArea();self.scroll.setWidgetResizable(True);layout.addWidget(self.scroll,1)
        page=QWidget();content=QVBoxLayout(page);content.setSizeConstraint(QLayout.SetMinimumSize)
        self.scroll.setWidget(page)
        sorting_page=QWidget();sorting_layout=QVBoxLayout(sorting_page)
        content.addWidget(sorting_page)
        review_page=QWidget();review_layout=QVBoxLayout(review_page)
        content.addWidget(review_page)
        review_layout.addWidget(QLabel('Single-unit review · 3 ms ISI'))
        row=QHBoxLayout()
        row.addWidget(QLabel(f'{channel.name} · {span.start:.6g}–{span.end:.6g} s'),1)
        row.addWidget(QLabel('Threshold'))
        self.threshold=QDoubleSpinBox();self.threshold.setRange(.1,10.);self.threshold.setDecimals(1)
        self.threshold.setSingleStep(.1);self.threshold.setValue(2.);self.threshold.setSuffix(' SD')
        self.threshold.setKeyboardTracking(False);self.threshold.setMinimumWidth(100)
        self.threshold.setToolTip('Multiples of the signal standard deviation within the span. Lower values include smaller peaks and may include more noise.')
        self.threshold.valueChanged.connect(lambda _: self.request_sort(self.filtering.isChecked()) if not self.unsorted else None)
        row.addWidget(self.threshold)
        self.filtering=QCheckBox('Bandpass filter');self.filtering.setChecked(False)
        self.filtering.setToolTip('Optional 300–3000 Hz filter. Leave off for signals already filtered.')
        self.filtering.toggled.connect(lambda checked: self.request_sort(checked) if not self.unsorted else None);row.addWidget(self.filtering);sorting_layout.addLayout(row)
        self.trace=pg.PlotWidget(background='w');self.trace.setLabel('bottom','Recorded time (s)');set_voltage_axis(self.trace,channel)
        self.trace.setMenuEnabled(False);self.trace.setClipToView(True);self.trace.setDownsampling(auto=True,mode='peak')
        self.overlay=SpikeOverlay(self.trace);self.trace.setMinimumHeight(210);sorting_layout.addWidget(self.trace,2)
        plots=QHBoxLayout()
        self.waveforms=pg.PlotWidget(background='w');self.waveforms.setLabel('bottom','Spike time (ms)');set_voltage_axis(self.waveforms,channel)
        self.pca=pg.PlotWidget(background='w');self.pca.setLabel('bottom','PC1');self.pca.setLabel('left','PC2')
        for plot in (self.waveforms,self.pca):plot.setMenuEnabled(False);plot.setMinimumHeight(145);plots.addWidget(plot)
        sorting_layout.addLayout(plots,1)
        review_plots=QHBoxLayout()
        self.isi_plot=pg.PlotWidget(background='w');self.isi_plot.setLabel('bottom','Interspike interval (ms)')
        self.isi_plot.setLabel('left','Count');self.isi_plot.setMenuEnabled(False)
        self.isi_plot.addItem(pg.LinearRegionItem((0,3),movable=False,brush=pg.mkBrush(220,85,60,55),pen=pg.mkPen(220,85,60)))
        self.stability_plot=pg.PlotWidget(background='w');self.stability_plot.setLabel('bottom','Recorded time (s)')
        self.stability_plot.setLabel('left','Spike peak-to-peak (native counts)');self.stability_plot.setMenuEnabled(False)
        self.cardiac_plot=pg.PlotWidget(background='w');self.cardiac_plot.setLabel('bottom','Recorded time (s)')
        self.cardiac_plot.setLabel('left','Cardiac reference');self.cardiac_plot.setMenuEnabled(False)
        self.cardiac_plot.setXLink(self.stability_plot);self.cardiac_plot.hide()
        temporal=QVBoxLayout();temporal.addWidget(self.stability_plot);temporal.addWidget(self.cardiac_plot)
        self.isi_plot.setMinimumHeight(155);self.stability_plot.setMinimumHeight(155)
        review_plots.addWidget(self.isi_plot);review_plots.addLayout(temporal);review_layout.addLayout(review_plots,1)
        self.isi_summary=QLabel('Select a cluster to review.');review_layout.addWidget(self.isi_summary)
        self.cardiac_status=QLabel('No ECG or pulse channel was loaded. Use an external cardiac reference if available, and describe any concerns in the notes.')
        self.cardiac_status.setWordWrap(True);review_layout.addWidget(self.cardiac_status)
        self.review_decision='needs_review'
        self.decision_status=QLabel('Single-unit decision: Needs review');review_layout.addWidget(self.decision_status)
        self.spike_count_warning=QLabel();self.spike_count_warning.setWordWrap(True)
        self.spike_count_warning.setStyleSheet('color: #9A4D00; font-weight: bold;')
        self.spike_count_warning.hide();review_layout.addWidget(self.spike_count_warning)
        self.review_notes=QPlainTextEdit();self.review_notes.setPlaceholderText('Review notes, including waveform or cardiac-cycle concerns')
        self.review_notes.setFixedHeight(80);review_layout.addWidget(self.review_notes)
        self.status=QLabel('Sorting…');self.status.setWordWrap(True);layout.addWidget(self.status)
        footer=QHBoxLayout()
        self.cluster=QComboBox();self.cluster.setMinimumWidth(230);self.cluster.setSizeAdjustPolicy(QComboBox.AdjustToContents);self.cluster.setEnabled(False);self.cluster.currentIndexChanged.connect(self.update_selection);footer.addWidget(self.cluster)
        self.clear_button=QToolButton(text='Clear')
        self.clear_button.setToolTip('Remove saved sorting for this channel and return to the recording.')
        self.clear_button.clicked.connect(self.clearRequested.emit);footer.addWidget(self.clear_button)
        self.apply_button=QPushButton('Sort')
        self.apply_button.setAutoDefault(False)
        self.apply_button.setToolTip('Calculate spike clusters within the selected span.')
        self.apply_button.clicked.connect(lambda: self.request_sort(self.filtering.isChecked()))
        footer.addWidget(self.apply_button)
        self.accept_button=QPushButton('Accept unit');self.reject_button=QPushButton('Reject unit')
        self.accept_button.setToolTip('Save the selected cluster, accept it, and return to the recording.')
        self.reject_button.setToolTip('Save the selected cluster, reject it, and return to the recording.')
        self.accept_button.clicked.connect(lambda: self.decide('accepted'))
        self.reject_button.clicked.connect(lambda: self.decide('rejected'))
        for button in (self.accept_button,self.reject_button):button.setAutoDefault(False);button.setEnabled(False);footer.addWidget(button)
        layout.addLayout(footer)
        self.scroll_plots=[plot.viewport() for plot in (self.trace,self.waveforms,self.pca,
                          self.isi_plot,self.stability_plot,self.cardiac_plot)]
        for viewport in self.scroll_plots:viewport.installEventFilter(self)
        self.scroll.setToolTip('Scroll to move through sorting and review. Hold Control while scrolling over a graph to zoom.')

        if self.read_only:
            self.threshold.setReadOnly(True)
            self.filtering.setEnabled(False)
            self.review_notes.setReadOnly(True)
            for button in (self.clear_button,self.apply_button,self.accept_button,self.reject_button):
                button.hide()

    def eventFilter(self, watched, event):
        if (event.type()==QEvent.Wheel and watched in getattr(self,'scroll_plots',[])
                and not event.modifiers()):
            delta=event.pixelDelta().y() or event.angleDelta().y()/120*60
            if delta:
                bar=self.scroll.verticalScrollBar();bar.setValue(bar.value()-round(delta))
                event.accept();return True
        return super().eventFilter(watched,event)

    def review_data(self):
        previous=(self.persisted_review if self.cluster.currentData()==self.saved_cluster
                  else None) or UnitReview()
        return UnitReview(self.review_decision,previous.distinct_waveforms,
                          previous.clear_refractory,previous.cardiac,
                          previous.cardiac_evidence,self.review_notes.toPlainText())

    def set_review(self,review=None,remember=True):
        if remember:self.persisted_review=review
        review=review or UnitReview()
        self.review_decision=review.decision
        self.decision_status.setText('Single-unit decision: '+review.decision.replace('_',' ').capitalize())
        self.review_notes.setPlainText(review.notes)

    def decide(self, decision):
        if self.result is None or self.cluster.currentIndex()<0:return
        self.review_decision=decision
        if self.cluster.currentData()==self.saved_cluster:
            self.reviewRequested.emit(self.review_data())
        else:
            self.applyRequested.emit(self.result,int(self.cluster.currentData()),self.review_data())

    def enable_decisions(self, enabled):
        for button in (self.accept_button,self.reject_button):button.setEnabled(enabled)

    def clear_review_plots(self):
        self.isi_plot.clear();self.stability_plot.clear()
        self.isi_summary.setText('Select a cluster to review.')

    def set_cardiac_trace(self,name,pieces):
        self.cardiac_plot.clear()
        for piece in pieces:
            self.cardiac_plot.plot(piece['x'],piece['y'],pen=pg.mkPen('#637593',width=1))
        self.cardiac_plot.setVisible(bool(pieces))
        if pieces:
            self.cardiac_plot.setLabel('left',name)
            self.cardiac_status.setText(f'{name} is aligned with spike amplitude over recorded time. Inspect for repeated cardiac-linked changes in spike shape and describe any concerns in the notes.')
        else:
            self.cardiac_status.setText('No usable ECG or pulse trace was loaded. Use an external cardiac reference if available, and describe any concerns in the notes.')

    def request_sort(self, filtering=False):
        self.unsorted=False
        self.result=None;self.error='';self.saved_cluster=None;self.persisted_review=None;self.apply_button.setEnabled(False);self.cluster.setEnabled(False)
        self.enable_decisions(False);self.set_review();self.clear_review_plots()
        self.spike_count_warning.hide()
        self.clear_button.setEnabled(True)
        self.status.setText('Sorting…');self.overlay.clear()
        self.trace.clear();self.waveforms.clear();self.pca.clear()
        self.rerun.emit(bool(filtering))

    def set_unsorted(self, pieces):
        self.unsorted=True;self.result=None;self.error='';self.saved_cluster=None;self.persisted_review=None;self.overlay.clear()
        self.enable_decisions(False);self.set_review();self.clear_review_plots()
        self.spike_count_warning.hide()
        self.trace.clear();self.waveforms.clear();self.pca.clear()
        for piece in pieces:self.trace.plot(piece['x'],piece['y'],pen=pg.mkPen('#555B64',width=1))
        self.trace.setXRange(self.span.start,self.span.end,padding=0);self.trace.enableAutoRange(axis='y')
        self.cluster.clear();self.cluster.setEnabled(False);self.clear_button.setEnabled(False)
        self.status.setText('No sorting saved.')
        self.apply_button.setText('Sort');self.apply_button.setEnabled(True)
        self.apply_button.setToolTip('Sort this channel within the selected span.')

    def failed(self, message):
        self.result=None;self.error=message;self.status.setText(message);self.apply_button.setEnabled(True);self.cluster.setEnabled(False);self.enable_decisions(False)
        self.spike_count_warning.hide();self.clear_review_plots()

    def set_result(self, result, saved=False):
        self.unsorted=False;self.result=result;self.overlay.clear();self.trace.clear()
        self.spike_count_warning.hide();self.enable_decisions(False);self.clear_review_plots()
        self.saved_cluster=result.selected if saved else None;self.persisted_review=None
        self.threshold.blockSignals(True);self.threshold.setValue(float(result.parameters.get('threshold_sd',2.)));self.threshold.blockSignals(False)
        self.apply_button.setEnabled(True);self.clear_button.setEnabled(True)
        for piece in result.preview:self.trace.plot(piece['x'],piece['y'],pen=pg.mkPen('#555B64',width=1))
        self.trace.setXRange(self.span.start,self.span.end,padding=0);self.trace.enableAutoRange(axis='y')
        self.cluster.blockSignals(True);self.cluster.clear()
        for label in np.unique(result.labels):
            self.cluster.addItem(f'Cluster {int(label)+1} · {int(np.sum(result.labels==label))} spikes',int(label))
        self.cluster.setCurrentIndex(self.cluster.findData(result.selected));self.cluster.blockSignals(False)
        self.cluster.setEnabled(bool(len(result.times)));self.enable_decisions(bool(len(result.times)))
        if not len(result.times):self.status.setText('No spikes detected within this span.');return
        self.update_selection()

    def update_selection(self):
        if self.result is None or self.cluster.currentIndex()<0:return
        result=self.result;selected=self.cluster.currentData();mask=result.labels==selected
        self.enable_decisions(True)
        self.set_review(self.persisted_review if selected==self.saved_cluster else UnitReview(),remember=False)
        selected_count=int(mask.sum())
        warning=f'Warning: this cluster has {selected_count:,} spikes, fewer than 1,000.' if selected_count<1000 else ''
        if warning and not self.read_only:
            warning+=' You can still accept this unit and use the whole recording or crop to a smaller number of spikes.'
        self.spike_count_warning.setText(warning);self.spike_count_warning.setVisible(bool(warning))
        self.status.setText(f'{len(result.times):,} detected · {selected_count:,} in selected cluster. '
                            + (warning if warning else 'Scroll down for the 3 ms ISI check.'))
        self.overlay.show(result.preview,result.times[mask],result.fs,self.span)
        self.waveforms.clear();self.pca.clear()
        time=(np.arange(result.waveforms.shape[1])-max(1,round(.0005*result.fs)))/result.fs*1000
        for label in np.unique(result.labels):
            waveforms=result.waveforms[result.labels==label]
            color=SPIKE_COLOR if label==selected else '#A2A7AF'
            sample=waveforms[np.linspace(0,len(waveforms)-1,min(100,len(waveforms)),dtype=int)]
            x=np.tile(np.r_[time,np.nan],len(sample));y=np.column_stack((sample,np.full(len(sample),np.nan))).ravel()
            self.waveforms.plot(x,y,connect='finite',pen=pg.mkPen(color,width=.5))
            self.waveforms.plot(time,waveforms.mean(axis=0),pen=pg.mkPen(color,width=2))
            features=result.features[result.labels==label]
            features=features[np.linspace(0,len(features)-1,min(2000,len(features)),dtype=int)]
            self.pca.addItem(pg.ScatterPlotItem(features[:,0],features[:,1],size=4,pen=None,brush=color))
        selected_times=result.times[mask]
        summary=isi_summary(selected_times)
        self.isi_summary.setText(f'{summary["spikes"]:,} selected spikes · {summary["under_3_ms"]:,} of '
                                 f'{summary["intervals"]:,} intervals below 3 ms '
                                 f'({summary["percent_under_3_ms"]:.2f}%). Inspect the shaded 0–3 ms region.')
        self.isi_plot.clear()
        self.isi_plot.addItem(pg.LinearRegionItem((0,3),movable=False,brush=pg.mkBrush(220,85,60,55),pen=pg.mkPen(220,85,60)))
        if len(selected_times)>1:
            intervals=np.diff(selected_times)*1000
            edges=np.arange(0,max(10.5,min(100.5,float(np.ceil(np.percentile(intervals,99)*2)/2)+.5)),.5)
            counts,_=np.histogram(intervals,bins=edges)
            self.isi_plot.addItem(pg.BarGraphItem(x=edges[:-1]+.25,height=counts,width=.48,brush=pg.mkBrush('#647C98')))
            self.isi_plot.setXRange(0,max(10,min(100,float(np.percentile(intervals,99)))),padding=0)
        self.stability_plot.clear()
        waves=result.waveforms[mask]
        if len(waves):
            keep=np.linspace(0,len(waves)-1,min(len(waves),5000),dtype=int)
            amplitude=np.ptp(waves[keep],axis=1)
            self.stability_plot.addItem(pg.ScatterPlotItem(selected_times[keep],amplitude,size=3,pen=None,brush=pg.mkBrush('#596F8F')))

    def apply_selected(self):
        if self.unsorted:
            self.request_sort(self.filtering.isChecked());return
        if self.result is not None and self.cluster.currentIndex()>=0:
            self.applyRequested.emit(self.result,int(self.cluster.currentData()),self.review_data())
