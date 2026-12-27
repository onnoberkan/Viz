import numpy as np
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QApplication, QDialog, QSizePolicy, QVBoxLayout, QHBoxLayout, QLabel, QCheckBox, QComboBox, QToolButton, QDoubleSpinBox, QPlainTextEdit, QScrollArea, QWidget, QPushButton, QLayout
import pyqtgraph as pg
from plot_view import Heights, PageScroll, draw_curve, fit_height, new_plot
from shift_zoom import ShiftXWheelFilter
import theme
from signal_units import set_voltage_axis
from unit_acceptance import UnitReview, isi_summary

SPIKE_COLOR = theme.SPIKES


def colored_snippets(pieces, times, fs, span, low=-np.inf, high=np.inf, step=1):
    """The samples of each spike as one line. With a step, the lowest and highest of every so many samples stand for them."""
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
        if step>1:
            # Spikes at the edge of the span lack some samples. fmax and fmin pass over those.
            first=np.arange(0,len(offsets),step)
            top,bottom=(f.reduceat(yy[:,:-1],first,axis=1) for f in (np.fmax,np.fmin))
            centers=(np.fmax.reduceat(xx[:,:-1],first,axis=1)+np.fmin.reduceat(xx[:,:-1],first,axis=1))/2
            shape=(len(peaks),2*len(first)+1);xx=np.full(shape,np.nan);yy=np.full(shape,np.nan)
            xx[:,:-1]=np.repeat(centers,2,axis=1);yy[:,0:-1:2]=top;yy[:,1::2]=bottom
        xs.append(xx.ravel());ys.append(yy.ravel())
    return (np.concatenate(xs),np.concatenate(ys)) if xs else (np.empty(0),np.empty(0))


class SpikeOverlay:
    def __init__(self, plot):
        self.plot=plot;self.pieces=[];self.times=np.empty(0);self.fs=0;self.span=None
        self.snippets=pg.PlotCurveItem(pen=pg.mkPen(SPIKE_COLOR,width=1.5),connect='finite')
        self.raster=pg.PlotCurveItem(pen=pg.mkPen(SPIKE_COLOR,width=1.3),connect='pairs')
        for item in (self.snippets,self.raster):item.setZValue(30)
        self.attached=False;self._drawn=None
        plot.getViewBox().ready.connect(self.redraw)

    def clear(self):
        if self.attached:
            self.plot.removeItem(self.snippets);self.plot.removeItem(self.raster)
        self.attached=False;self.pieces=[];self.times=np.empty(0);self.span=None;self._drawn=None
        self.plot.spike_sort_applied=False

    def show(self, pieces, times, fs, span):
        self.pieces=pieces;self.times=np.asarray(times);self.fs=fs;self.span=span;self._drawn=None
        if not self.attached:
            for item in (self.snippets,self.raster):self.plot.addItem(item,ignoreBounds=True)
            self.attached=True
        self.plot.spike_sort_applied=True;self.plot.getViewBox().update()

    def redraw(self):
        if not self.attached:return
        box=self.plot.getViewBox();(low,high),(bottom,top)=box.viewRange()
        # As many samples as pyqtgraph joins in the trace itself: a fifth of a pixel.
        step=max(1,int((high-low)*self.fs/max(box.width(),1)/5));shown=(low,high,step)
        if self._drawn==(shown,bottom,top):return
        moved=self._drawn is None or self._drawn[0]!=shown;self._drawn=(shown,bottom,top)
        visible=self.times[(self.times>=low)&(self.times<=high)]
        x=np.repeat(visible,2)
        y=np.tile([bottom+.90*(top-bottom),bottom+.985*(top-bottom)],len(visible))
        self.raster.setData(x,y,connect='pairs')
        if moved:
            x,y=colored_snippets(self.pieces,self.times,self.fs,self.span,low,high,step)
            self.snippets.setData(x,y,connect='finite')


