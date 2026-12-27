from pathlib import Path
from collections import Counter, OrderedDict
import argparse
import json
import os
import sqlite3
import sys
import time
APP_STARTED = time.perf_counter()
VERSION = '3.16.0'
BUILD = '100'
import numpy as np
from PySide6.QtCore import Qt, QObject, Signal, QRunnable, QThreadPool, QTimer, QEvent
from PySide6.QtGui import QColor, QIcon, QPixmap, QPainter, QKeySequence
from PySide6.QtWidgets import QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QSplitter, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QTreeWidget, QTreeWidgetItem, QCheckBox, QFileDialog, QMessageBox, QToolButton, QMenu, QScrollArea, QFrame, QSizePolicy, QListWidget, QListWidgetItem, QWidgetAction, QTabWidget, QComboBox, QStackedWidget
pg = None
import alpha_reader as reader
import channel_quality
from signal_units import set_voltage_axis, voltage_calibration
from shift_zoom import shift_zoom_x
import theme
import patient_targets
import hemispheres
import in_window
import emg_overlay
import library_paths
from gui_lifetime import install_gui_garbage_collection
from recording_flags import RecordingFlags
from crop_data import CropStore
from channel_roles import ChannelRoleStore, is_plx, role_for
from neuron_notes import NeuronNotes
from span_editor import SpanEditor
from spike_sorting import SpikeSortStore, sort_channel, source_signature
from unit_acceptance import UnitAcceptanceStore, validate_review
from spike_features import FeatureStore, calculate_features, METRICS
from workspace_tabs import TabPage




# The tabs, in the order a recording is usually worked through.
TABS=(('traces','Traces','Drag or swipe sideways to move in time. Double-click to enlarge.'),
      ('sort','Sort spikes','Sort a spike channel, then accept or reject the unit.'),
      ('features','Features','Firing features of the sorted neuron.'),
      ('spans','EMG spans','Mark rest and movement. Tick the good ECoG channels.'),
      ('spectra','Spectra','Power spectra, colored by channel quality.'),
      ('clinical','Clinical data','Diagnosis, age, disease duration and UPDRS.'))
PLOT_TABS=('traces','sort','features','spans','spectra')


def page():
    w=QWidget();layout=QVBoxLayout(w);layout.setContentsMargins(12,12,12,12);layout.setSpacing(10)
    return w,layout

class Signals(QObject):
    done=Signal(str,int,object,str)

class Task(QRunnable):
    def __init__(self,key,revision,fn):
        super().__init__();self.key=key;self.revision=revision;self.fn=fn;self.signals=Signals()
    def run(self):
        try:self.signals.done.emit(self.key,self.revision,self.fn(),'')
        except Exception as e:self.signals.done.emit(self.key,self.revision,None,str(e))

class ChannelList(QListWidget):
    def mouseReleaseEvent(self,event):
        item=self.itemAt(event.position().toPoint())
        if event.button()==Qt.LeftButton and item and item.flags() & Qt.ItemIsUserCheckable:
            item.setCheckState(Qt.Unchecked if item.checkState()==Qt.Checked else Qt.Checked)
            event.accept();return
        super().mouseReleaseEvent(event)
    def keyPressEvent(self,event):
        item=self.currentItem()
        if event.key() in (Qt.Key_Space,Qt.Key_Return,Qt.Key_Enter) and item and item.flags() & Qt.ItemIsUserCheckable:
            item.setCheckState(Qt.Unchecked if item.checkState()==Qt.Checked else Qt.Checked)
            event.accept();return
        super().keyPressEvent(event)

class ChannelMenu(QMenu):
    channelToggled=Signal(object,bool)
    def __init__(self,parent=None):
        super().__init__(parent)
        self.list=ChannelList()
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self.list.setTextElideMode(Qt.ElideRight);self.list.setUniformItemSizes(True)
        self.list.setStyleSheet('QListWidget { border: none; outline: none; } QListWidget::item { padding: 7px 10px; } QListWidget::item:selected { background: #F0F0F0; color: #272727; }')
        action=QWidgetAction(self);action.setDefaultWidget(self.list);self.addAction(action)
        self.list.itemChanged.connect(lambda item:self.channelToggled.emit(item.data(Qt.UserRole),item.checkState()==Qt.Checked))
        self.fit_list()
    def clear(self):
        self.list.clear()
    def add_channel(self,label,key,checked,tooltip='',color=None):
        item=QListWidgetItem(label);item.setToolTip(tooltip or label);item.setData(Qt.UserRole,key)
        if color:item.setForeground(QColor(color))
        item.setFlags(Qt.ItemIsEnabled|Qt.ItemIsSelectable|Qt.ItemIsUserCheckable)
        item.setCheckState(Qt.Checked if checked else Qt.Unchecked);self.list.addItem(item)
    def add_note(self,label,tooltip=''):
        item=QListWidgetItem(label);item.setFlags(Qt.NoItemFlags);item.setToolTip(tooltip or label);self.list.addItem(item)
    def available(self):
        return (self.parentWidget() or self).screen().availableGeometry()
    def fit_list(self):
        screen=self.available()
        height=self.list.sizeHintForRow(0) if self.list.count() else self.fontMetrics().height()+14
        self.list.setFixedSize(min(460,screen.width()-24),min(360,screen.height()-40,max(1,self.list.count())*height+2))
        self.setFixedSize(self.list.width()+2,self.list.height()+2)
        if self.isVisible():self.keep_on_screen()
    def keep_on_screen(self):
        screen=self.available()
        self.move(max(screen.left(),min(self.x(),screen.right()-self.width()+1)),
                  max(screen.top(),min(self.y(),screen.bottom()-self.height()+1)))
    def showEvent(self,event):
        super().showEvent(event);self.keep_on_screen();self.list.setFocus()