class SortDialog(QDialog):
    rerun = Signal(bool)
    applyRequested = Signal(object,int,object)
    reviewRequested = Signal(object)
    clearRequested = Signal()

    def __init__(self, channel, span, parent=None):
        super().__init__(parent)
        self.channel=channel;self.span=span;self.result=None;self.error='';self.unsorted=True;self.saved_cluster=None;self.persisted_review=None
        self.setWindowTitle(f'Sort spikes · {channel.name}')
        self.setWindowModality(Qt.WindowModal)
        screen=QApplication.primaryScreen().availableGeometry()
        self.resize(min(1100,screen.width()-40),min(850,screen.height()-60))
        layout=QVBoxLayout(self)
        self.scroll=QScrollArea();self.scroll.setWidgetResizable(True);layout.addWidget(self.scroll,1)
        page=QWidget();content=QVBoxLayout(page);content.setSizeConstraint(QLayout.SetMinimumSize)
        self.scroll.setWidget(page)
        sorting_page=QWidget();sorting_layout=self.sorting_layout=QVBoxLayout(sorting_page);self.isi_end=100.
        content.addWidget(sorting_page,1)
        review_page=QWidget();review_layout=QVBoxLayout(review_page)
        content.addWidget(review_page)
        for part in (content,sorting_layout,review_layout):part.setContentsMargins(0,0,0,0)
        row=QHBoxLayout()
        row.addWidget(QLabel(f'{channel.name} · {span.start:.1f}–{span.end:.1f} s'),1)
        row.addWidget(QLabel('Threshold'))
        self.threshold=QDoubleSpinBox();self.threshold.setRange(.1,10.);self.threshold.setDecimals(1)
        self.threshold.setSingleStep(.1);self.threshold.setValue(2.);self.threshold.setSuffix(' SD')
        self.threshold.setKeyboardTracking(False);self.threshold.setMinimumWidth(100)
        self.threshold.setToolTip('Multiples of the signal’s SD in the span. Lower finds smaller peaks and more noise.')
        self.threshold.valueChanged.connect(lambda _: self.request_sort(self.filtering.isChecked()) if not self.unsorted else None)
        row.addWidget(self.threshold)
        self.filtering=QCheckBox('Bandpass');self.filtering.setChecked(False)
        self.filtering.setToolTip('300–3000 Hz. Leave off if already filtered.')
        self.filtering.toggled.connect(lambda checked: self.request_sort(checked) if not self.unsorted else None);row.addWidget(self.filtering);sorting_layout.addLayout(row)
        self.trace=new_plot();self.trace.setLabel('bottom','Recorded time (s)');set_voltage_axis(self.trace,channel)
        self.shift_zoom=ShiftXWheelFilter(self.trace);self.trace.setClipToView(True);self.trace.setDownsampling(auto=True,mode='peak')
        self.overlay=SpikeOverlay(self.trace);self.trace.setMinimumHeight(170);sorting_layout.addWidget(self.trace,3)
        # The waveforms, clusters, intervals and amplitudes sit side by side, so one look covers the whole unit.
        plots=self.plots_row=QHBoxLayout();plots.setSpacing(10)
        def titled(title,*items):
            column=QVBoxLayout();column.setSpacing(2);label=QLabel(title);label.setObjectName('plottitle');label.setAlignment(Qt.AlignCenter);column.addWidget(label)
            for item in items:column.addWidget(item,1)
            plots.addLayout(column,1)
        self.waveforms=new_plot();self.waveforms.setLabel('bottom','Spike time (ms)');set_voltage_axis(self.waveforms,channel)
        self.pca=new_plot();self.pca.setLabel('bottom','PC1');self.pca.setLabel('left','PC2')
        for plot in (self.waveforms,self.pca):plot.setMinimumHeight(170)
        sorting_layout.addLayout(plots,2);sorting_layout.addStretch(0)
        self.isi_plot=new_plot();self.isi_plot.setLabel('bottom','Interspike interval (ms)')
        self.isi_plot.setLabel('left','Count')
        self.isi_plot.addItem(pg.LinearRegionItem((0,3),movable=False,brush=pg.mkBrush(192,57,43,40),pen=pg.mkPen(192,57,43)))
        self.stability_plot=new_plot();self.stability_plot.setLabel('bottom','Recorded time (s)')
        self.stability_plot.setLabel('left','Peak-to-peak')
        self.cardiac_plot=new_plot();self.cardiac_plot.setLabel('bottom','Recorded time (s)')
        self.cardiac_plot.setLabel('left','Cardiac')
        self.cardiac_plot.setXLink(self.stability_plot);pair=[self.stability_plot.getViewBox(),self.cardiac_plot.getViewBox()]
        for box in pair:box.partners=lambda:pair
        self.cardiac_plot.hide()
        titled('Waveforms',self.waveforms);titled('Clusters',self.pca);titled('Interspike intervals',self.isi_plot);titled('Spike size (native counts)',self.stability_plot,self.cardiac_plot)
        facts=QHBoxLayout();facts.setSpacing(18);review_layout.addLayout(facts)
        self.isi_summary=QLabel('')
        self.cardiac_status=QLabel('No ECG or pulse channel');self.cardiac_status.setToolTip('If you have another cardiac reference, check it and describe any concerns in the notes.')
        self.cardiac_status.setObjectName('muted')
        self.review_decision='needs_review'
        self.decision_status=QLabel('Unit: needs review');self.decision_status.setObjectName('title')
        for label in (self.decision_status,self.isi_summary,self.cardiac_status):facts.addWidget(label)
        facts.addStretch(1)
        self.spike_count_warning=QLabel();self.spike_count_warning.setWordWrap(True)
        self.spike_count_warning.setStyleSheet(f'color: {theme.WARNING}; font-weight: 600;')
        self.spike_count_warning.hide();review_layout.addWidget(self.spike_count_warning)
        self.review_notes=QPlainTextEdit();self.review_notes.setPlaceholderText('Waveform or cardiac concerns…')
        label=QLabel('REVIEW NOTES');label.setObjectName('subheading');review_layout.addWidget(label);self.review_notes.setFixedHeight(56);review_layout.addWidget(self.review_notes)
        self.status=QLabel('Sorting…');self.status.setWordWrap(True);layout.addWidget(self.status)
        footer=QHBoxLayout()
        self.cluster=QComboBox();self.cluster.setMinimumWidth(230);self.cluster.setSizeAdjustPolicy(QComboBox.AdjustToContents);self.cluster.setEnabled(False);self.cluster.currentIndexChanged.connect(self.update_selection);footer.addWidget(self.cluster)
        self.clear_button=QToolButton(text='Clear')
        self.clear_button.setToolTip('Delete the saved sort for this channel.')
        self.clear_button.clicked.connect(self.clearRequested.emit);footer.addWidget(self.clear_button)
        self.apply_button=QPushButton('Sort')
        self.apply_button.setAutoDefault(False)
        self.apply_button.setToolTip('Find spike clusters in the span.')
        self.apply_button.clicked.connect(lambda: self.request_sort(self.filtering.isChecked()))
        footer.addWidget(self.apply_button)
        self.accept_button=QPushButton('Accept unit');self.reject_button=QPushButton('Reject unit')
        self.accept_button.setToolTip('Save this cluster as accepted.')
        self.reject_button.setToolTip('Save this cluster as rejected.')
        self.accept_button.clicked.connect(lambda: self.decide('accepted'))
        self.reject_button.clicked.connect(lambda: self.decide('rejected'))
        self.accept_button.setObjectName('primary');footer.addStretch(1)
        for button in (self.accept_button,self.reject_button):button.setAutoDefault(False);button.setEnabled(False);footer.addWidget(button)
        layout.addLayout(footer)
        # Their preferred height is 480, which would push the review off the page.
        for plot in (self.trace,self.waveforms,self.pca,self.isi_plot,self.stability_plot,self.cardiac_plot):plot.setSizePolicy(QSizePolicy.Expanding,QSizePolicy.Ignored)
        self.page_scroll=PageScroll(self.scroll)
        for plot in (self.trace,self.waveforms,self.pca,self.isi_plot,self.stability_plot,self.cardiac_plot):self.page_scroll.watch(plot)

    def use_heights(self,store,changed):
        """The recording, and the row of plots under it, can each be made taller or shorter."""
        def arrange(resized):
            self.sorting_layout.setStretchFactor(self.trace,0 if resized else 3);self.sorting_layout.setStretchFactor(self.plots_row,0 if resized else 2)
            self.sorting_layout.setStretch(self.sorting_layout.count()-1,1 if resized else 0);changed()
        self.heights=Heights(store,arrange);self.heights.add('trace',self.trace);self.heights.add('plots',self.waveforms,self.pca,self.isi_plot,beside=(self.stability_plot,self.cardiac_plot))
        self.heights.apply()

    def reset_view(self):
        self.trace.setXRange(self.span.start,self.span.end,padding=0);self.isi_plot.setXRange(0,self.isi_end,padding=0)
        for plot in (self.trace,self.isi_plot):fit_height(plot)
        for plot in (self.waveforms,self.pca,self.stability_plot,self.cardiac_plot):plot.enableAutoRange()

    def set_embedded(self,embedded):
        margin=0 if embedded else 11;self.layout().setContentsMargins(margin,margin,margin,margin)

    def running(self):return self.result is None and not self.unsorted and not self.error

    def has_unsaved(self):
        """A new sort, or review notes that differ from the saved ones."""
        if self.result is not None and self.saved_cluster is None:return bool(len(self.result.times))
        saved=self.persisted_review.notes if self.persisted_review and self.cluster.currentData()==self.saved_cluster else ''
        return self.review_notes.toPlainText().strip()!=saved.strip()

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
        self.decision_status.setText('Unit: '+review.decision.replace('_',' '))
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
        self.isi_summary.setText('')

    def set_cardiac_trace(self,name,pieces):
        self.cardiac_plot.clear()
        for piece in pieces:
            draw_curve(self.cardiac_plot,piece['x'],piece['y'],theme.ACCENT)
        self.cardiac_plot.setVisible(bool(pieces))
        if pieces:
            self.cardiac_plot.setLabel('left',name)
            self.cardiac_status.setText(f'Look for spike size changing with {name}.')
        else:
            self.cardiac_status.setText('No ECG or pulse channel')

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
        for piece in pieces:draw_curve(self.trace,piece['x'],piece['y'],theme.ACCENT)
        self.trace.setXRange(self.span.start,self.span.end,padding=0);self.trace.enableAutoRange(axis='y')
        self.cluster.clear();self.cluster.setEnabled(False);self.clear_button.setEnabled(False)
        self.status.setText('Not sorted')
        self.apply_button.setText('Sort');self.apply_button.setEnabled(True)
        self.apply_button.setToolTip('Find spike clusters in the span.')

    def failed(self, message):
        self.result=None;self.error=message;self.status.setText(message);self.apply_button.setEnabled(True);self.cluster.setEnabled(False);self.enable_decisions(False)
        self.spike_count_warning.hide();self.clear_review_plots()

    def set_result(self, result, saved=False):
        self.unsorted=False;self.result=result;self.overlay.clear();self.trace.clear()
        self.spike_count_warning.hide();self.enable_decisions(False);self.clear_review_plots()
        self.saved_cluster=result.selected if saved else None;self.persisted_review=None
        self.threshold.blockSignals(True);self.threshold.setValue(float(result.parameters.get('threshold_sd',2.)));self.threshold.blockSignals(False)
        self.apply_button.setEnabled(True);self.clear_button.setEnabled(True)
        for piece in result.preview:draw_curve(self.trace,piece['x'],piece['y'],theme.ACCENT)
        self.trace.setXRange(self.span.start,self.span.end,padding=0);self.trace.enableAutoRange(axis='y')
        self.cluster.blockSignals(True);self.cluster.clear()
        for label in np.unique(result.labels):
            self.cluster.addItem(f'Cluster {int(label)+1} · {int(np.sum(result.labels==label))} spikes',int(label))
        self.cluster.setCurrentIndex(self.cluster.findData(result.selected));self.cluster.blockSignals(False)
        self.cluster.setEnabled(bool(len(result.times)));self.enable_decisions(bool(len(result.times)))
        if not len(result.times):self.status.setText('No spikes found');return
        self.update_selection()

    def update_selection(self):
        if self.result is None or self.cluster.currentIndex()<0:return
        result=self.result;selected=self.cluster.currentData();mask=result.labels==selected
        self.enable_decisions(True)
        self.set_review(self.persisted_review if selected==self.saved_cluster else UnitReview(),remember=False)
        selected_count=int(mask.sum())
        warning='Fewer than 1,000 spikes in this cluster.' if selected_count<1000 else ''
        self.spike_count_warning.setText(warning);self.spike_count_warning.setVisible(bool(warning))
        self.status.setText(f'{selected_count:,} of {len(result.times):,} spikes in this cluster')
        self.overlay.show(result.preview,result.times[mask],result.fs,self.span)
        self.waveforms.clear();self.pca.clear()
        time=(np.arange(result.waveforms.shape[1])-max(1,round(.0005*result.fs)))/result.fs*1000
        for label in np.unique(result.labels):
            waveforms=result.waveforms[result.labels==label]
            color=SPIKE_COLOR if label==selected else '#A8A8A8'
            sample=waveforms[np.linspace(0,len(waveforms)-1,min(100,len(waveforms)),dtype=int)]
            x=np.tile(np.r_[time,np.nan],len(sample));y=np.column_stack((sample,np.full(len(sample),np.nan))).ravel()
            self.waveforms.plot(x,y,connect='finite',pen=pg.mkPen(color,width=.5))
            self.waveforms.plot(time,waveforms.mean(axis=0),pen=pg.mkPen(color,width=2))
            features=result.features[result.labels==label]
            features=features[np.linspace(0,len(features)-1,min(2000,len(features)),dtype=int)]
            self.pca.addItem(pg.ScatterPlotItem(features[:,0],features[:,1],size=4,pen=None,brush=color))
        selected_times=result.times[mask]
        summary=isi_summary(selected_times)
        self.isi_summary.setText(f'{summary["percent_under_3_ms"]:.2f}% of intervals under 3 ms '
                                 f'({summary["under_3_ms"]:,} of {summary["intervals"]:,})')
        self.isi_plot.clear()
        self.isi_plot.addItem(pg.LinearRegionItem((0,3),movable=False,brush=pg.mkBrush(192,57,43,40),pen=pg.mkPen(192,57,43)))
        if len(selected_times)>1:
            intervals=np.diff(selected_times)*1000
            edges=np.arange(0,max(10.5,min(100.5,float(np.ceil(np.percentile(intervals,99)*2)/2)+.5)),.5)
            counts,_=np.histogram(intervals,bins=edges)
            self.isi_plot.addItem(pg.BarGraphItem(x=edges[:-1]+.25,height=counts,width=.48,brush=pg.mkBrush('#92A6C1'),pen=pg.mkPen(None)))
            self.isi_end=max(10,min(100,float(np.percentile(intervals,99))));self.isi_plot.setXRange(0,self.isi_end,padding=0)
        self.stability_plot.clear()
        waves=result.waveforms[mask]
        if len(waves):
            keep=np.linspace(0,len(waves)-1,min(len(waves),5000),dtype=int)
            amplitude=np.ptp(waves[keep],axis=1)
            self.stability_plot.addItem(pg.ScatterPlotItem(selected_times[keep],amplitude,size=3,pen=None,brush=pg.mkBrush(theme.ACCENT)))

    def apply_selected(self):
        if self.unsorted:
            self.request_sort(self.filtering.isChecked());return
        if self.result is not None and self.cluster.currentIndex()>=0:
            self.applyRequested.emit(self.result,int(self.cluster.currentData()),self.review_data())