class Viewer(QMainWindow):
    def __init__(self,root):
        super().__init__();install_gui_garbage_collection();self.root=Path(root);self.pool=QThreadPool(self);self.pool.setMaxThreadCount(2)
        self.quality_pool=QThreadPool(self);self.quality_pool.setMaxThreadCount(1)
        self.revisions={};self.callbacks={};self.catalog={};self.views=[];self.view=None;self.patient=None;self.loaded=[];self.ready=False;self.error='';self.issues=[]
        self.source_cache=None;self.wave_cache=None;self.trace_cache=OrderedDict();self.spare_plots=[];self.catalog_loaded=False
        self.flags=None;self.good_saved=False;self.rating_unlocked=False;self.filtered_records={};self.filtered_files={};self.targets={};self.hemispheres={};self.hemisphere_files={}
        self.catalog_sources={}
        self.progress_revision=None
        self.available_channels=[];self.selected_channels=[];self.loaded_by_channel={};self.plot_keys=[];self.plot_heights={};self.tab_heights={'sort':{},'spans':{}};self.emg_modes={'filtered':False,'auto':False,'overlay':False,'spectrum':False};self.emg_overlay=emg_overlay.defaults();self.emg_spectra=None;self.page_scroll=None;self.channel_roles={}
        self.active_spike_channel=None;self.sort_dialog=None;self.recording_windows={};self.spike_results={};self.spike_store_error='';self.sort_progress={}
        self.feature_dialog=None;self.saved_note=''
        self.sorted_color=QColor(theme.SUCCESS)
        marker=QPixmap(12,12);marker.fill(Qt.transparent)
        painter=QPainter(marker);painter.setRenderHint(QPainter.Antialiasing);painter.setPen(Qt.NoPen);painter.setBrush(self.sorted_color);painter.drawEllipse(2,2,8,8);painter.end()
        self.sorted_icon=QIcon(marker);marker=QPixmap(marker);marker.fill(Qt.transparent)
        painter=QPainter(marker);painter.setRenderHint(QPainter.Antialiasing);painter.setPen(Qt.NoPen);painter.setBrush(Qt.white);painter.drawEllipse(2,2,8,8);painter.end()
        self.sorted_icon.addPixmap(marker,QIcon.Selected)
        self.channels_complete=False;self.channel_error='';self.pending_channel_selection=None;self.channel_preferences=None
        self.auto_channels=True;self.quality_pending=False;self.channel_quality={};self.quality_cache=OrderedDict();self.channel_votes={}
        self.quality_store=None;self.labels_pending=False;self.label_error='';self.spectrum_dialog=None;self.crop_dialog=None;self.crop_span=None
        self.trace_timer=QTimer(self,interval=120,singleShot=True);self.trace_timer.timeout.connect(self.load_trace)
        self.setWindowTitle('Viz — Read-only recordings');self.fit_window();self.setMinimumSize(940,600)
        self.sort_ready=False;self.features_ready=False;self.filling=False;self.resume_at=None;self.last_tab='traces';self.clinical_dialog=None
        self.fill_timer=QTimer(self,interval=0,singleShot=True);self.fill_timer.timeout.connect(self.fill_pages)
        split=QSplitter(Qt.Horizontal);split.setHandleWidth(6);split.setChildrenCollapsible(False);self.setCentralWidget(split)
        split.addWidget(self.build_sidebar());split.addWidget(self.build_workspace());split.setStretchFactor(1,1);split.setSizes([285,1035])
        self.trace=None;self.depth=None;self.traces=[]
        self.trace_area.viewport().installEventFilter(self)
        menu=self.menuBar().addMenu('File')
        for title,fn in [('Choose folder…',self.choose_folder),('Refresh',self.scan),('Reset view',self.reset_current_view),('Save image…',self.save_image),('Recording details…',self.details)]:
            action=menu.addAction(title);action.triggered.connect(lambda _=False,fn=fn:fn())
            if title=='Reset view':action.setShortcut(QKeySequence('Ctrl+0'))
        from sharing_ui import export_markings, import_markings, use_local_markings, choose_markings_copy
        menu.addSeparator()
        menu.addAction('Export everything…').triggered.connect(lambda:export_markings(self))
        menu.addAction('Import markings…').triggered.connect(lambda:import_markings(self))
        menu.addAction('Choose saved markings…').triggered.connect(lambda:choose_markings_copy(self))
        menu.addAction('Use my local markings').triggered.connect(lambda:use_local_markings(self))
        self.build_go_menu();self.update_header()
        QTimer.singleShot(0,self.scan)
    def fit_window(self):
        screen=self.screen().availableGeometry();self.resize(min(1320,screen.width()-40),min(880,screen.height()-60))
    def build_sidebar(self):
        """Which recordings to list, the list, and what applies to the whole library."""
        left,ll=page();left.setMinimumWidth(230)
        self.search=QLineEdit(placeholderText='Search patients…',clearButtonEnabled=True);self.search.textChanged.connect(self.filter);ll.addWidget(self.search)
        shown=QHBoxLayout();shown.setSpacing(1)
        self.show_all=QPushButton('All');self.only_good=QPushButton('Good');self.only_bad=QPushButton('Bad');self.show_movement=QPushButton('Movement')
        self.show_all.setToolTip('Every recording.')
        self.only_good.setToolTip('Recordings marked good.')
        self.only_bad.setToolTip('Recordings not marked good, including rejected units.')
        self.show_movement.setToolTip('Recordings with movement marked on EMG, good or not.')
        for place,button in zip(('first','middle','middle','last'),(self.show_all,self.only_good,self.only_bad,self.show_movement)):
            button.setObjectName('segment');button.setProperty('place',place);button.setCheckable(True);button.setFocusPolicy(Qt.NoFocus);shown.addWidget(button,1)
        self.show_all.setChecked(True);self.show_all.clicked.connect(self.clear_recording_filter)
        for button in (self.only_good,self.only_bad,self.show_movement):button.toggled.connect(lambda checked,source=button:self.recording_filter_changed(source,checked))
        ll.addLayout(shown)
        types=QHBoxLayout();types.setSpacing(12);self.type_boxes={}
        for suffix,label,tip in (('.map','MAP','Alpha Omega .map, 12 or 24 kHz.'),
                                 ('.mpx','MPX','Alpha Omega .mpx, 44 kHz.'),
                                 ('.plx','PLX','Plexon-format copies (UCSF_141 onward), converted from APM (20 kHz) or Alpha Omega (24 kHz).')):
            box=QCheckBox(label);box.setChecked(True);box.setToolTip(tip);box.toggled.connect(self.format_changed);types.addWidget(box);self.type_boxes[suffix]=box
        types.addStretch(1);ll.addLayout(types);self.filters_applied=self.filters()
        self.tree=QTreeWidget(headerHidden=True,indentation=12);self.tree.currentItemChanged.connect(self.choose);self.tree.itemExpanded.connect(self.expanded);ll.addWidget(self.tree,1)
        self.sort_total=QLabel('0 patients · 0 sorted neurons');self.sort_total.setObjectName('muted');self.sort_total.setWordWrap(False)
        self.sort_total_help='Totals follow the filters, not the search. Each sorted channel in a recording counts as one neuron.'
        self.sort_total.setToolTip(self.sort_total_help);ll.addWidget(self.sort_total)
        self.export_button=QPushButton('Export everything');self.export_button.setToolTip('Save all markings, spike sorts and clinical data in one file.')
        self.export_button.clicked.connect(self.export_all);ll.addWidget(self.export_button)
        return left
    def build_workspace(self):
        """The open recording: what it is, one tab for each step, and its notes."""
        right,rl=page();rl.setContentsMargins(16,12,16,8);rl.setSpacing(6)
        header=QHBoxLayout();header.setSpacing(6);self.title=QLabel('Choose a patient');self.title.setObjectName('heading');self.title.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Preferred);header.addWidget(self.title,1)
        self.good_recording=QCheckBox('Good recording');self.good_recording.hide();self.good_recording.toggled.connect(self.mark_good);header.addWidget(self.good_recording)
        self.rating_lock=QToolButton(text='Unlock');self.rating_lock.setToolTip('Allow one change to this rating.');self.rating_lock.hide();self.rating_lock.clicked.connect(self.toggle_rating_lock);header.addWidget(self.rating_lock)
        header.addSpacing(14)
        self.previous_button=QToolButton(text='‹');self.next_button=QToolButton(text='›');self.position=QLabel();self.position.setObjectName('position');self.position.setAlignment(Qt.AlignCenter)
        self.previous_button.setToolTip('Previous recording (⌘[)');self.next_button.setToolTip('Next recording (⌘])')
        self.previous_button.clicked.connect(lambda:self.step_recording(-1));self.next_button.clicked.connect(lambda:self.step_recording(1))
        for widget in (self.previous_button,self.position,self.next_button):header.addWidget(widget)
        for button in (self.previous_button,self.next_button):button.setObjectName('step')
        self.next_patient_button=QPushButton('Next patient');self.next_patient_button.clicked.connect(self.next_patient);header.addWidget(self.next_patient_button)
        head=QWidget();head.setLayout(header);header.setContentsMargins(0,0,0,0);head.setFixedHeight(34);rl.addWidget(head)
        self.subtitle=QLabel('');self.subtitle.setObjectName('muted');rl.addWidget(self.subtitle)
        self.tabs=QTabWidget();self.pages={};self.tabs.setDocumentMode(True);self.tabs.tabBar().setDrawBase(False);self.tabs.tabBar().setExpanding(False)
        for name,label,tip in TABS:
            tab=self.build_traces() if name=='traces' else TabPage()
            if name!='traces':self.pages[name]=tab;tab.changed.connect(self.update_header)
            self.tabs.setTabToolTip(self.tabs.addTab(tab,label),tip)
        corner=QWidget();cl=QHBoxLayout(corner);cl.setContentsMargins(0,0,0,4);cl.setSpacing(6)
        self.channel_picker=QComboBox();self.channel_picker.setToolTip('Spike channel to sort.')
        self.channel_picker.activated.connect(lambda index:self.set_spike_channel(self.channel_picker.itemData(index)));cl.addWidget(self.channel_picker)
        self.reset_heights_button=QToolButton(text='Reset heights');self.reset_heights_button.clicked.connect(self.reset_heights);self.reset_heights_button.hide();cl.addWidget(self.reset_heights_button)
        self.reset_button=QToolButton(text='Reset view');self.reset_button.setToolTip('Undo zooming and moving on this tab (⌘0).');self.reset_button.clicked.connect(self.reset_current_view);self.reset_button.hide();cl.addWidget(self.reset_button)
        self.tabs.setCornerWidget(corner,Qt.TopRightCorner);self.tabs.currentChanged.connect(self.tab_changed)
        body=QSplitter(Qt.Vertical);body.setHandleWidth(6);body.setChildrenCollapsible(False);body.addWidget(self.tabs);body.addWidget(self.build_notes());body.setStretchFactor(0,1);body.setSizes([640,92]);rl.addWidget(body,1)
        self.note=QLabel('');self.note.setObjectName('muted');rl.addWidget(self.note)
        return right
    def build_traces(self):
        tab=QWidget();layout=QVBoxLayout(tab);layout.setContentsMargins(0,8,0,0);layout.setSpacing(8);tools=QHBoxLayout();tools.setSpacing(6)
        self.channel_button=QToolButton(text='Channels');self.channel_button.setObjectName('menu');self.channel_button.setToolTip('Channels to show for this patient.');self.channel_button.setPopupMode(QToolButton.InstantPopup)
        self.channel_menu=ChannelMenu(self.channel_button);self.channel_menu.aboutToShow.connect(self.load_available_channels);self.channel_button.setMenu(self.channel_menu)
        self.channel_menu.channelToggled.connect(self.toggle_channel);self.channel_button.hide();tools.addWidget(self.channel_button)
        self.span_editor=SpanEditor(self);self.span_editor.may_unlock=self.leave_sort
        for update in (self.refresh_spike_sorts,self.refresh_sort_progress,self.span_range_changed):self.span_editor.changed.connect(update)
        tools.addWidget(self.span_editor)
        tools.addStretch(1);layout.addLayout(tools)
        self.trace_area=QScrollArea();self.trace_area.setWidgetResizable(True);self.trace_area.setFrameShape(QFrame.NoFrame);self.trace_area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff);trace_holder=QWidget()
        plots_layout=QVBoxLayout(trace_holder);plots_layout.setContentsMargins(0,0,0,0);plots_layout.setSpacing(12);self.plots_layout=plots_layout
        self.trace_layout=QVBoxLayout();self.trace_layout.setSpacing(12);plots_layout.addLayout(self.trace_layout,1)
        self.trace_area.setWidget(trace_holder);layout.addWidget(self.trace_area,1)
        self.trace_stack=QStackedWidget();self.trace_stack.addWidget(tab)  # An enlarged trace is added as a second page.
        return self.trace_stack
    def build_notes(self):
        panel=QWidget();layout=QVBoxLayout(panel);layout.setContentsMargins(0,6,0,0);layout.setSpacing(4);row=QHBoxLayout()
        self.notes_title=QLabel('NOTES');self.notes_title.setObjectName('subheading');row.addWidget(self.notes_title)
        self.notes_status=QLabel('');self.notes_status.setObjectName('muted');row.addWidget(self.notes_status,1)
        self.notes_save=QPushButton('Save');self.notes_save.clicked.connect(self.save_neuron_note);row.addWidget(self.notes_save);layout.addLayout(row)
        self.notes_edit=QPlainTextEdit();self.notes_edit.setPlaceholderText('Add a note…');self.notes_edit.setMinimumHeight(44)
        self.notes_edit.textChanged.connect(self.note_edited);layout.addWidget(self.notes_edit,1)
        self.notes_edit.setEnabled(False);self.notes_save.setEnabled(False)
        return panel
    def build_go_menu(self):
        menu=self.menuBar().addMenu('Go')
        for number,(name,label,_) in enumerate(TABS,1):
            action=menu.addAction(label);action.setShortcut(QKeySequence(f'Ctrl+{number}'));action.triggered.connect(lambda _=False,name=name:self.show_tab(name))
        menu.addSeparator()
        for title,keys,fn in (('Previous recording','Ctrl+[',lambda:self.step_recording(-1)),('Next recording','Ctrl+]',lambda:self.step_recording(1)),
                              ('Next patient','Ctrl+Shift+N',self.next_patient)):
            action=menu.addAction(title);action.setShortcut(QKeySequence(keys));action.triggered.connect(lambda _=False,fn=fn:fn())

    # ---- tabs
    def current_tab(self):return TABS[self.tabs.currentIndex()][0]
    def show_tab(self,name):
        index=next(i for i,tab in enumerate(TABS) if tab[0]==name)
        if index!=self.tabs.currentIndex():self.tabs.setCurrentIndex(index)
        else:self.fill_pages()
    def tab_changed(self,_):
        left,self.last_tab=self.last_tab,self.current_tab()
        self.lock_rating();self.fill_pages()
        # Under a filter, a recording edited on EMG spans stays listed until you leave that tab.
        if left=='spans':QTimer.singleShot(0,self.refresh_filtered_list)
    def schedule_fill(self):
        if not self.filling:self.fill_timer.start()
    def fill_pages(self):
        """Open the review for the current recording in the tab on screen."""
        if self.filling:return
        self.filling=True
        try:
            name=self.current_tab();page=self.pages.get(name)
            if page is not None:
                need=self.tab_needs(name)
                if need is None:need=getattr(self,f'load_{name}')()
                if need is not None and page.dialog is None:page.show_message(*need)
        finally:self.filling=False
        self.update_header()
    def tab_needs(self,name):
        """What is missing before this tab can open, as a message with an optional button. None when it can open."""
        if not self.patient:return ('Choose a patient',)
        if name=='clinical':return None
        if self.view is None:return (self.error or self.subtitle.text() or 'Choose a recording',)
        if name in ('spans','spectra'):return None
        if self.error:return (self.error,)
        if not self.ready:return ('Loading…',)
        if not self.spike_channels():return ('No spike channel shown. Tick one under Channels.','Go to Traces',lambda:self.show_tab('traces'))
        if self.span_editor.span is None or self.span_editor.load_error:return ('Span unavailable. Reopen the recording.',)
        if not self.span_editor.locked:return ('Lock the span first','Lock span',self.span_editor.toggle_lock)
        if name=='features' and self.active_spike_channel not in self.spike_results:
            return ('Sort this channel first','Go to Sort spikes',lambda:self.show_tab('sort'))
        return None
    def reviewing_spans(self):
        """The EMG spans tab is on screen. There, as in the earlier Crop Data window, the rating changes with one click."""
        page=self.pages['spans']
        return (self.current_tab()=='spans' and page.dialog is not None and self.view is not None
                and self.crop_dialog is not None and self.crop_dialog.view is not None
                and self.flags.identity(self.crop_dialog.view)[0]==self.flags.identity(self.view)[0])
    def update_header(self):
        name=self.current_tab();rows=self.recording_items();row=self.recording_row()
        shown=self.view is not None
        for widget in (self.previous_button,self.position,self.next_button):widget.setVisible(shown)
        if row is not None:
            hidden=len(self.catalog.get(self.patient,[]))-len(self.patient_files(self.patient))
            self.position.setText(f'{row+1} of {len(rows)}'+(' · filtered' if hidden else ''))
            self.position.setToolTip('Some recordings are hidden by the filters.' if hidden else '')
        else:self.position.setText('');self.position.setToolTip('')
        self.previous_button.setEnabled(bool(row));self.next_button.setEnabled(row is not None and row+1<len(rows))
        following=self.next_patient_name();self.next_patient_button.setVisible(self.patient is not None);self.next_patient_button.setEnabled(following is not None)
        self.next_patient_button.setToolTip(f'{following} (⇧⌘N)' if following else 'This is the last patient listed.')
        live=self.reviewing_spans();self.good_recording.setVisible(shown);self.rating_lock.setVisible(shown and not live);self.good_recording.setEnabled(live or self.rating_unlocked)
        self.channel_button.setVisible(shown);self.update_resets()
        channels=self.spike_channels() if shown else []
        self.channel_picker.setVisible(name in ('sort','features') and len(channels)>1)
        if [self.channel_picker.itemData(i) for i in range(self.channel_picker.count())]!=[c.key for c in channels]:
            self.channel_picker.clear()
            for channel in channels:self.channel_picker.addItem(channel.name,channel.key)
        self.channel_picker.setCurrentIndex(next((i for i,c in enumerate(channels) if c.key==self.active_spike_channel),-1))

    # ---- moving between recordings
    def patient_item(self,name=None):
        wanted=('patient',name or self.patient)
        return next((self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount()) if self.tree.topLevelItem(i).data(0,Qt.UserRole)==wanted),None)
    def recording_items(self):
        parent=self.patient_item() if self.patient else None
        items=[parent.child(i) for i in range(parent.childCount())] if parent is not None else []
        return [item for item in items if (item.data(0,Qt.UserRole) or ('',))[0]=='view' and not item.isHidden()]
    def recording_row(self):
        if self.view is None:return None
        active=self.flags.identity(self.view)[0]
        return next((i for i,item in enumerate(self.recording_items()) if self.flags.identity(self.views[item.data(0,Qt.UserRole)[1]])[0]==active),None)
    def step_recording(self,step):
        rows=self.recording_items();row=self.recording_row()
        if row is not None and 0<=row+step<len(rows):self.tree.setCurrentItem(rows[row+step])
    def select_current_item(self):
        """Point the list at the open recording, for example after a move was refused."""
        row=self.recording_row();item=self.recording_items()[row] if row is not None else self.patient_item() if self.patient else None
        self.tree.blockSignals(True);self.tree.setCurrentItem(item);self.tree.blockSignals(False)
    def next_patient_name(self):
        patients=[]
        for index in range(self.tree.topLevelItemCount()):
            item=self.tree.topLevelItem(index);data=item.data(0,Qt.UserRole)
            if not item.isHidden() and data and data[0]=='patient':patients.append(data[1])
        if self.patient not in patients:return None
        index=patients.index(self.patient)+1
        return patients[index] if index<len(patients) else None
    def next_patient(self):
        name=self.next_patient_name()
        if name is not None:self.open_patient(name)
    def leave_sort(self):
        """Ask before a sort or review notes that were never saved are lost."""
        if self.sort_dialog is None or not self.sort_dialog.has_unsaved():return True
        if in_window.ask(self,'Unsaved sort',f'{self.sort_dialog.channel.name} has not been saved. Accept or reject the unit to save it.',('Keep sorting','Discard'))!=1:return False
        self.cancel_spike_sorting();return True
    def export_all(self):
        if self.reviewing_spans():self.crop_dialog.export_json();return
        from sharing_ui import export_markings
        export_markings(self)
    def eventFilter(self,watched,event):
        if event.type()==QEvent.Wheel and watched is not self.trace_area.viewport():
            plot=next((trace for trace in self.traces if watched is trace.viewport()),None)
            if plot is not None and shift_zoom_x(plot,event,self.traces):return True
        if event.type()==QEvent.MouseButtonDblClick:
            plot=next((trace for trace in self.traces if watched is trace.viewport()),None)
            if plot is not None and event.button()==Qt.LeftButton:
                point=plot.mapToScene(event.position().toPoint())
                if plot.getViewBox().sceneBoundingRect().contains(point) and self.open_recording_from_trace(plot):
                    return True
        if watched is self.trace_area.viewport() and event.type()==QEvent.Resize:
            self.size_trace_panels()
        return super().eventFilter(watched,event)
    def size_trace_panels(self):
        space=self.trace_area.viewport().height();height=max(180,(space-3*12)//4)
        plots=self.traces+([self.depth] if self.depth is not None else [])
        shown=[plot for plot in plots if not plot.isHidden()];resized=any(plot.height_key in self.plot_heights for plot in shown)
        # Once a trace has its own height, the others keep the height they had, and any spare room is left at the bottom.
        usual=max(height,(space-12*(len(shown)-1))//max(1,len(shown)))
        for plot in plots:
            custom=self.plot_heights.get(plot.height_key)
            if custom:plot.setFixedHeight(custom)
            elif resized:plot.setFixedHeight(usual)
            else:plot.setMinimumHeight(height);plot.setMaximumHeight(16777215)
            plot.height_grip.reset.setVisible(bool(custom))
        self.plots_layout.setStretchFactor(self.trace_layout,0 if resized else max(1,len(self.selected_channels)))
        self.plots_layout.setStretch(self.plots_layout.count()-1,1 if resized else 0)
        self.update_resets()
        self.trace_area.verticalScrollBar().setSingleStep(max(20,height//3))
    def set_plot_height(self,plot,height):
        if plot.height_key is None:return
        if height is None:self.plot_heights.pop(plot.height_key,None)
        else:self.plot_heights[plot.height_key]=height
        self.size_trace_panels()
    def tab_review(self):
        page=self.pages.get(self.current_tab());return page.dialog if page is not None else None
    def update_resets(self):
        name=self.current_tab();review=self.tab_review();heights=getattr(review,'heights',None)
        self.reset_button.setVisible(self.view is not None and name in PLOT_TABS and (name=='traces' or review is not None))
        self.reset_heights_button.setVisible(any(trace.height_key in self.plot_heights for trace in self.traces) if name=='traces' and self.view is not None and not self.recording_windows else heights is not None and heights.resized())
    def reset_heights(self):
        if self.current_tab()=='traces':self.plot_heights.clear();self.size_trace_panels()
        else:self.tab_review().heights.reset()
    def reset_current_view(self):
        """Undo zooming and moving on the tab on screen."""
        if self.current_tab()=='traces':
            enlarged=next(iter(self.recording_windows.values()),None)
            if enlarged is not None:enlarged.restore_view()
            else:self.reset_view()
        elif hasattr(self.tab_review(),'reset_view'):self.tab_review().reset_view()
    def plot(self):
        global pg
        if pg is None:
            import pyqtgraph as pg
            pg.setConfigOptions(antialias=False,background='w',foreground=theme.TEXT)
        from plot_view import HeightGrip, PageScroll, new_plot
        if self.page_scroll is None:self.page_scroll=PageScroll(self.trace_area)
        p=new_plot();p.setSizePolicy(QSizePolicy.Expanding,QSizePolicy.Ignored);p.setMinimumHeight(50);p.getAxis('left').setWidth(70)
        p.getViewBox().partners=lambda:[trace.getViewBox() for trace in self.traces]
        p.viewport().installEventFilter(self);self.page_scroll.watch(p);p.height_key=None;p.height_grip=HeightGrip(p,self.set_plot_height)
        p.scene().sigMouseClicked.connect(lambda event,plot=p:self.select_spike_channel(plot) if event.button()==Qt.LeftButton else None)
        return p
    def ensure_plots(self):
        if self.trace is not None:return
        self.trace=self.plot();self.trace.setLabel('left','Amplitude');self.trace.setLabel('bottom','Recorded time (s)');self.trace_layout.addWidget(self.trace,1);self.traces=[self.trace]
        self.depth=self.plot();self.depth.setLabel('left','Depth (mm)');self.depth.setLabel('bottom','Recorded time (s)');self.depth.setXLink(self.trace);self.depth.height_key=('depth',);self.plots_layout.addWidget(self.depth,1);self.plots_layout.addStretch(0);self.depth.hide()
    def submit(self,key,fn,callback,pool=None):
        revision=self.revisions.get(key,0)+1;self.revisions[key]=revision;self.callbacks[key]=callback
        task=Task(key,revision,fn);task.signals.done.connect(self.done);(pool or self.pool).start(task)
    def done(self,key,revision,result,error):
        if revision!=self.revisions.get(key):return
        if key=='sort' and error:
            if self.sort_dialog:self.sort_dialog.failed(error)
            return
        if key=='sort_cardiac' and error:
            if self.sort_dialog:self.sort_dialog.cardiac_status.setText(f'Could not load the cardiac reference: {error}')
            return
        if key=='features' and error:
            if self.feature_dialog:self.feature_dialog.failed(error)
            return
        if key=='notch' and error:
            if self.spectrum_dialog:self.spectrum_dialog.notch_failed(error)
            return
        if key=='crop_emg' and error:
            if self.crop_dialog:self.crop_dialog.message.setText(f'Could not load EMG: {error}')
            return
        if key=='emg_movement' and error:
            if self.crop_dialog:self.crop_dialog.message.setText(f'Could not check EMG for movement: {error}')
            return
        if key=='emg_overlay' and error:
            if self.crop_dialog:self.crop_dialog.filtering=None;self.crop_dialog.message.setText(f'Could not filter EMG: {error}')
            return
        if key=='labels' and error:
            self.labels_pending=False;self.label_error=error;self.update_channel_menu();return
        if key=='quality' and error:
            self.quality_pending=False;self.channel_error=error;self.update_channel_menu()
            self.rebuild_traces();self.note.setText('Channel check failed. Open Channels to retry.')
            return
        if error:self.error=error;self.note.setText(error);self.schedule_fill();return
        self.callbacks[key](result)
    def clear(self):
        if not self.save_neuron_note() or not self.leave_sort():QTimer.singleShot(0,self.select_current_item);return False
        self.revisions['notch']=self.revisions.get('notch',0)+1
        self.close_enlarged()
        self.cancel_features();self.features_ready=False
        self.cancel_spike_sorting();self.spike_results={};self.spike_store_error='';self.active_spike_channel=None;self.sort_ready=False
        self.span_editor.clear()
        self.trace_timer.stop()
        self.revisions['trace']=self.revisions.get('trace',0)+1;self.view=None;self.ready=False;self.error='';self.loaded=[]
        self.revisions['quality']=self.revisions.get('quality',0)+1
        self.revisions['labels']=self.revisions.get('labels',0)+1
        self.auto_channels=True;self.quality_pending=False;self.channel_quality={};self.labels_pending=False;self.label_error=''
        self.available_channels=[];self.selected_channels=[];self.loaded_by_channel={};self.channels_complete=False;self.channel_error='';self.pending_channel_selection=None;self.channel_preferences=None;self.channel_roles={}
        self.channel_menu.clear();self.crop_span=None
        self.pages['spectra'].close_dialog()
        self.lock_rating()
        self.good_recording.blockSignals(True);self.good_recording.setChecked(False);self.good_recording.blockSignals(False);self.good_saved=False
        self.clear_traces()
        if self.depth is not None:self.depth.clear();self.depth.hide()
        self.note.clear()
        self.notes_edit.blockSignals(True);self.notes_edit.clear();self.notes_edit.blockSignals(False)
        self.notes_edit.setEnabled(False);self.notes_save.setEnabled(False);self.notes_status.clear()
        self.update_header();self.schedule_fill()
        return True
    def note_edited(self):
        self.notes_save.setEnabled(self.view is not None and self.notes_edit.toPlainText()!=self.saved_note)
        self.notes_status.setText('Not saved yet' if self.notes_save.isEnabled() else 'Saved')
    def load_neuron_note(self):
        try:self.saved_note=NeuronNotes(self.flags).load(self.view)
        except (OSError,sqlite3.Error,ValueError,TypeError) as error:
            self.saved_note='';self.notes_status.setText(f'Could not load note: {error}')
            self.notes_edit.setEnabled(False);self.notes_save.setEnabled(False);return
        self.notes_edit.blockSignals(True);self.notes_edit.setPlainText(self.saved_note);self.notes_edit.blockSignals(False)
        self.notes_edit.setEnabled(True);self.notes_save.setEnabled(False)
        self.notes_status.setText('Saved' if self.saved_note else '')
    def save_neuron_note(self):
        if self.view is None or not self.notes_save.isEnabled():return True
        value=self.notes_edit.toPlainText()
        try:NeuronNotes(self.flags).save(self.view,value)
        except (OSError,sqlite3.Error,ValueError,TypeError) as error:
            in_window.warn(self,'Cannot save neuron note',f'Could not save this note to {self.flags.path}:\n{error}')
            self.notes_status.setText('Not saved')
            return False
        self.saved_note=value;self.notes_save.setEnabled(False);self.notes_status.setText('Saved')
        return True
    def clear_traces(self):
        if self.trace is None:return
        self.span_editor.set_plots([])
        for trace in self.traces:
            if hasattr(trace,'spike_overlay'):trace.spike_overlay.clear()
        for trace in self.traces[1:]:self.put_away(trace)
        self.traces=[self.trace];self.plot_keys=[];self.trace.clear();self.trace.recording_pieces=None;self.trace.setTitle('');self.trace.showAxis('bottom');self.trace.height_key=None
    def put_away(self,trace):
        """Keep a plot for the next recording, which needs about as many. Making one takes longer than drawing in it."""
        trace.setXLink(None);self.trace_layout.removeWidget(trace);trace.hide()
        # One whose menu was opened may have settings of its own, so it goes.
        if len(self.spare_plots)>=64 or trace.getViewBox().menu is not None:trace.close();trace.deleteLater();return
        if hasattr(trace,'spike_overlay'):trace.spike_overlay.clear()
        trace.clear();trace.recording_pieces=None;trace.height_key=None;self.spare_plots.append(trace)
    def type_shown(self,path):
        box=self.type_boxes.get(Path(path).suffix.lower());return box is None or box.isChecked()
    def scan(self):
        if not self.save_neuron_note() or not self.leave_sort():return
        imported=library_paths.active_workspace()!=library_paths.WORKSPACE
        self.setWindowTitle('Viz — '+('Imported markings · '+library_paths.active_workspace().name if imported else 'Read-only recordings'))
        self.pages['spans'].close_dialog()
        self.catalog_loaded=False;self.sort_progress={}
        self.sort_total.setText('Finding patients…')
        if not self.clear():return
        self.catalog={};self.patient=None;self.tree.clear()
        if self.flags:self.flags.close()
        self.flags=RecordingFlags(self.root)
        self.trace_cache.clear()
        try:
            cache_root=library_paths.cache_dir(self.root) if library_paths.is_library(self.root) else None
            self.source_cache=reader.SourceCache(cache_root/'reader-cache.sqlite3',lazy=True) if cache_root else None
            self.wave_cache=reader.WaveformCache(cache_root/'waveforms') if cache_root else None
            self.quality_store=channel_quality.Store(cache_root/'channel-quality.sqlite3',self.root) if cache_root else None
        except (OSError, sqlite3.Error):
            self.source_cache=None;self.wave_cache=None;self.quality_store=None
        def find():
            if library_paths.is_library(self.root):
                groups={p.name:reader.raw_files(p) for p in self.root.iterdir() if library_paths.is_patient(p)}
            else:groups={self.root.name:reader.raw_files(self.root)}
            return {name:files for name,files in groups.items() if files}
        def found(catalog):
            self.targets=patient_targets.build(self.root,catalog);self.set_hemispheres(hemispheres.build(self.root,catalog))
            self.list_patients(catalog)
        self.submit('library',find,found)
    def set_hemispheres(self,patients):
        self.hemispheres=patients
        self.hemisphere_files={path:entry for patient in patients.values() for path,entry in patient['files'].items()}
    def recording_hemisphere(self,view):
        return hemispheres.record(self.hemispheres,self.patient,self.root,view.sources[0].path)
    def short_label(self,view):
        """The recording's name without the patient ID that the list already shows above it."""
        name=view.label;prefix=f'{self.patient}_'
        return name[len(prefix):] if self.patient and name.startswith(prefix) else name
    def recording_text(self,view):
        mark=hemispheres.mark(self.recording_hemisphere(view))
        return (f'{mark} · ' if mark else '')+view.label
    def show_hemisphere(self,view):
        entry=self.recording_hemisphere(view);sorted_now=self.spike_results.get(self.active_spike_channel)
        about=[self.targets.get(self.patient,{}).get('label','Unknown'),hemispheres.text(entry) if entry else '',
               '/'.join(sorted({s.path.suffix[1:].upper() for s in view.sources})),f'{view.duration:.1f} s']
        if sorted_now is not None:
            channel=next(c for c in self.selected_channels if c.key==self.active_spike_channel)
            try:review=UnitAcceptanceStore(self.flags).load(view,channel)
            except (OSError,sqlite3.Error,ValueError,TypeError):review=None
            about.append(f'{channel.name}: {len(sorted_now.spike_times):,} spikes, '+(review.decision.replace('_',' ') if review else 'needs review'))
        self.subtitle.setText(' · '.join(text for text in about if text))
        self.subtitle.setToolTip(hemispheres.tooltip(entry) if entry else '')
    def patient_label(self,name):
        kinds='/'.join(s[1:].upper() for s in sorted({p.suffix.lower() for p in self.catalog.get(name,[])}))
        return f"{name} ({self.targets.get(name,{}).get('label','Unknown')})"+(f' · {kinds}' if kinds else '')
    def label_patient(self,item,name):
        available=self.available_sources(name)
        count=sum(bool(entry['sources']) and entry['sources']<=available for entry in self.sort_progress.values())
        item.setText(0,self.patient_label(name)+(f' · {count} sorted' if count else ''))
        tooltip=patient_targets.tooltip(self.targets.get(name,{}))
        sides=Counter(entry.get('side') or 'unknown' for entry in self.hemispheres.get(name,{}).get('files',{}).values())
        if sides:tooltip+='\n\nRecorded hemisphere: '+', '.join(f'{sides[s]} {s.lower()}' for s in ('Left','Right','unknown') if sides[s])+' recordings.'
        if count:tooltip+=f'\n\n{count} spike-sorted recording'+('s' if count!=1 else '')+' in the current filters.'
        item.setToolTip(0,tooltip);self.color_sorted_item(item,count>0)
    def color_sorted_item(self,item,sorted):
        item.setIcon(0,self.sorted_icon if sorted else QIcon())
    def label_recording(self,item,view):
        entry=self.sort_progress.get(self.flags.identity(view)[0]);count=len(entry['channels']) if entry else 0
        side=self.recording_hemisphere(view)
        item.setData(0,Qt.UserRole+1,self.recording_text(view));mark=hemispheres.mark(side)
        item.setText(0,(f'{mark} · ' if mark else '')+self.short_label(view));self.color_sorted_item(item,count>0)
        tooltip='\n'.join(str(s.path) for s in view.sources)
        if side:tooltip+='\n\n'+hemispheres.tooltip(side)
        if count:tooltip+=f'\n\nSpike sorted · {count} channel'+('s' if count!=1 else '')+' saved'
        item.setToolTip(0,tooltip)
    def load_sort_progress(self):
        try:
            self.sort_progress=SpikeSortStore(self.flags).progress(self.views)
            self.progress_revision=self.database_revision()
            self.update_sort_total()
        except (OSError,sqlite3.Error,ValueError,TypeError) as error:
            self.sort_total.setText(f'{len(self.listed_patients()):,} patients · neuron total unavailable')
            self.sort_progress={};self.note.setText(f'Could not read spike-sorting progress: {error}')
    def listed_patients(self):
        return [name for name in self.catalog if self.patient_files(name)]
    def update_sort_total(self):
        listed=self.listed_patients();available=set().union(*map(self.available_sources,listed))
        entries=[entry for entry in self.sort_progress.values() if entry['sources'] and entry['sources']<=available]
        patients=len(listed);neurons=sum(len(entry['channels']) for entry in entries)
        self.sort_total.setText(f'{patients:,} patient'+('s' if patients!=1 else '')+f' · {neurons:,} sorted neuron'+('s' if neurons!=1 else ''))
        sides=Counter()
        for entry in entries:
            found={(self.hemisphere_files.get(source) or {}).get('side') for source in entry['sources']}
            sides[found.pop() if len(found)==1 and None not in found else 'Unknown']+=len(entry['channels'])
        self.sort_total.setToolTip(self.sort_total_help+(f"\n\nSorted neurons by hemisphere: {sides['Left']:,} left, {sides['Right']:,} right, {sides['Unknown']:,} unknown." if neurons else ''))
    def refresh_sort_progress(self):
        if not self.flags:return
        self.load_sort_progress()
        for i in range(self.tree.topLevelItemCount()):
            parent=self.tree.topLevelItem(i);data=parent.data(0,Qt.UserRole)
            if not data or data[0]!='patient':continue
            self.label_patient(parent,data[1])
            if data[1]!=self.patient:continue
            for j in range(parent.childCount()):
                item=parent.child(j);child=item.data(0,Qt.UserRole)
                if child and child[0]=='view' and child[1]<len(self.views):self.label_recording(item,self.views[child[1]])
    def recording_filter_active(self):
        return self.only_good.isChecked() or self.only_bad.isChecked() or self.show_movement.isChecked()
    def recording_filter_changed(self,source,checked):
        if checked:
            for other in (self.only_good,self.only_bad,self.show_movement):
                if other is not source:
                    other.blockSignals(True);other.setChecked(False);other.blockSignals(False)
        self.show_all.setChecked(not self.recording_filter_active())
        self.format_changed()
    def clear_recording_filter(self):
        self.show_all.setChecked(True)
        active=next((button for button in (self.only_good,self.only_bad,self.show_movement) if button.isChecked()),None)
        if active is not None:active.setChecked(False)
    def filters(self):return [button.isChecked() for button in (self.only_good,self.only_bad,self.show_movement,*self.type_boxes.values())]
    def refresh_filtered_list(self):
        """Apply saved changes to a filtered list. Stay on this recording, or on the one that takes its place."""
        if not self.catalog or not self.recording_filter_active() or self.flags is None:return
        if self.sort_dialog is not None and self.sort_dialog.has_unsaved():return
        shown=set(self.filtered_records);self.load_recording_filter(self.catalog)
        if set(self.filtered_records)==shown:return
        patient=self.patient;resume=(self.flags.identity(self.view)[0],self.recording_row()) if self.view is not None else None
        self.list_patients(self.catalog)
        if patient and self.patient_files(patient):self.resume_at=resume;self.open_patient(patient)
    def patient_files(self,name):
        if self.recording_filter_active():return self.filtered_files.get(name,[])
        return [p for p in self.catalog[name] if self.type_shown(p)]
    def index_catalog_sources(self,catalog):
        self.catalog_sources={}
        prefix=str(self.flags.root).rstrip('/')+'/'
        for name,paths in catalog.items():
            available={}
            for path in paths:
                text=str(path)
                relative=text[len(prefix):] if text.startswith(prefix) else str(path.resolve().relative_to(self.flags.root))
                available[relative]=path
            self.catalog_sources[name]=available
    def available_sources(self,name):
        sources=self.catalog_sources.get(name,{})
        if self.recording_filter_active():
            wanted=set(self.filtered_files.get(name,[]))
            return {relative for relative,path in sources.items() if path in wanted}
        return {relative for relative,path in sources.items()
                if self.type_shown(path)}
    def load_recording_filter(self,catalog):
        self.filtered_records={};self.filtered_files={}
        if not self.recording_filter_active():return
        try:
            if self.show_movement.isChecked():
                self.filtered_records=self.flags.movement_recordings()
            else:
                good=self.flags.good_recordings()
                self.filtered_records=good
                if self.only_bad.isChecked():
                    self.filtered_records={}
                    for paths in catalog.values():
                        for path in paths:
                            key,sources=self.flags.paths_identity([path])
                            if key not in good:self.filtered_records[key]=frozenset(json.loads(sources))
            for name in catalog:
                available={relative:path for relative,path in self.catalog_sources[name].items()
                           if self.type_shown(path)}
                wanted=set()
                for sources in self.filtered_records.values():
                    if sources and sources<=available.keys():wanted.update(sources)
                if wanted:self.filtered_files[name]=[path for relative,path in available.items() if relative in wanted]
        except (OSError,sqlite3.Error,ValueError,TypeError) as error:
            for box in (self.only_good,self.only_bad,self.show_movement):
                box.blockSignals(True);box.setChecked(False);box.blockSignals(False)
            self.show_all.setChecked(True);self.filters_applied=self.filters()
            in_window.warn(self,'Cannot filter recordings',f'Could not read {self.flags.path}:\n{error}')
    def format_changed(self,*_):
        if self.catalog and (not self.save_neuron_note() or not self.leave_sort()):
            for button,checked in zip((self.only_good,self.only_bad,self.show_movement,*self.type_boxes.values()),self.filters_applied):
                button.blockSignals(True);button.setChecked(checked);button.blockSignals(False)
            self.show_all.setChecked(not self.recording_filter_active());return
        self.filters_applied=self.filters()
        if self.catalog:
            self.list_patients(self.catalog,refresh_progress=self.database_revision()!=self.progress_revision)
    def database_revision(self):
        connection=self.flags.connection if self.flags else None
        if connection is None:return None
        return connection.total_changes,connection.execute('PRAGMA data_version').fetchone()[0]
    def list_patients(self,catalog,refresh_progress=True):
        if not self.save_neuron_note():return
        if catalog is not self.catalog or not self.catalog_sources:
            self.index_catalog_sources(catalog)
        self.load_recording_filter(catalog)
        self.revisions['library']=self.revisions.get('library',0)+1
        if not self.clear():return
        self.pages['clinical'].close_dialog()
        self.patient=None;self.views=[];self.issues=[];self.title.setText('Choose a patient');self.subtitle.clear();self.subtitle.setToolTip('')
        self.catalog=catalog
        if refresh_progress:self.load_sort_progress()
        else:self.update_sort_total()
        self.tree.blockSignals(True);self.tree.clear()
        for name in sorted(catalog,key=reader.natural):
            if not self.patient_files(name):continue
            item=QTreeWidgetItem(self.tree);item.setData(0,Qt.UserRole,('patient',name));self.label_patient(item,name);QTreeWidgetItem(item,[''])
        self.tree.blockSignals(False);self.filter()
        if not self.tree.topLevelItemCount():
            kind='movement' if self.show_movement.isChecked() else 'good' if self.only_good.isChecked() else 'bad'
            self.note.setText(f'No {kind} recordings match these filters.' if self.recording_filter_active() else 'No recordings match the ticked file types.')
        self.catalog_loaded=True;self.update_header();self.schedule_fill()
    def expanded(self,item):
        data=item.data(0,Qt.UserRole)
        if data and data[0]=='patient' and data[1]!=self.patient:self.open_patient(data[1])
    def choose(self,item,previous=None):
        if item is None:return
        data=item.data(0,Qt.UserRole)
        if not data:return
        if data[0]=='patient' and data[1]!=self.patient:self.open_patient(data[1])
        elif data[0]=='view':self.select_view(self.views[data[1]])
    def open_patient(self,name):
        if not self.clear():return
        if self.crop_dialog and self.crop_dialog.patient!=name:self.pages['spans'].close_dialog()
        self.patient=name;self.title.setText(self.patient_label(name));self.subtitle.setText('Loading original recordings…');self.subtitle.setToolTip('');self.views=[]
        self.tree.blockSignals(True)
        for i in range(self.tree.topLevelItemCount()):
            item=self.tree.topLevelItem(i);matches=item.data(0,Qt.UserRole)==('patient',name);item.takeChildren();QTreeWidgetItem(item,['Loading…' if matches else '']);item.setExpanded(matches)
        self.tree.blockSignals(False)
        files=self.patient_files(name);cache=self.source_cache
        self.submit('library',lambda:reader.recordings(files,cache),self.list_views)
    def list_views(self,result):
        self.views,self.issues=result
        if self.recording_filter_active():self.views=[view for view in self.views if self.flags.identity(view)[0] in self.filtered_records]
        self.load_sort_progress()
        self.tree.blockSignals(True)
        parent=next((self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount()) if self.tree.topLevelItem(i).data(0,Qt.UserRole)==('patient',self.patient)),None)
        if parent is None:self.tree.blockSignals(False);return
        parent.takeChildren();first=None
        for i,v in enumerate(self.views):
            item=QTreeWidgetItem(parent);item.setData(0,Qt.UserRole,('view',i));self.label_recording(item,v);first=first or item
        self.label_patient(parent,self.patient)
        self.tree.blockSignals(False);self.filter()
        resume,self.resume_at=self.resume_at,None
        if first and resume:
            identity,row=resume;rows=[parent.child(i) for i in range(parent.childCount())]
            first=next((item for item,view in zip(rows,self.views) if self.flags.identity(view)[0]==identity),rows[min(row or 0,len(rows)-1)])
        if first:self.tree.setCurrentItem(first)
        else:self.subtitle.setText('No recordings found.');self.update_header();self.schedule_fill()
    def select_view(self,view):
        self.ensure_plots()
        if not self.clear():return
        name=Path(view.label).stem;self.view=view;self.title.setText(name if name.startswith(self.patient) else f'{self.patient} · {name}');self.show_hemisphere(view)
        try:self.channel_roles=ChannelRoleStore(self.flags).load(view)
        except (OSError,sqlite3.Error,ValueError,TypeError) as error:
            in_window.warn(self,'Cannot load channel labels',str(error));self.channel_roles={}
        try:self.crop_span=CropStore(self.flags).effective_crop(view)
        except (OSError,sqlite3.Error,ValueError,TypeError):self.crop_span=None
        self.load_neuron_note()
        self.restore_good()
        self.span_editor.bind(self.flags,view)
        saved=None
        try:
            saved=self.flags.patient_visible_channels(view)
            self.auto_channels=self.flags.automatic_channels(view)
        except (OSError,sqlite3.Error,ValueError,TypeError) as error:
            self.auto_channels=False
            in_window.warn(self,'Cannot load channel selection',f'Could not read {self.flags.path}:\n{error}')
        self.channel_preferences=saved
        self.quality_pending=self.auto_channels
        self.channel_quality=self.quality_cache.get(self.quality_signature(view),{})
        self.available_channels=list(view.channels)
        self.selected_channels=[c for c in view.channels if saved is None or self.flags.channel_selector(c.key) in saved]
        if not self.auto_channels and saved is not None and saved-{self.flags.channel_selector(c.key) for c in view.channels}:self.pending_channel_selection=saved
        self.load_labels();self.update_channel_menu();self.update_header();self.schedule_fill()
        if self.auto_channels:
            self.trace.setXRange(0,max(view.duration,1e-9),padding=0)
            self.note.setText('Choosing channels…');self.load_available_channels()
        elif self.pending_channel_selection is not None:self.load_available_channels()
        else:self.rebuild_traces(reset=True)
    def update_channel_menu(self):
        selected={c.key for c in self.selected_channels};self.channel_menu.clear()
        labels={}
        for channel in self.available_channels:
            label=f'{channel.name} · {channel.fs/1000:g} kHz'
            labels[label]=labels.get(label,0)+1
        for channel in self.available_channels:
            label=f'{channel.name} · {channel.fs/1000:g} kHz'
            if labels[label]>1:label+=f' · channel {channel.key[1]} · gain {channel.key[4]:g} · amp {channel.key[3]:g}'
            quality=self.channel_quality.get(channel.key)
            tooltip=label
            if quality:
                tooltip+='\n'+quality.detail
                label+=' · '+quality.label
            votes=self.channel_votes.get(self.patient,{}).get(self.flags.channel_selector(channel.key))
            if votes:tooltip+=f'\nOne-off choice: looked neural in {votes[0]}/{votes[1]} sampled recordings of this patient.'
            self.channel_menu.add_channel(label,channel.key,channel.key in selected,tooltip,theme.QUALITY_TEXT.get(quality.verdict) if quality else None)
        if self.labels_pending:self.channel_menu.add_note('Checking channels…')
        elif self.label_error:self.channel_menu.add_note('Channel check failed. Reopen the recording.',self.label_error)
        if self.quality_pending:self.channel_menu.add_note('Choosing channels…')
        elif self.channels_complete and self.channel_error:self.channel_menu.add_note('Check failed. Reopen to retry.',self.channel_error)
        if not self.channels_complete:
            self.channel_menu.add_note('Other channels load when opened')
        elif not self.available_channels:
            self.channel_menu.add_note('No continuous signals in this recording')
        self.channel_menu.fit_list()
    def load_available_channels(self):
        if not self.view:return
        if self.channels_complete:
            if self.auto_channels and self.channel_error:self.check_channel_quality()
            return
        self.channel_error=''
        resolved={c.key:c for c in self.selected_channels}
        self.available_channels=[resolved.get(c.key,c) for c in reader.channel_options(self.view)]
        restoring=self.pending_channel_selection is not None
        if restoring:
            self.selected_channels=[c for c in self.available_channels if self.flags.channel_selector(c.key) in self.pending_channel_selection]
            self.pending_channel_selection=None
        self.channels_complete=True;self.update_channel_menu();self.update_spectra()
        if restoring:self.rebuild_traces(reset=True)
        if self.auto_channels:self.check_channel_quality()
    @staticmethod
    def quality_signature(view):
        return tuple((str(s.path),s.size,s.mtime_ns,s.ctime_ns) for s in view.sources)
    def load_labels(self):
        view=self.view;cache=self.source_cache;store=self.quality_store;signature=self.quality_signature(view)
        self.labels_pending=True;self.label_error=''
        revision=self.revisions.get('labels',0)+1
        def loaded(result):
            self.labels_pending=False
            self.quality_cache[signature]={**self.quality_cache.get(signature,{}),**result};self.quality_cache.move_to_end(signature)
            while len(self.quality_cache)>256:self.quality_cache.popitem(last=False)
            if self.view is not view:return
            self.channel_quality=self.quality_cache[signature];self.update_channel_menu();self.update_spectra()
        self.submit('labels',lambda:channel_quality.label(view,cache,lambda:revision!=self.revisions.get('labels'),store),loaded,self.quality_pool)
    def open_spectra(self):self.show_tab('spectra')
    def open_clinical(self):self.show_tab('clinical')
    def open_crop_data(self):self.show_tab('spans')
    def open_spike_sorting(self):self.show_tab('sort')
    def open_features(self):self.show_tab('features')
    def load_spectra(self):
        self.load_available_channels()
        if self.spectrum_dialog is not None:return
        from spectrum_ui import SpectrumDialog
        dialog=SpectrumDialog(self);self.spectrum_dialog=dialog
        dialog.requestNotched.connect(self.prepare_notched_spectra)
        dialog.saveLabels.connect(self.save_channel_labels)
        def finished(_):
            self.revisions['notch']=self.revisions.get('notch',0)+1
            if self.spectrum_dialog is dialog:self.spectrum_dialog=None
            dialog.deleteLater()
        dialog.finished.connect(finished)
        self.update_spectra();self.pages['spectra'].mount(dialog)
    def save_channel_labels(self,assignments):
        if self.view is None or not is_plx(self.view):return
        try:ChannelRoleStore(self.flags).save(self.view,assignments)
        except (OSError,sqlite3.Error,ValueError,TypeError) as error:
            in_window.warn(self.spectrum_dialog or self,'Channel labels not saved',str(error));return
        self.channel_roles=dict(assignments)
        self.update_spectra();self.refresh_spike_sorts();self.apply_crop_view()
        if self.crop_dialog is not None and self.crop_dialog.view is not None:
            self.crop_dialog.select_recording(self.crop_dialog.recordings.currentRow())
    def load_clinical(self):
        from clinical_data import ClinicalDialog
        if self.clinical_dialog is not None:self.clinical_dialog.show_patient(self.patient);return
        dialog=ClinicalDialog(self);self.clinical_dialog=dialog;dialog.show_patient(self.patient)
        def finished(_):
            if self.clinical_dialog is dialog:self.clinical_dialog=None
            dialog.deleteLater()
        dialog.finished.connect(finished);self.pages['clinical'].mount(dialog)
    def load_spans(self):
        if self.crop_dialog:
            active=self.flags.identity(self.view)[0]
            index=next((i for i,view in enumerate(self.crop_dialog.views)
                        if self.flags.identity(view)[0]==active),-1)
            if index>=0 and index!=self.crop_dialog.recordings.currentRow():
                self.crop_dialog.recordings.setCurrentRow(index)
            return
        from crop_ui import CropDialog
        try:views,_=reader.recordings(self.catalog[self.patient],self.source_cache)
        except (OSError,sqlite3.Error,ValueError,TypeError) as error:return (f'Cannot open the EMG spans: {error}',)
        dialog=CropDialog(self,views);self.crop_dialog=dialog
        def finished(_):
            dialog.emg_revision+=1;dialog.release_spectra()
            self.revisions['crop_emg']=self.revisions.get('crop_emg',0)+1
            if self.crop_dialog is dialog:self.crop_dialog=None
            dialog.deleteLater()
            QTimer.singleShot(0,self.refresh_filtered_list)
        dialog.finished.connect(finished);self.pages['spans'].mount(dialog)
    def show_crop_recording(self,view):
        identity=self.flags.identity(view)[0]
        if self.view is None or self.flags.identity(self.view)[0]!=identity:self.select_view(view)
        if self.view is None or self.flags.identity(self.view)[0]!=identity:return False
        self.select_current_item();self.update_header()
        return True
    def span_range_changed(self):
        self.apply_crop_view()
        if (self.view is not None and self.crop_dialog is not None and self.crop_dialog.view is not None
                and self.flags.identity(self.crop_dialog.view)[0]==self.flags.identity(self.view)[0]):
            self.crop_dialog.select_recording(self.crop_dialog.recordings.currentRow())
    def apply_crop_view(self,force=False):
        if self.view is None:return
        try:span=CropStore(self.flags).effective_crop(self.view)
        except (OSError,sqlite3.Error,ValueError,TypeError) as error:
            in_window.warn(self,'Cannot load crop',str(error));return
        if self.span_editor.view is self.view and not self.span_editor.locked:span=None
        if span==self.crop_span:
            if force:self.reset_view()
            return
        self.crop_span=span
        self.close_enlarged()
        self.reset_view()
    def update_spectra(self):
        if self.spectrum_dialog is None or not self.view:return
        self.spectrum_dialog.set_recording(f'{self.patient_label(self.patient)} · {self.recording_text(self.view)}',
            self.available_channels or list(self.view.channels),self.channel_quality,{c.key for c in self.selected_channels},
            self.labels_pending,self.quality_signature(self.view),self.channel_roles,is_plx(self.view))
    def prepare_notched_spectra(self,keys):
        dialog=self.spectrum_dialog;view=self.view
        if dialog is None or view is None:return
        channels={c.key:c for c in self.available_channels or view.channels}
        selected=[channels[key] for key in keys if key in channels]
        cache=self.source_cache
        revision=self.revisions.get('notch',0)+1
        def calculate():
            results,errors={},{}
            for channel in selected:
                if revision!=self.revisions.get('notch'):raise InterruptedError('Spectrum selection changed')
                try:results[channel.key]=channel_quality.notched_spectrum(channel,cache,
                    lambda:revision!=self.revisions.get('notch'))
                except (OSError,ValueError,TypeError,KeyError) as error:errors[channel.key]=str(error)
            return results,errors
        def complete(result):
            if self.view is view and self.spectrum_dialog is dialog:dialog.set_notched(*result)
        self.submit('notch',calculate,complete)
    def check_channel_quality(self):
        view=self.view;views=list(self.views) or [view];cache=self.source_cache;store=self.quality_store;saved=self.channel_preferences;patient=self.patient
        self.quality_pending=True;self.ready=False;self.channel_error='';self.update_channel_menu()
        def loaded(choice):
            self.quality_pending=False
            for screened,result in choice.screened:
                signature=self.quality_signature(screened)
                self.quality_cache[signature]={**self.quality_cache.get(signature,{}),**result};self.quality_cache.move_to_end(signature)
            while len(self.quality_cache)>256:self.quality_cache.popitem(last=False)
            self.channel_quality=self.quality_cache.get(self.quality_signature(view),{});self.channel_votes[patient]=choice.votes
            self.update_spectra()
            if not self.auto_channels:return
            self.selected_channels=[c for c in self.available_channels if self.flags.channel_selector(c.key) in choice.selectors]
            self.update_channel_menu();self.rebuild_traces()
            try:self.flags.set_patient_visible_channels(view,choice.selectors)
            except (OSError,sqlite3.Error,ValueError,TypeError) as error:
                self.note.setText(f'Automatic channel choice not saved: {error}');return
            self.channel_preferences=set(choice.selectors);self.auto_channels=False
        revision=self.revisions.get('quality',0)+1
        self.submit('quality',lambda:channel_quality.choose(views,view,saved,self.flags.channel_selector,cache,lambda:revision!=self.revisions.get('quality'),store),loaded,self.quality_pool)
    def toggle_channel(self,key,checked):
        if not self.view:return
        selected=set(self.channel_preferences) if self.channel_preferences is not None and not self.auto_channels else {self.flags.channel_selector(c.key) for c in self.selected_channels}
        if self.auto_channels and self.channel_preferences is not None:
            selected.update(self.channel_preferences-{self.flags.channel_selector(c.key) for c in self.available_channels})
        selector=self.flags.channel_selector(key)
        if checked:selected.add(selector)
        else:selected.discard(selector)
        try:self.flags.set_patient_visible_channels(self.view,selected)
        except (OSError,sqlite3.Error,ValueError,TypeError) as error:
            self.update_channel_menu()
            in_window.warn(self,'Channel selection not saved',f'Could not save to {self.flags.path}:\n{error}');return
        self.channel_preferences=selected
        was_pending=self.quality_pending
        self.auto_channels=False;self.quality_pending=False;self.revisions['quality']=self.revisions.get('quality',0)+1
        if self.pending_channel_selection is not None:self.pending_channel_selection=selected
        self.selected_channels=[c for c in self.available_channels if self.flags.channel_selector(c.key) in selected]
        if was_pending:self.update_channel_menu()
        else:
            self.channel_menu.list.blockSignals(True)
            keys={c.key for c in self.selected_channels}
            for i in range(self.channel_menu.list.count()):
                item=self.channel_menu.list.item(i)
                if item.flags() & Qt.ItemIsUserCheckable:item.setCheckState(Qt.Checked if item.data(Qt.UserRole) in keys else Qt.Unchecked)
            self.channel_menu.list.blockSignals(False)
        self.rebuild_traces()
    def rebuild_traces(self,reset=False):
        self.ensure_plots()
        self.trace_timer.stop()
        self.span_editor.set_plots([])
        x_range=self.trace.getViewBox().viewRange()[0]
        self.revisions['trace']=self.revisions.get('trace',0)+1;self.ready=False;self.error=''
        self.sort_ready=self.features_ready=False;self.cancel_features()
        self.plots_layout.setStretchFactor(self.trace_layout,max(1,len(self.selected_channels)))
        self.trace_layout.setSpacing(12)
        if reset:self.trace_area.verticalScrollBar().setValue(0)
        if reset:self.trace.setXRange(0,max(self.view.duration,1e-9),padding=0)
        if not self.selected_channels:
            self.clear_traces();self.depth.clear();self.depth.hide()
            self.trace.setMinimumHeight(0);self.trace.setMaximumHeight(16777215)
            self.loaded=[];self.loaded_by_channel={};self.ready=self.pending_channel_selection is None and not self.quality_pending
            self.span_editor.set_plots(self.traces)
            self.refresh_spike_sorts()
            self.note.setText(self.view.sources[0].issue or ('No channels chosen. Open Channels.'));return
        previous=dict(zip(self.plot_keys,self.traces));blank=self.trace if not self.plot_keys else None
        traces=[];created=[]
        self.plots_layout.setEnabled(False)  # Showing one plot would lay out all of those before it again.
        for i,channel in enumerate(self.selected_channels):
            trace=previous.pop(channel.key,None)
            if trace is None:
                trace=blank or (self.spare_plots.pop() if self.spare_plots else self.plot());blank=None;created.append(trace)
                trace.setLabel('bottom','Recorded time (s)')
            traces.append(trace);self.trace_layout.insertWidget(i,trace,1);trace.show();trace.height_key=channel.name
            trace.setTitle(f'{channel.name} · {channel.fs/1000:g} kHz',color=theme.TEXT,size='12px')
            set_voltage_axis(trace,channel)
        for trace in traces:trace.setXLink(None)
        self.depth.setXLink(None);self.trace=traces[0];self.traces=traces
        self.plot_keys=[c.key for c in self.selected_channels]
        for trace,channel in zip(self.traces,self.selected_channels):trace.spike_channel_key=channel.key
        for trace in previous.values():self.put_away(trace)
        for trace in traces[1:]:trace.setXLink(self.trace)
        self.depth.setXLink(self.trace)
        self.update_depth()
        self.plots_layout.setEnabled(True);self.plots_layout.activate()
        if reset:self.reset_view()
        else:self.trace.setXRange(*x_range,padding=0)
        for trace in created:trace.enableAutoRange(axis='y');trace.getViewBox().setAutoVisible(y=True)
        self.span_editor.set_plots(self.traces);signature=self.quality_signature(self.view)
        waiting=[c for c in self.selected_channels if c.pending and (signature,c.key) not in self.trace_cache]
        if waiting and not self.decoded(waiting):
            self.note.setText(self.trace_loading_message(self.selected_channels));self.trace_timer.start()
        else:self.load_trace()
    def update_depth(self):
        self.depth.clear();x,y=[],[]
        intervals=sorted({(p.start,p.end,p.depth) for c in self.selected_channels for p in c.parts if p.depth is not None})
        for start,end,depth in intervals:x.extend([start,end,np.nan]);y.extend([depth,depth,np.nan])
        self.depth.setVisible(bool(x))
        if x:self.depth.plot(x,y,connect='finite',pen=pg.mkPen(theme.AMBER,width=2));self.depth.enableAutoRange(axis='y')
        # The traces share one time axis, so only the last plot names it.
        for trace in self.traces:trace.showAxis('bottom');trace.getAxis('bottom').showLabel(trace is self.traces[-1] and not x)
        self.size_trace_panels()
    def restore_good(self):
        self.lock_rating()
        try:
            self.good_saved=self.flags.is_good(self.view)
        except (OSError,sqlite3.Error,ValueError) as error:
            in_window.warn(self,'Cannot load recording flag',f'Could not read {self.flags.path}:\n{error}');return
        self.good_recording.blockSignals(True);self.good_recording.setChecked(self.good_saved);self.good_recording.blockSignals(False)
        self.sync_crop_good_recording()
    def sync_crop_good_recording(self):
        if self.crop_dialog is not None and self.view is not None:
            self.crop_dialog.sync_good_recording(self.view,self.good_saved)
    def lock_rating(self):
        self.rating_unlocked=False;self.good_recording.setEnabled(self.reviewing_spans());self.rating_lock.setText('Unlock')
    def toggle_rating_lock(self):
        if self.view is None:return
        if self.rating_unlocked:self.lock_rating()
        else:
            self.rating_unlocked=True;self.good_recording.setEnabled(True);self.rating_lock.setText('Lock')
    def mark_good(self,good):
        if self.view is None:return
        if self.reviewing_spans():self.crop_dialog.mark_good_recording(good);return
        if not self.rating_unlocked:
            self.good_recording.blockSignals(True);self.good_recording.setChecked(self.good_saved);self.good_recording.blockSignals(False)
            return
        try:self.flags.set_good(self.view,self.patient,good)
        except (OSError,sqlite3.Error,ValueError) as error:
            self.good_recording.blockSignals(True);self.good_recording.setChecked(self.good_saved);self.good_recording.blockSignals(False)
            self.lock_rating()
            in_window.warn(self,'Recording flag not saved',f'Could not save to {self.flags.path}:\n{error}');return
        self.good_saved=good;self.lock_rating();self.sync_crop_good_recording()
        self.refresh_filtered_list()
    def reset_view(self):
        if self.view and self.selected_channels:
            start=self.crop_span.start if self.crop_span else 0.
            end=self.crop_span.end if self.crop_span else max(self.view.duration,1/min(c.fs for c in self.selected_channels))
            self.trace.setXRange(start,end,padding=0)
            from plot_view import fit_height
            for trace in self.traces:fit_height(trace);trace.getViewBox().setAutoVisible(y=True)
            fit_height(self.depth)
    def decoded(self,channels):
        """Whether an earlier visit left the waveforms on disk, so that they open at once."""
        parts=[(p.source,p.channel_id) for c in channels for p in c.parts]
        parts.extend((s,c.key[1]) for c in channels for s,_ in c.pending)
        return bool(self.wave_cache and parts and all(self.wave_cache.contains(s,ch) for s,ch in parts))
    def trace_loading_message(self,channels):
        return 'Opening cached traces…' if self.decoded(channels) else 'Preparing traces…'
    def load_trace(self):
        if not self.view or not self.selected_channels:return
        channels=list(self.selected_channels);duration=self.view.duration
        try:
            key=self.quality_signature(self.view)
            for source in self.view.sources:
                stat=source.path.stat()
                if not reader.same_file((stat.st_size,stat.st_mtime_ns),(source.size,source.mtime_ns)):
                    raise ValueError('Recording changed on disk; refresh the patient')
        except (OSError,ValueError) as error:
            self.error=str(error);self.note.setText(self.error);return
        keys=[(key,c.key) for c in channels]
        cached={}
        for channel,cache_key in zip(channels,keys):
            if channel.key in self.loaded_by_channel:cached[cache_key]=self.loaded_by_channel[channel.key]
            elif cache_key in self.trace_cache:
                self.trace_cache.move_to_end(cache_key);cached[cache_key]=self.trace_cache[cache_key]
        for trace,cache_key in zip(self.traces,keys):
            if cache_key in cached:self.draw_trace(trace,cached[cache_key])
        def loaded(pieces):
            resolved={c.key:reader.Channel(c.name,c.fs,[p['part'] for p in data],identity=c.key) for c,data in zip(channels,pieces)}
            self.selected_channels=[resolved[c.key] for c in channels]
            self.available_channels=[resolved.get(c.key,c) for c in self.available_channels]
            self.update_depth()
            self.loaded_by_channel={c.key:p for c,p in zip(channels,pieces)}
            self.draw(pieces)
            self.keep_traces(zip(keys,pieces))
        if len(cached)==len(channels):loaded([cached[k] for k in keys]);return
        self.note.setText(self.trace_loading_message([c for c,k in zip(channels,keys) if k not in cached]))
        wave_cache=self.wave_cache;source_cache=self.source_cache;revision=self.revisions.get('trace',0)+1
        def cancelled():return revision!=self.revisions.get('trace')
        def load():
            missing=[c for c,k in zip(channels,keys) if k not in cached]
            resolved=reader.resolve_channels(missing,source_cache,cancelled)
            fresh={}
            for channel in resolved:
                if cancelled():raise InterruptedError('Channel selection changed')
                fresh[channel.key]=reader.read_channel(channel,0.,duration,wave_cache)
            return [cached[k] if k in cached else fresh[c.key] for c,k in zip(channels,keys)]
        self.submit('trace',load,loaded)
    def keep_traces(self,loaded):
        for key,pieces in loaded:self.trace_cache[key]=pieces;self.trace_cache.move_to_end(key)
        # Channels recorded together share their times, which count once.
        while sum({id(a):a.nbytes for pieces in self.trace_cache.values() for p in pieces for a in (p['x'],p['y'])}.values())>1_000_000_000:
            self.trace_cache.popitem(last=False)
    def draw(self,channel_pieces):
        for trace,pieces in zip(self.traces,channel_pieces):self.draw_trace(trace,pieces)
        self.loaded=[p for pieces in channel_pieces for p in pieces];self.ready=self.pending_channel_selection is None and not self.quality_pending;self.note.setText('No samples in this recording.' if not self.loaded else ('Depth unavailable' if self.depth.isHidden() else ''))
        self.refresh_spike_sorts()
        if self.crop_span:self.reset_view()
    def draw_trace(self,trace,pieces):
        if getattr(trace,'recording_pieces',None) is pieces:return
        if not pieces:trace.setTitle(trace.getPlotItem().titleLabel.text+' · no recorded samples',color=theme.TEXT,size='12px')
        for item in list(trace.listDataItems()):trace.removeItem(item)
        trace.setClipToView(True);trace.setDownsampling(auto=True,mode='peak')
        from plot_view import draw_curve
        for p in pieces:draw_curve(trace,p['x'],p['y'],theme.ACCENT)
        trace.recording_pieces=pieces
    def spike_channels(self):
        if is_plx(self.view):
            return [c for c in self.selected_channels if c.fs>=reader.MIN_FS and role_for(c,self.channel_roles)=='Spike']
        return [c for c in self.selected_channels if c.fs>=reader.MIN_FS and reader.NEURAL.search(c.name) and not reader.EXCLUDE.search(c.name)]
    def open_recording_from_trace(self,plot):
        if plot not in self.traces or not self.ready:return False
        channel=self.selected_channels[self.traces.index(plot)]
        if channel.key in {c.key for c in self.spike_channels()}:return False
        self.open_recording_window(plot,channel)
        return True
    def open_recording_window(self,plot,channel):
        from recording_window import RecordingWindow
        if self.view is None or not self.ready:return
        pieces=self.loaded_by_channel.get(channel.key)
        if not pieces:return
        self.close_enlarged()
        window=RecordingWindow(self.view.label,channel,pieces,self.view.duration,plot,crop_span=self.crop_span)
        self.recording_windows[channel.key]=window;window.closed.connect(self.close_enlarged)
        self.trace_stack.addWidget(window);self.trace_stack.setCurrentWidget(window);window.plot.setFocus();self.update_resets()
    def close_enlarged(self):
        """Go back from an enlarged trace to all the traces."""
        self.trace_stack.setCurrentIndex(0)
        for window in self.recording_windows.values():self.trace_stack.removeWidget(window);window.hide();window.deleteLater()
        self.recording_windows.clear();self.update_resets()
    def select_spike_channel(self,plot):
        if plot in self.traces:self.set_spike_channel(getattr(plot,'spike_channel_key',None))
    def set_spike_channel(self,key):
        if key in {c.key for c in self.spike_channels()} and key!=self.active_spike_channel and self.leave_sort():
            self.active_spike_channel=key;self.cancel_spike_sorting();self.cancel_features();self.show_hemisphere(self.view)
        self.update_sort_button()
    def update_sort_button(self):
        channels=self.spike_channels()
        if self.active_spike_channel not in {c.key for c in channels}:self.active_spike_channel=channels[0].key if channels else None
        active=next((c for c in channels if c.key==self.active_spike_channel),None)
        self.sort_ready=bool(active and self.ready and self.span_editor.locked and self.span_editor.span and not self.span_editor.load_error)
        self.features_ready=self.sort_ready and self.active_spike_channel in self.spike_results
        for plot,channel in zip(self.traces,self.selected_channels):
            color=theme.ACCENT if channel.key==self.active_spike_channel else theme.TEXT
            plot.setTitle(f'{channel.name} · {channel.fs/1000:g} kHz',color=color,size='12px')
        self.schedule_fill()
    def refresh_spike_sorts(self):
        from spike_sort_ui import SpikeOverlay
        self.cancel_features();self.spike_results={};self.update_sort_button()
        for plot in self.traces:
            overlay=getattr(plot,'spike_overlay',None)
            if overlay:overlay.clear()
            plot.spike_sort_applied=False
        # The span can be unlocked only after an unsaved sort is discarded, so this closes a preview of the old span.
        if self.view and not self.span_editor.locked:self.cancel_spike_sorting()
        if not self.view or not self.ready or not self.span_editor.locked or self.span_editor.span is None:
            self.span_editor.refresh();return
        store=SpikeSortStore(self.flags)
        try:
            for plot,channel in zip(self.traces,self.selected_channels):
                saved=store.load(self.view,channel,self.span_editor.span)
                if saved is None:continue
                self.spike_results[channel.key]=saved
                if not hasattr(plot,'spike_overlay'):plot.spike_overlay=SpikeOverlay(plot)
                plot.spike_overlay.show(self.loaded_by_channel.get(channel.key,[]),saved.spike_times,channel.fs,saved.span)
        except (OSError,sqlite3.Error,ValueError,KeyError,TypeError) as error:
            message=f'Could not load saved spike sorting: {error}'
            if message!=self.spike_store_error:self.spike_store_error=message;self.note.setText(message)
        self.span_editor.refresh()
        self.update_sort_button();self.show_hemisphere(self.view)
    def load_features(self):
        from feature_ui import FeatureDialog
        if self.feature_dialog:return
        channel=next(c for c in self.spike_channels() if c.key==self.active_spike_channel)
        view=self.view;span=self.span_editor.span;pieces=self.loaded_by_channel[channel.key]
        store=FeatureStore(self.flags)
        try:
            token=store.token(view,channel,span)
            cached=store.load(view,channel,span,token)
            saved=SpikeSortStore(self.flags).load(view,channel,span,preview=[])
            if saved is None:raise ValueError('Apply spike sorting before calculating features.')
        except (OSError,sqlite3.Error,ValueError,TypeError,KeyError) as error:
            return (f'Cannot calculate features: {error}',)
        dialog=FeatureDialog(channel,span,self,pieces=pieces,saved_sort=saved);self.feature_dialog=dialog
        dialog.set_hemisphere(self.recording_hemisphere(view))
        def finished(_):
            self.revisions['features']=self.revisions.get('features',0)+1
            if self.feature_dialog is dialog:self.feature_dialog=None
            dialog.deleteLater()
        def complete(result):
            if self.feature_dialog is not dialog or self.view is not view or self.span_editor.span!=span:return
            result.update(recording=view.label,channel=channel.name,sort_token=token)
            try:store.save(view,channel,span,token,result)
            except (OSError,sqlite3.Error,ValueError,TypeError) as error:
                dialog.set_result(result,saved=False);dialog.failed(f'Calculated, but could not save: {error}');return
            dialog.set_result(result)
        dialog.finished.connect(finished);self.pages['features'].mount(dialog)
        if cached is not None:dialog.set_result(cached)
        else:
            revision=self.revisions.get('features',0)+1
            self.submit('features',lambda:calculate_features(pieces,channel.fs,span,saved,
                        lambda:revision!=self.revisions.get('features')),complete)
    def cancel_features(self):
        self.revisions['features']=self.revisions.get('features',0)+1
        if self.feature_dialog:self.feature_dialog.reject();self.feature_dialog=None
    def mark_sorted_good(self,view):
        if self.good_saved:return
        try:self.flags.set_good(view,self.patient,True)
        except (OSError,sqlite3.Error,ValueError,TypeError) as error:
            in_window.warn(self,'Could not mark recording good',str(error));return
        self.good_saved=True;self.good_recording.blockSignals(True);self.good_recording.setChecked(True);self.good_recording.blockSignals(False)
        self.sync_crop_good_recording()
    def load_sort(self):
        from spike_sort_ui import SortDialog
        if self.sort_dialog:
            if (self.sort_dialog.channel.key,self.sort_dialog.span)==(self.active_spike_channel,self.span_editor.span):return
            self.cancel_spike_sorting()
        channel=next(c for c in self.spike_channels() if c.key==self.active_spike_channel)
        view=self.view;span=self.span_editor.span;pieces=self.loaded_by_channel[channel.key]
        try:
            source_signature(view,self.flags,verify=True)
            saved=SpikeSortStore(self.flags).load(view,channel,span,preview=pieces)
            acceptance=UnitAcceptanceStore(self.flags)
            saved_revision=acceptance.sort_revision(view,channel) if saved is not None else None
            saved_review=acceptance.load(view,channel) if saved is not None else None
        except (OSError,sqlite3.Error,ValueError,TypeError) as error:
            return (f'Cannot sort spikes: {error}',)
        dialog=SortDialog(channel,span,self);self.sort_dialog=dialog;dialog.use_heights(self.tab_heights['sort'],self.update_resets)
        def run(filtering=False):
            revision=self.revisions.get('sort',0)+1;threshold_sd=dialog.threshold.value()
            self.submit('sort',lambda:sort_channel(pieces,channel.fs,span,lambda:revision!=self.revisions.get('sort'),filtering=filtering,threshold_sd=threshold_sd),dialog.set_result)
        def apply(result,selected,review):
            if self.view is not view or self.span_editor.span!=span or not self.span_editor.locked:
                dialog.failed('The recording or span changed. Sort again.');return
            try:
                validate_review(review,int(np.count_nonzero(result.labels==selected)))
                applied=SpikeSortStore(self.flags).save(view,channel,span,result,selected)
                UnitAcceptanceStore(self.flags).save(view,channel,applied,review)
            except (OSError,sqlite3.Error,ValueError,TypeError) as error:
                in_window.warn(dialog,'Spike sorting not saved',str(error));return
            if review.decision=='needs_review':self.mark_sorted_good(view)
            else:self.restore_good()
            self.refresh_spike_sorts();self.refresh_sort_progress();self.apply_crop_view();dialog.accept()
            QTimer.singleShot(0,self.refresh_filtered_list)
        def save_review(review):
            if self.view is not view or self.span_editor.span!=span or saved is None:return
            try:UnitAcceptanceStore(self.flags).save(view,channel,saved,review,expected_revision=saved_revision)
            except (OSError,sqlite3.Error,ValueError,TypeError) as error:
                in_window.warn(dialog,'Unit review not saved',str(error));return
            dialog.set_review(review)
            self.restore_good();self.refresh_sort_progress();self.show_hemisphere(view);dialog.accept()
            QTimer.singleShot(0,self.refresh_filtered_list)
        def clear():
            if self.sort_dialog is not dialog or self.view is not view:return
            try:SpikeSortStore(self.flags).clear(view,channel)
            except (OSError,sqlite3.Error,ValueError,TypeError) as error:
                in_window.warn(dialog,'Spike sorting not cleared',str(error));return
            self.refresh_spike_sorts();self.refresh_sort_progress();self.apply_crop_view();dialog.accept()
        def finished(result):
            self.revisions['sort']=self.revisions.get('sort',0)+1
            self.revisions['sort_cardiac']=self.revisions.get('sort_cardiac',0)+1
            if self.sort_dialog is dialog:self.sort_dialog=None
            dialog.deleteLater()
            # A saved decision returns to the recording, now drawn with its sorted spikes.
            if result==SortDialog.Accepted and self.current_tab()=='sort':self.show_tab('traces')
        dialog.rerun.connect(run);dialog.applyRequested.connect(apply);dialog.reviewRequested.connect(save_review)
        dialog.clearRequested.connect(clear);dialog.finished.connect(finished)
        if saved is None:dialog.set_unsorted(pieces)
        else:
            dialog.filtering.blockSignals(True);dialog.filtering.setChecked(bool(saved.parameters.get('filtering',False)));dialog.filtering.blockSignals(False)
            dialog.set_result(saved,saved=True);dialog.set_review(saved_review)
        self.pages['sort'].mount(dialog)
        cardiac_channels=[candidate for candidate in self.available_channels or view.channels
                          if any(label in candidate.name.lower() for label in ('ecg','ekg','pulse','cardiac'))]
        if cardiac_channels:
            cardiac=cardiac_channels[0]
            cache=self.source_cache;wave_cache=self.wave_cache
            def load_cardiac():
                resolved=reader.resolve_channels([cardiac],cache)[0]
                return reader.read_channel(resolved,span.start,span.end,wave_cache)
            def show_cardiac(pieces):
                if self.sort_dialog is dialog and self.view is view:dialog.set_cardiac_trace(cardiac.name,pieces)
            dialog.cardiac_status.setText(f'Loading {cardiac.name}…')
            self.submit('sort_cardiac',load_cardiac,show_cardiac)
    def unfinished_review(self):
        """True while a sort is unsaved or a sort or feature calculation is running."""
        sort,features=self.sort_dialog,self.feature_dialog
        return bool(sort and (sort.has_unsaved() or sort.running()) or features and features.result is None and not features.error)
    def cancel_spike_sorting(self):
        self.revisions['sort']=self.revisions.get('sort',0)+1
        if self.sort_dialog:self.sort_dialog.reject();self.sort_dialog=None
    def filter(self):
        query=self.search.text().casefold()
        def visit(item,ancestor=''):
            text=ancestor+' '+item.text(0).casefold()+' '+(item.data(0,Qt.UserRole+1) or '').casefold();children=[visit(item.child(i),text) for i in range(item.childCount())];show=query in text or any(children);item.setHidden(not show);return show
        for i in range(self.tree.topLevelItemCount()):visit(self.tree.topLevelItem(i))
        self.update_header()
    def choose_folder(self):
        path=QFileDialog.getExistingDirectory(self,'Choose recordings folder',str(self.root))
        if path:self.root=library_paths.open_root(path);self.scan()
    def save_image(self):
        path,_=QFileDialog.getSaveFileName(self,'Save image','recording.png','PNG (*.png)')
        if path:self.centralWidget().grab().save(path)
    def details(self):
        files='\n'.join(str(s.path) for s in self.view.sources) if self.view else ''
        units='\n'.join(f'{c.name}: {voltage_calibration(c).detail}' for c in self.selected_channels)
        in_window.ask(self,'Recording details','Calibrated axes are in µV. Gaps between files are removed; gaps within a file are kept. Depth is the signed value in the file name, in mm.',details=files+'\n\n'+units+'\n\n'+'\n'.join(self.issues))
    def closeEvent(self,event):
        if in_window.busy(self) or not self.save_neuron_note() or not self.leave_sort():event.ignore();return
        for page in self.pages.values():
            if page.dialog is not None and page.dialog is not self.sort_dialog:page.close_dialog()
        self.close_enlarged()
        if self.emg_spectra:self.emg_spectra.shutdown()
        self.cancel_features()
        self.cancel_spike_sorting()
        self.trace_timer.stop();self.revisions['trace']=self.revisions.get('trace',0)+1
        self.revisions['quality']=self.revisions.get('quality',0)+1
        self.pool.clear();self.pool.waitForDone()
        if self.flags:self.flags.close()
        super().closeEvent(event)

def default_root():
    if os.environ.get('VIZ_DELIVERY'):return Path(os.environ['VIZ_DELIVERY'])
    if getattr(sys,'frozen',False):
        parent=Path(sys.executable).resolve().parents[3]
        try:return Path((parent/'data-root.txt').read_text().strip())
        except OSError:return parent
    return Path(__file__).resolve().parents[2]

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--root',type=Path);parser.add_argument('--smoke-test',type=Path);parser.add_argument('--smoke-patient');parser.add_argument('--smoke-channel',action='append',default=[]);parser.add_argument('--smoke-enlarge',action='store_true',help='Verify double-click inspection of a non-electrode trace');parser.add_argument('--smoke-enlarge-channel',help='Channel name fragment for double-click verification');parser.add_argument('--smoke-notes',action='store_true',help='Verify note save and reload in the configured support database');parser.add_argument('--smoke-crop',action='store_true',help='Verify crop review and JSON export in an isolated support folder');parser.add_argument('--smoke-sort',action='store_true',help='Apply one default sort to a smoke-test library');parser.add_argument('--smoke-features',action='store_true',help='Calculate features of the saved neuron in a smoke-test library');parser.add_argument('--smoke-feature-plot',choices=[m[0] for m in METRICS]);parser.add_argument('--smoke-spectra',action='store_true',help='Open Spectra and save its image');parser.add_argument('--smoke-notch',action='store_true',help='Verify the 60 Hz notch changes a sample spectrum');parser.add_argument('--smoke-spectra-interaction',action='store_true',help='Verify zoom preservation, curve click selection and channel summary');parser.add_argument('--smoke-shift-zoom',action='store_true',help='Verify Shift-wheel changes only x on all three plot types');parser.add_argument('--startup-test',type=Path);parser.add_argument('--launch-start-seconds',type=float);args=parser.parse_args()
    imports_ready=time.perf_counter()
    app=QApplication(sys.argv[:1]);install_gui_garbage_collection();theme.apply(app)
    application_ready=time.perf_counter()
    root=args.root or default_root()
    if not args.root and os.environ.get('VIZ_SUPPORT'):
        from recording_locator import find_library, save_library, valid_library
        support=Path(os.environ['VIZ_SUPPORT'])
        root=find_library(default_root(),support)
        if root is None:
            while True:
                chosen=QFileDialog.getExistingDirectory(None,'Choose your raw_UCSF recordings folder',str(Path.home()))
                if not chosen:return
                if valid_library(chosen):
                    root=save_library(support,chosen)
                    break
                QMessageBox.warning(None,'Choose recordings folder',
                                    'Choose the raw_UCSF folder containing patient folders.')
        os.environ['VIZ_RECORDINGS']=str(root)
        library_paths.RECORDINGS=Path(root)
    w=Viewer(library_paths.open_root(root));w.show()
    window_ready=time.perf_counter()
    if args.startup_test:
        import cProfile
        startup_profile=cProfile.Profile();startup_profile.enable()
        def startup_check():
            if not w.catalog_loaded and not w.error:return
            startup_timer.stop()
            startup_profile.disable();startup_profile.dump_stats(str(args.startup_test.with_suffix('.prof')))
            args.startup_test.write_text(json.dumps({'patients':len(w.catalog),'ready_seconds':time.perf_counter()-APP_STARTED,'import_seconds':imports_ready-APP_STARTED,'application_seconds':application_ready-imports_ready,'window_seconds':window_ready-application_ready,'catalog_seconds':time.perf_counter()-window_ready,'launch_seconds':time.monotonic()-args.launch_start_seconds if args.launch_start_seconds is not None else None,'error':w.error}))
            w.close();app.exit(1 if w.error else 0)
        startup_timer=QTimer(app,interval=10);startup_timer.timeout.connect(startup_check);startup_timer.start()
        QTimer.singleShot(60000,lambda:app.exit(2))
    if args.smoke_test:
        smoke_channels_applied=False;smoke_sort_applied=False;smoke_enlarge_report=None;smoke_notes_report=None;smoke_notch_report=None;smoke_spectra_report=None;smoke_shift_report=None;smoke_crop_report=None;smoke_crop_stage=0
        def check():
            nonlocal smoke_channels_applied,smoke_sort_applied,smoke_enlarge_report,smoke_notes_report,smoke_notch_report,smoke_spectra_report,smoke_shift_report,smoke_crop_report,smoke_crop_stage
            if w.catalog and not w.patient:
                name=next((p for p in w.catalog if args.smoke_patient and p.startswith(args.smoke_patient)),next(iter(w.catalog)));w.open_patient(name);return
            if not w.ready and not w.error:return
            if w.labels_pending and not w.error:return
            if args.smoke_channel and not smoke_channels_applied and not w.error:
                if not w.channels_complete:
                    if w.channel_error:w.error=w.channel_error
                    else:w.load_available_channels();return
                if not w.error:
                    smoke_channels_applied=True
                    for name in args.smoke_channel:
                        channel=next((c for c in w.available_channels if name.casefold() in c.name.casefold()),None)
                        if channel is None:w.error=f'Channel not found: {name}';break
                        if channel.key not in {c.key for c in w.selected_channels}:w.toggle_channel(channel.key,True)
                    if not w.error:return
            if args.smoke_crop and smoke_crop_stage<3 and not w.error:
                from crop_data import CropStore
                if smoke_crop_stage==0:
                    w.open_crop_data();dialog=w.crop_dialog
                    if dialog is None:w.error='EMG spans did not open'
                    else:
                        for index in range(dialog.recordings.count()):
                            dialog.recordings.setCurrentRow(index)
                            eligible=next((key for key,(_,saved) in dialog.sorted.items() if len(saved.spike_times)>=1000),None)
                            if eligible is not None and dialog.emg_panels and dialog.ecog.count():
                                dialog.spike_channel.setCurrentIndex(dialog.spike_channel.findData(eligible));break
                        else:w.error='No recording with a valid sort, ECoG and EMG for crop verification'
                        if not w.error:
                            dialog.crop_mode.setCurrentIndex(dialog.crop_mode.findData('first_n_spikes'));dialog.spike_count.setValue(1000)
                            dialog.crop_button.click()
                            dialog.ecog.item(0).setCheckState(Qt.Checked)
                            smoke_crop_stage=1;return
                if smoke_crop_stage==1 and not w.error:
                    dialog=w.crop_dialog
                    emg=next(iter(dialog.emg_panels.values()))
                    if not emg.curves:return
                    span=dialog.review.crop
                    if span is None:w.error='Sample sort has fewer than 1,000 detected spikes'
                    else:
                        start=span.start+(span.end-span.start)*.5
                        end=span.end+(dialog.view.duration-span.end)*.5
                        emg.make_region(start,end);emg.save_regions()
                        emg.plot.setXRange(span.start,span.end,padding=0)
                        dialog.crop_button.click()
                        emg_zoomed=bool(np.allclose(emg.plot.getViewBox().viewRange()[0],
                            [span.start,span.end],rtol=0,atol=1e-6))
                        selected_sort=dialog.sorted[dialog.spike_channel.currentData()][1]
                        selected_times=selected_sort.spike_times
                        selected_crop=bool(len(selected_times)>=1000 and
                            np.allclose([span.start,span.end],
                                [selected_times[0],selected_times[999]],rtol=0,atol=1e-9))
                        document=CropStore(w.flags).export_document(w.catalog,w.source_cache,
                            range_overrides={w.flags.identity(dialog.view)[0]})
                        mpx_entries=[entry for entry in document['recordings']
                                     if entry['recording_path'].lower().endswith('.mpx')]
                        spk_exported=bool(mpx_entries and any(entry['spike_channels'] for entry in mpx_entries)
                            and all(entry['spike_channel'] is not None for entry in mpx_entries
                                    if entry['spike_channels']))
                        record=next((entry for entry in document['recordings']
                                     if entry['recording_path']==str(dialog.view.sources[0].path.resolve())),None)
                        cropped=(record and record['status']=='crop_ready' and
                                 record['selected_cluster_spikes']==len(selected_times) and
                                 record['selected_cluster']==selected_sort.selected+1)
                        clipped=bool(record and record['emg_tremor_segments'] and
                                     np.isclose(record['emg_tremor_segments'][0]['intervals_seconds'][0][1],span.end))
                        good=bool(record and record['good_ecog_channels'])
                        shared=any(entry['recording_path']!=record['recording_path'] and
                                   entry['patient']==dialog.patient and entry['good_ecog_channels']
                                   for entry in document['recordings']) if record else False
                        smoke_crop_report={'recording':dialog.view.label,'crop_saved':bool(cropped),
                            'tremor_clipped_to_crop':clipped,'good_ecog_saved':good,
                            'good_ecog_shared_in_export':shared,'crop_button_zooms_emg':emg_zoomed,
                            'mpx_spk_exported':spk_exported,'selected_cluster_crop':selected_crop,
                            'exported_recordings':len(document['recordings'])}
                        if not all((cropped,clipped,good,shared,emg_zoomed,spk_exported,selected_crop)):
                            w.error=f'Crop review verification failed: {smoke_crop_report}'
                        args.smoke_test.with_name(args.smoke_test.stem+'-good_channels.json').write_text(
                            json.dumps(document,indent=2,ensure_ascii=False)+'\n')
                        dialog.grab().save(str(args.smoke_test.with_name(args.smoke_test.stem+'-crop.png')))
                        if w.view is not dialog.view:w.select_view(dialog.view)
                        smoke_crop_stage=2;return
                if smoke_crop_stage==2 and not w.error:
                    span=w.crop_span;visible=w.trace.getViewBox().viewRange()[0]
                    shown=bool(span and np.allclose(visible,[span.start,span.end],rtol=0,atol=1e-6))
                    smoke_crop_report['main_view_cropped']=shown
                    dialog=w.crop_dialog
                    dialog_index=dialog.recordings.currentRow()
                    other=next((i for i in range(dialog.recordings.count()) if i!=dialog_index),None)
                    if other is not None:
                        dialog.recordings.setCurrentRow(other)
                        propagated=dialog.ecog.count()>0 and dialog.ecog.item(0).checkState()==Qt.Checked
                        dialog.recordings.setCurrentRow(dialog_index)
                    else:propagated=False
                    smoke_crop_report['good_ecog_shared_in_ui']=propagated
                    if not shown or not propagated:w.error=f'Main recording crop verification failed: {smoke_crop_report}'
                    if not w.error:
                        marked_key=next(iter(dialog.emg_panels))
                        expected=list(dialog.review.tremors.get(marked_key,[]))
                        dialog.close();app.processEvents()
                        w.open_crop_data();reopened=w.crop_dialog
                        if reopened is not None:
                            reopened.recordings.setCurrentRow(dialog_index)
                        restored_panel=reopened.emg_panels.get(marked_key) if reopened else None
                        restored=bool(restored_panel and expected and
                            len(restored_panel.regions)==len(expected) and
                            all(np.allclose(region.getRegion(),interval[:2],rtol=0,atol=1e-6)
                                for region,interval in zip(restored_panel.regions,expected)))
                        smoke_crop_report['tremors_restored_after_reopen']=restored
                        if not restored:w.error=f'Saved tremor regions were not restored: {smoke_crop_report}'
                    smoke_crop_stage=3
            if args.smoke_shift_zoom and smoke_shift_report is None and not w.error:
                from PySide6.QtCore import QPoint, QPointF
                from PySide6.QtGui import QWheelEvent
                def wheel(plot, angle, pixel):
                    viewport=plot.viewport();position=viewport.rect().center()
                    event=QWheelEvent(QPointF(position),QPointF(viewport.mapToGlobal(position)),
                        pixel,angle,Qt.NoButton,Qt.ShiftModifier,Qt.NoScrollPhase,False)
                    app.sendEvent(viewport,event);app.processEvents()
                    return event.isAccepted()
                def smaller(before,after):return after[0][1]-after[0][0]<before[0][1]-before[0][0]
                def same_y(before,after):return bool(np.allclose(before[1],after[1],rtol=0,atol=1e-6))
                main=w.traces[0];main.setXRange(10,20,padding=0)
                before_main=main.getViewBox().viewRange()
                main_ys=[plot.getViewBox().viewRange()[1] for plot in w.traces]
                main_accepted=wheel(main,QPoint(0,120),QPoint())
                after_main=main.getViewBox().viewRange()
                main_ok=(main_accepted and smaller(before_main,after_main) and same_y(before_main,after_main)
                         and all(np.allclose(y,plot.getViewBox().viewRange()[1],rtol=0,atol=1e-6)
                                 for y,plot in zip(main_ys,w.traces)))
                w.open_spectra();app.processEvents()
                spectra=w.spectrum_dialog.plot;spectra.setXRange(30,90,padding=0);spectra.setYRange(-20,40,padding=0)
                before_spectra=spectra.getViewBox().viewRange()
                spectra_accepted=wheel(spectra,QPoint(120,0),QPoint())
                after_spectra=spectra.getViewBox().viewRange()
                spectra_ok=spectra_accepted and smaller(before_spectra,after_spectra) and same_y(before_spectra,after_spectra)
                channel=next((c for c in w.selected_channels if c.key not in {s.key for s in w.spike_channels()}),None)
                if channel is None:w.error='No non-electrode channel for enlarged Shift-zoom verification'
                else:
                    w.open_recording_window(w.traces[w.selected_channels.index(channel)],channel)
                    enlarged=w.recording_windows[channel.key];app.processEvents()
                    enlarged.plot.setXRange(10,20,padding=0)
                    before_enlarged=enlarged.plot.getViewBox().viewRange()
                    enlarged_accepted=wheel(enlarged.plot,QPoint(),QPoint(0,100))
                    after_enlarged=enlarged.plot.getViewBox().viewRange()
                    enlarged_ok=(enlarged_accepted and smaller(before_enlarged,after_enlarged)
                                 and same_y(before_enlarged,after_enlarged))
                    smoke_shift_report={'main_x_only':main_ok,'all_main_voltage_ranges_held':main_ok,
                        'spectra_x_only':spectra_ok,'enlarged_x_only':enlarged_ok,
                        'mouse_wheel_angle_used_in_main':main_accepted,
                        'shift_translated_horizontal_wheel_used_in_spectra':spectra_accepted,
                        'trackpad_pixel_delta_used_in_enlarged':enlarged_accepted}
                    if not all((main_ok,spectra_ok,enlarged_ok)):
                        w.error=f'Shift-wheel zoom verification failed: {smoke_shift_report}'
                    w.spectrum_dialog.grab().save(str(args.smoke_test.with_name(args.smoke_test.stem+'-spectra.png')))
                    enlarged.grab().save(str(args.smoke_test.with_name(args.smoke_test.stem+'-enlarged.png')))
            if args.smoke_notes and smoke_notes_report is None and not w.error:
                original=w.notes_edit.toPlainText();marker='Viz note save/reload verification'
                w.notes_edit.setPlainText(marker)
                enabled=w.notes_save.isEnabled()
                w.notes_save.click()
                stored=NeuronNotes(w.flags).load(w.view)==marker
                w.load_neuron_note()
                reloaded=w.notes_edit.toPlainText()==marker and not w.notes_save.isEnabled()
                w.notes_edit.setPlainText(original);w.notes_save.click()
                restored=NeuronNotes(w.flags).load(w.view)==original
                smoke_notes_report={'save_enabled_after_edit':enabled,'stored':stored,'reloaded':reloaded,'restored_prior_text':restored}
                if not all(smoke_notes_report.values()):w.error=f'Neuron note verification failed: {smoke_notes_report}'
            if args.smoke_enlarge and smoke_enlarge_report is None and not w.error:
                from PySide6.QtTest import QTest
                wanted=args.smoke_enlarge_channel
                channel=next((c for c in w.selected_channels if wanted.casefold() in c.name.casefold()),None) if wanted else next((c for c in w.selected_channels if any(kind in c.name.upper() for kind in ('ECOG','EMG','LFP'))),None)
                if channel is None:w.error='No ECoG, EMG or LFP trace available for double-click test'
                else:
                    plot=w.traces[w.selected_channels.index(channel)]
                    source_range=plot.getViewBox().viewRange()
                    source_scale=plot.getAxis('left').scale
                    point=plot.mapFromScene(plot.getViewBox().sceneBoundingRect().center())
                    QTest.mouseClick(plot.viewport(),Qt.LeftButton,pos=point)
                    QTest.mouseDClick(plot.viewport(),Qt.LeftButton,pos=point)
                    app.processEvents()
                    enlarged=w.recording_windows.get(channel.key)
                    if enlarged is None:w.error='Double-click did not open the recording window'
                    else:
                        enlarged_range=enlarged.plot.getViewBox().viewRange()
                        same_range=all(np.allclose(a,b,rtol=1e-6,atol=1e-6) for a,b in zip(source_range,enlarged_range))
                        same_scale=np.isclose(source_scale,enlarged.plot.getAxis('left').scale)
                        enlarged.plot.setXRange(source_range[0][0],(source_range[0][0]+source_range[0][1])/2,padding=0)
                        enlarged.restore_view()
                        restored=all(np.allclose(a,b,rtol=1e-6,atol=1e-6) for a,b in zip(source_range,enlarged.plot.getViewBox().viewRange()))
                        enlarged.full_button.click()
                        full_range=enlarged.plot.getViewBox().viewRange()[0]
                        full_recording=np.allclose(full_range,[0,w.view.duration],rtol=1e-6,atol=1e-6)
                        enlarged.restore_view()
                        enlarged.grab().save(str(args.smoke_test.with_name(args.smoke_test.stem+'-enlarged.png')))
                        electrode=next((c for c in w.spike_channels() if c.key!=channel.key),None)
                        electrode_unchanged=None
                        if electrode:
                            electrode_plot=w.traces[w.selected_channels.index(electrode)]
                            electrode_point=electrode_plot.mapFromScene(electrode_plot.getViewBox().sceneBoundingRect().center())
                            count=len(w.recording_windows)
                            w.update_sort_button();sort_enabled=w.sort_ready
                            QTest.mouseDClick(electrode_plot.viewport(),Qt.LeftButton,pos=electrode_point)
                            app.processEvents()
                            electrode_unchanged=(len(w.recording_windows)==count and w.active_spike_channel==electrode.key and w.sort_ready==sort_enabled)
                        smoke_enlarge_report={'channel':channel.name,'opened':True,'same_time_and_voltage_range':same_range,'same_voltage_axis_scale':bool(same_scale),'restore_view_works':restored,'full_recording_works':bool(full_recording),'electrode_double_click_keeps_sort_selection':electrode_unchanged}
                        if not all((same_range,same_scale,restored,full_recording)) or electrode_unchanged is False:w.error=f'Enlarged recording verification failed: {smoke_enlarge_report}'
            if args.smoke_sort and not smoke_sort_applied and not w.error:
                if w.sort_dialog is None:
                    w.open_spike_sorting()
                    if w.sort_dialog is None:w.error='No eligible spike channel for smoke sorting'
                    else:return
                if w.sort_dialog is not None:
                    dialog=w.sort_dialog
                    if dialog.error:w.error=dialog.error
                    elif dialog.unsorted:dialog.apply_button.click();return
                    elif dialog.result is None:return
                    elif not len(dialog.result.times):w.error='No spikes detected in the smoke-test recording'
                    else:
                        dialog.apply_selected();smoke_sort_applied=True
                        if not w.spike_results:w.error='Smoke sorting did not save a result'
                        else:return
            if (args.smoke_features or args.smoke_feature_plot) and not w.error:
                if w.feature_dialog is None:
                    if not w.features_ready:w.error='No saved neuron for smoke feature calculation'
                    else:w.open_features();return
                if w.feature_dialog is not None:
                    if w.feature_dialog.error:w.error=w.feature_dialog.error
                    elif w.feature_dialog.result is None:return
                if args.smoke_feature_plot and not w.error:
                    if w.feature_dialog.plot_dialog is None:
                        row=next(i for i,m in enumerate(METRICS) if m[0]==args.smoke_feature_plot)
                        w.feature_dialog.open_plot(row,2);return
                    plot=w.feature_dialog.plot_dialog
                    if plot.error:w.error=plot.error
                    elif plot.data is None:return
            if (args.smoke_spectra or args.smoke_notch or args.smoke_spectra_interaction) and not w.error:
                if w.spectrum_dialog is None:w.open_spectra();return
                if args.smoke_spectra_interaction and smoke_spectra_report is None:
                    from PySide6.QtCore import QPointF
                    from PySide6.QtTest import QTest
                    dialog=w.spectrum_dialog
                    items=[dialog.list.item(i) for i in range(dialog.list.count())
                           if dialog.list.item(i).checkState()==Qt.Checked and
                           w.channel_quality.get(dialog.list.item(i).data(Qt.UserRole)) and
                           w.channel_quality[dialog.list.item(i).data(Qt.UserRole)].spectrum is not None]
                    if len(items)<2:w.error='Need two plotted spectra for interaction verification'
                    else:
                        original_count=len(dialog.checked_keys())
                        summary_ok=(dialog.selection_summary.text().startswith(f'{original_count} channels selected:')
                                    and items[0].data(Qt.UserRole)[0] in dialog.selection_summary.text())
                        dialog.plot.setXRange(45,75,padding=0);dialog.plot.setYRange(-20,20,padding=0)
                        before=dialog.plot.getViewBox().viewRange()
                        dialog.list.setCurrentItem(items[1]);app.processEvents()
                        after=dialog.plot.getViewBox().viewRange()
                        zoom_ok=all(np.allclose(a,b,rtol=0,atol=1e-6) for a,b in zip(before,after))
                        dialog.check_all(False);items[0].setCheckState(Qt.Checked)
                        dialog.list.setCurrentItem(items[1]);app.processEvents()
                        curve=dialog.plot.listDataItems()[0];x,y=curve.getData()
                        index=int(np.argmin(np.abs(x-60)))
                        dialog.plot.setXRange(50,70,padding=0)
                        dialog.plot.setYRange(float(y[index]-10),float(y[index]+10),padding=0)
                        app.processEvents()
                        point=dialog.plot.mapFromScene(dialog.plot.getViewBox().mapViewToScene(
                            QPointF(float(x[index]),float(y[index]))))
                        before_click=dialog.plot.getViewBox().viewRange()
                        QTest.mouseClick(dialog.plot.viewport(),Qt.LeftButton,pos=point);app.processEvents()
                        click_ok=(dialog.list.currentItem() is items[0] and
                                  items[0].data(Qt.UserRole)[0] in dialog.highlight_label.text())
                        click_zoom_ok=all(np.allclose(a,b,rtol=0,atol=1e-6) for a,b in zip(
                            before_click,dialog.plot.getViewBox().viewRange()))
                        one_selected=(dialog.selection_summary.text().startswith('1 channel selected:') and
                                      items[0].data(Qt.UserRole)[0] in dialog.selection_summary.text())
                        smoke_spectra_report={'zoom_preserved_on_list_selection':zoom_ok,
                            'summary_count_and_names':summary_ok,'curve_click_highlights_channel':click_ok,
                            'zoom_preserved_on_curve_click':click_zoom_ok,
                            'summary_updates_with_selection':one_selected,
                            'clicked_channel':items[0].data(Qt.UserRole)[0]}
                        if not all((zoom_ok,summary_ok,click_ok,click_zoom_ok,one_selected)):
                            w.error=f'Spectra interaction verification failed: {smoke_spectra_report}'
                if args.smoke_notch and smoke_notch_report is None:
                    dialog=w.spectrum_dialog
                    if not dialog.notch.isChecked():dialog.notch.setChecked(True);return
                    if dialog.notch_pending:return
                    key=next((key for key in dialog.checked_keys() if key in dialog.notched and dialog.notched[key] is not None),None)
                    if key is None:w.error=f'No notched spectrum available: {dialog.notch_errors}'
                    else:
                        original=w.channel_quality[key].spectrum;filtered=dialog.notched[key]
                        ratio=float(np.interp(60.,filtered[0],filtered[1])/np.interp(60.,original[0],original[1]))
                        baseline=float(np.interp(30.,filtered[0],filtered[1])/np.interp(30.,original[0],original[1]))
                        smoke_notch_report={'channel':next(c.name for c in dialog.channels if c.key==key),
                            'notch_checked':dialog.notch.isChecked(),'power_ratio_at_60_hz':ratio,
                            'power_ratio_at_30_hz':baseline,'notch_reduces_60_hz_power':ratio<.8,
                            '30_hz_largely_preserved':.8<baseline<1.2}
                        if not smoke_notch_report['notch_reduces_60_hz_power'] or not smoke_notch_report['30_hz_largely_preserved']:
                            w.error=f'Notch verification failed: {smoke_notch_report}'
                w.spectrum_dialog.grab().save(str(args.smoke_test.with_name(args.smoke_test.stem+'-spectra.png')))
            timer.stop();report={'version':VERSION,'frozen':bool(getattr(sys,'frozen',False)),'direct_raw_reader':True,'patients':len(w.catalog),'views':len(w.views),'selected':w.view.label if w.view else None,'source_files':len(w.view.sources) if w.view else 0,'source_formats':sorted({s.path.suffix for s in w.view.sources}) if w.view else [],'duration_seconds':w.view.duration if w.view else 0,'plotted_pieces':len(w.loaded),'electrode_plots':len(w.selected_channels),'channel_names':[c.name for c in w.selected_channels],'x_ranges':[p.getViewBox().viewRange()[0] for p in w.traces],'depth_visible':bool(w.depth and not w.depth.isHidden()),'error':w.error,'issues':w.issues}
            span=w.span_editor.span
            report.update(plot_heights=[p.height() for p in w.traces],scroll_maximum=w.trace_area.verticalScrollBar().maximum(),
                          voltage_axes=[{'label':p.getAxis('left').labelText,'unit':p.getAxis('left').labelUnits,'scale':p.getAxis('left').scale} for p in w.traces],
                          automatic_channels=w.auto_channels,channel_check_error=w.channel_error,
                          channel_screening={str(key):{'selected':quality.selected,'label':quality.label,'verdict':quality.verdict} for key,quality in w.channel_quality.items()},
                          channel_label_error=w.label_error,spectra_curves=len(w.spectrum_dialog.plot.listDataItems()) if w.spectrum_dialog else None)
            report.update(span_locked=w.span_editor.locked,span_regions=len(w.span_editor.regions),span={'start':span.start,'end':span.end} if span else None)
            report.update(sorting_total=w.sort_total.text(),sorted_recordings=len(w.sort_progress),patient_rows=[w.tree.topLevelItem(i).text(0) for i in range(w.tree.topLevelItemCount())],sorted_channels=len(w.spike_results),sorted_spikes=sum(len(r.spike_times) for r in w.spike_results.values()),all_detected_spikes=sum(len(r.times) for r in w.spike_results.values()),enlarged_recording=smoke_enlarge_report,neuron_notes=smoke_notes_report,notch=smoke_notch_report,spectra_interaction=smoke_spectra_report,shift_zoom=smoke_shift_report,crop_review=smoke_crop_report)
            report['feature_button_enabled']=w.features_ready
            report['hemisphere']=hemispheres.export_fields(w.recording_hemisphere(w.view)) if w.view else None
            parent=next((w.tree.topLevelItem(i) for i in range(w.tree.topLevelItemCount()) if w.tree.topLevelItem(i).data(0,Qt.UserRole)==('patient',w.patient)),None)
            report['recording_rows']=[parent.child(j).text(0) for j in range(parent.childCount())] if parent else []
            if w.feature_dialog and w.feature_dialog.result:
                report['features']=w.feature_dialog.result
                w.feature_dialog.grab().save(str(args.smoke_test.with_name(args.smoke_test.stem+'-features.png')))
                if w.feature_dialog.plot_dialog:
                    report['feature_plot']=w.feature_dialog.plot_dialog.key
                    report['feature_plot_ready']=w.feature_dialog.plot_dialog.data is not None
                    w.feature_dialog.plot_dialog.grab().save(str(args.smoke_test.with_name(args.smoke_test.stem+'-plot.png')))
            args.smoke_test.write_text(json.dumps(report,indent=2));w.grab().save(str(args.smoke_test.with_suffix('.png')));w.close();app.exit(1 if w.error else 0)
        timer=QTimer(app,interval=200);timer.timeout.connect(check);timer.start();QTimer.singleShot(240000,lambda:app.exit(2))
    sys.exit(app.exec())
if __name__=='__main__':main()
