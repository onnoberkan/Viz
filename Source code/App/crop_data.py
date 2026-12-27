"""Per-recording crop review annotations in Viz's separate database."""

from dataclasses import dataclass, field
import json
import math
import re
import struct

import alpha_reader as reader
from channel_roles import ChannelRoleStore, is_plx, role_for_key
from recording_spans import RecordingSpan
from recording_spans import SpanStore
from spike_sorting import SpikeSortStore, channel_identity


def first_spikes(times, count):
    """Return the interval containing the first count spikes of one cluster."""
    if not isinstance(count, int) or count < 2:
        raise ValueError("Choose at least 2 spikes for a time interval.")
    if len(times) < count:
        return None
    start, end = float(times[0]), float(times[count-1])
    if not math.isfinite(start) or not math.isfinite(end) or end <= start:
        raise ValueError('Saved selected-cluster spike times are invalid')
    return RecordingSpan(start, end)


def first_thousand(times):
    return first_spikes(times, 1000)


def use_selected_cluster(review, saved, revision, count=1000):
    """Refresh a crop from the cluster selected in the saved spike sort."""
    selected_times = saved.spike_times
    review.detected_spikes = len(saved.times)
    review.selected_cluster = int(saved.selected)
    review.selected_cluster_spikes = len(selected_times)
    review.crop = first_spikes(selected_times, count)
    review.requested_spikes = count
    review.sort_updated_at = revision
    review.crop_basis = 'selected_cluster'


# An EMG span is saved as [start, end, type]. Spans saved before types existed are [start, end].
SPAN_TYPES = {'rest': 'Rest', 'tremor': 'Involuntary movement (tremor)', 'voluntary': 'Voluntary movement'}
# Version 3.7.1 removed Sustained muscle contraction. Spans saved with it load as voluntary movement.
RETIRED_SPAN_TYPES = {'sustained': 'voluntary'}


def normalize_span_types(intervals):
    """Return one channel's saved spans with retired types replaced and touching spans of one type joined.

    Spans touch when one starts within 1 ms of the end of the span before it, the rule Crop Data
    uses when editing. Untyped spans, saved before types existed, are kept as they are. The input
    list is not changed.
    """
    spans = []
    for start, end, *kind in intervals:
        kind = [RETIRED_SPAN_TYPES.get(name, name) for name in kind]
        if kind and spans and spans[-1][2:] == kind and abs(start - spans[-1][1]) <= 1e-3:
            spans[-1][1] = max(spans[-1][1], end)
        else:
            spans.append([start, end, *kind])
    return spans


def clipped_intervals(intervals, span):
    if span is None:
        return [list(pair) for pair in intervals]
    return [[max(float(a), span.start), min(float(b), span.end), *kind] for a, b, *kind in intervals
            if max(float(a), span.start) < min(float(b), span.end)]


@dataclass
class CropReview:
    spike_channel: str | None = None
    crop: RecordingSpan | None = None
    detected_spikes: int = 0
    selected_cluster: int | None = None
    selected_cluster_spikes: int | None = None
    crop_basis: str = 'span'
    sort_updated_at: str | None = None
    tremors: dict = field(default_factory=dict)
    good_ecog: list = field(default_factory=list)
    requested_spikes: int | None = None


class CropStore:
    def __init__(self, flags):
        self.flags = flags

    @staticmethod
    def ensure(connection):
        connection.execute('''CREATE TABLE IF NOT EXISTS crop_reviews (
            recording_id TEXT PRIMARY KEY,
            source_files TEXT NOT NULL,
            patient TEXT NOT NULL,
            spike_channel TEXT,
            crop_start REAL,
            crop_end REAL,
            detected_spikes INTEGER NOT NULL DEFAULT 0,
            selected_cluster INTEGER,
            selected_cluster_spikes INTEGER,
            crop_basis TEXT NOT NULL DEFAULT 'all_detected',
            sort_updated_at TEXT,
            tremors TEXT NOT NULL DEFAULT '{}',
            good_ecog TEXT NOT NULL DEFAULT '[]',
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )''')
        columns={row[1] for row in connection.execute('PRAGMA table_info(crop_reviews)')}
        for name,definition in (
            ('selected_cluster','INTEGER'),('selected_cluster_spikes','INTEGER'),
            ('crop_basis',"TEXT NOT NULL DEFAULT 'all_detected'"),
            ('requested_spikes','INTEGER')):
            if name not in columns:
                connection.execute(f'ALTER TABLE crop_reviews ADD COLUMN {name} {definition}')
        connection.execute('''CREATE TABLE IF NOT EXISTS patient_good_ecog (
            patient TEXT PRIMARY KEY,
            channel_selectors TEXT NOT NULL,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )''')

    def load_good_ecog(self, patient):
        connection=self.flags.connect()
        self.ensure(connection)
        row=connection.execute('SELECT channel_selectors FROM patient_good_ecog WHERE patient=?',
                               (patient,)).fetchone()
        if row is not None:return {tuple(selector) for selector in json.loads(row[0])}
        # Carry forward ECoG marks made with the earlier per-recording controls.
        selectors=set()
        for (value,) in connection.execute('SELECT good_ecog FROM crop_reviews WHERE patient=?',(patient,)):
            for encoded in json.loads(value):
                selectors.add(self.flags.channel_selector(tuple(json.loads(encoded))))
        if selectors:self.save_good_ecog(patient,selectors)
        return selectors

    def save_good_ecog(self, patient, selectors):
        value=json.dumps(sorted(set(map(tuple,selectors))),ensure_ascii=False)
        with self.flags.connect() as connection:
            self.ensure(connection)
            connection.execute('''INSERT INTO patient_good_ecog (patient,channel_selectors)
                VALUES (?,?) ON CONFLICT(patient) DO UPDATE SET
                channel_selectors=excluded.channel_selectors,updated_at=CURRENT_TIMESTAMP''',
                (patient,value))

    def load(self, view):
        if self.flags.connection is None and not self.flags.path.exists():
            return CropReview()
        connection = self.flags.connect()
        if not connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='crop_reviews'").fetchone():
            return CropReview()
        self.ensure(connection)
        row = connection.execute('''SELECT patient,spike_channel,crop_start,crop_end,detected_spikes,
            selected_cluster,selected_cluster_spikes,crop_basis,sort_updated_at,tremors,good_ecog,requested_spikes
            FROM crop_reviews WHERE recording_id=?''',
            (self.flags.identity(view)[0],)).fetchone()
        if row is None:return CropReview()
        patient,channel,start,end,count,selected,selected_count,basis,revision,tremors,good,requested = row
        span = RecordingSpan(start, end) if start is not None and end is not None else None
        if span is not None:span.validate(view.duration)
        tremors={channel_key:normalize_span_types(intervals) for channel_key,intervals in json.loads(tremors).items()}
        review=CropReview(channel,span,int(count),selected,selected_count,basis,revision,
                          tremors,json.loads(good),
                          requested if requested is not None else (1000 if basis not in ('whole_recording','span') else None))
        if basis=='all_detected' and channel:
            try:
                spike_channel=next((candidate for candidate in reader.channel_options(view)
                                    if channel_identity(candidate)==channel),None)
                sort_span=SpanStore(self.flags).load(view)
                saved=(SpikeSortStore(self.flags).load(view,spike_channel,sort_span)
                       if spike_channel is not None and sort_span is not None else None)
                if saved is not None:
                    use_selected_cluster(review,saved,self.sort_revision(view,spike_channel))
                    self.save(view,patient,review)
            except (OSError,ValueError,KeyError,TypeError,struct.error):
                pass
        return review

    def save(self, view, patient, review):
        if review.crop_basis in ('whole_recording','span'):
            if review.crop is not None or review.requested_spikes is not None:
                raise ValueError('Whole recording and Span must not specify a spike crop.')
        elif review.crop_basis=='selected_cluster':
            if not isinstance(review.requested_spikes,int) or review.requested_spikes<2:
                raise ValueError('Choose at least 2 spikes for a crop.')
        if review.crop is not None:review.crop.validate(view.duration)
        for intervals in review.tremors.values():
            for start, end, *kind in intervals:
                if kind and (len(kind)>1 or kind[0] not in SPAN_TYPES):raise ValueError('Unknown EMG span type.')
                RecordingSpan(float(start), float(end)).validate(view.duration)
        key, sources = self.flags.identity(view)
        values=(key,sources,patient,review.spike_channel,
                review.crop.start if review.crop else None,review.crop.end if review.crop else None,
                review.detected_spikes,review.selected_cluster,review.selected_cluster_spikes,
                review.crop_basis,review.sort_updated_at,
                json.dumps(review.tremors,ensure_ascii=False),json.dumps(review.good_ecog,ensure_ascii=False),review.requested_spikes)
        with self.flags.connect() as connection:
            self.ensure(connection)
            connection.execute('''INSERT INTO crop_reviews
                (recording_id,source_files,patient,spike_channel,crop_start,crop_end,
                 detected_spikes,selected_cluster,selected_cluster_spikes,crop_basis,
                 sort_updated_at,tremors,good_ecog,requested_spikes)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(recording_id) DO UPDATE SET
                source_files=excluded.source_files,patient=excluded.patient,
                spike_channel=excluded.spike_channel,crop_start=excluded.crop_start,
                crop_end=excluded.crop_end,detected_spikes=excluded.detected_spikes,
                selected_cluster=excluded.selected_cluster,
                selected_cluster_spikes=excluded.selected_cluster_spikes,
                crop_basis=excluded.crop_basis,
                sort_updated_at=excluded.sort_updated_at,tremors=excluded.tremors,
                good_ecog=excluded.good_ecog,requested_spikes=excluded.requested_spikes,updated_at=CURRENT_TIMESTAMP''',values)

    def sort_revision(self, view, channel):
        if self.flags.connection is None and not self.flags.path.exists():return None
        row=self.flags.connect().execute('''SELECT updated_at FROM spike_sorts
            WHERE recording_id=? AND channel_key=?''',
            (self.flags.identity(view)[0],channel_identity(channel))).fetchone()
        return row[0] if row else None

    def effective_crop(self, view, review=None):
        review = review or self.load(view)
        if review.crop_basis=='span':return SpanStore(self.flags).load(view)
        if (review.crop is None or review.spike_channel is None or
                review.crop_basis!='selected_cluster' or review.selected_cluster is None):return None
        if is_plx(view) and role_for_key(json.loads(review.spike_channel),
                ChannelRoleStore(self.flags).load(view))!='Spike':return None
        connection=self.flags.connect()
        row=connection.execute('''SELECT updated_at,selected_cluster FROM spike_sorts
            WHERE recording_id=? AND channel_key=?''',
            (self.flags.identity(view)[0],review.spike_channel)).fetchone()
        return review.crop if row and row==(review.sort_updated_at,review.selected_cluster) else None

    def export_document(self, catalog, source_cache=None, *, range_overrides=()):
        """Use Span unless a caller explicitly opts a recording into its saved range."""
        range_overrides=frozenset(range_overrides)
        connection=self.flags.connect()
        self.ensure(connection)
        good_recordings={key:bool(good) for key,good in connection.execute(
            'SELECT recording_id,good FROM recording_flags')}
        labels_by_patient=ChannelRoleStore(self.flags).all_labels()
        row_query='''SELECT spike_channel,crop_start,crop_end,detected_spikes,
            selected_cluster,selected_cluster_spikes,crop_basis,sort_updated_at,tremors,good_ecog,requested_spikes
            FROM crop_reviews WHERE recording_id=?'''
        rows={row[0]:row[1:] for row in connection.execute('''SELECT recording_id,
            spike_channel,crop_start,crop_end,detected_spikes,selected_cluster,
            selected_cluster_spikes,crop_basis,sort_updated_at,tremors,good_ecog,requested_spikes
            FROM crop_reviews''')}
        sorted_revisions={}
        if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='spike_sorts'").fetchone():
            sorted_revisions={(key,channel):(updated,selected) for key,channel,updated,selected in connection.execute(
                'SELECT recording_id,channel_key,updated_at,selected_cluster FROM spike_sorts')}
        sorted_channels={}
        for key,channel in sorted_revisions:
            sorted_channels.setdefault(key,[]).append(json.loads(channel))
        unit_reviews={}
        if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='unit_acceptance'").fetchone():
            unit_reviews={(key,channel):(revision,cluster,decision,bool(distinct),bool(refractory),
                cardiac,evidence,notes,reviewed_at) for key,channel,revision,cluster,decision,
                distinct,refractory,cardiac,evidence,notes,reviewed_at in connection.execute('''
                SELECT recording_id,channel_key,sort_updated_at,selected_cluster,decision,
                distinct_waveforms,clear_refractory,cardiac,cardiac_evidence,notes,reviewed_at
                FROM unit_acceptance''')}
        recordings=[]
        for patient,paths in sorted(catalog.items()):
            good_selectors=self.load_good_ecog(patient)
            for path in sorted(paths,key=str):
                key,sources=self.flags.paths_identity([path])
                patient_key=self.flags.patient_scope(json.loads(sources))
                saved_labels=labels_by_patient.get(patient_key,{}) if path.suffix.lower()=='.plx' else {}
                row=rows.get(key)
                if row and key not in range_overrides:
                    # Old crop choices must not change the default export range. Keep
                    # channel metadata and all original tremor intervals untouched.
                    channel,_,_,count,selected,selected_count,_,revision,tremors,good,_=row
                    row=(channel,None,None,count,selected,selected_count,'span',revision,tremors,good,None)
                if row and row[6]=='all_detected' and row[0]:
                    try:
                        views,_=reader.recordings([path],source_cache)
                        if views:
                            self.load(views[0])
                            row=connection.execute(row_query,(key,)).fetchone()
                    except (OSError,ValueError,KeyError,TypeError,struct.error):
                        pass
                entry={'patient':patient,'recording_path':str(path.resolve()),
                       'good_recording':good_recordings.get(key,False),
                       'recording_id':key,'status':'span_ready','spike_channel':None,
                       'spike_channels':[],
                       'channel_labels':[],
                       'detected_spikes':None,'selected_cluster':None,
                       'selected_cluster_spikes':None,'crop_basis':'span',
                       'first_1000_spikes_seconds':None,
                       'crop':{'mode':'span','requested_spikes':None,'interval_seconds':None},
                       'single_unit_review':None,'single_unit_analysis_ready':False,
                       'emg_tremor_segments':[],'emg_spans':[],'good_ecog_channels':[]}
                if path.suffix.lower()=='.plx':
                    entry['channel_labels']=[{'channel':channel[0],'channel_key':channel,
                        'label':saved_labels[self.flags.channel_selector(tuple(channel))]}
                        for channel in sorted_channels.get(key,[])
                        if self.flags.channel_selector(tuple(channel)) in saved_labels]
                    entry['spike_channels']=[{'channel':channel[0],'channel_key':channel}
                        for channel in sorted_channels.get(key,[])
                        if role_for_key(channel,saved_labels)=='Spike']
                    if entry['spike_channels']:
                        entry['spike_channel']=entry['spike_channels'][0]['channel_key']
                if row:
                    channel,start,end,count,selected,selected_count,basis,revision,tremors,good,requested=row
                    requested=requested if requested is not None else (1000 if basis not in ('whole_recording','span') else None)
                    relabeled=(path.suffix.lower()=='.plx' and channel is not None and
                        role_for_key(json.loads(channel),saved_labels)!='Spike')
                    valid=(basis=='selected_cluster' and selected_count is not None and
                           requested is not None and selected_count>=requested and start is not None and end is not None and
                           sorted_revisions.get((key,channel))==(revision,selected) and not relabeled)
                    span=RecordingSpan(float(start),float(end)) if valid else None
                    entry['spike_channel']=json.loads(channel) if channel else None
                    entry['detected_spikes']=int(count)
                    entry['selected_cluster']=selected+1 if selected is not None else None
                    entry['selected_cluster_spikes']=selected_count
                    entry['crop_basis']=basis
                    entry['crop']={'mode':basis if basis in ('whole_recording','span') else 'first_n_spikes',
                                   'requested_spikes':requested,'interval_seconds':None}
                    entry['status']=('span_ready' if basis=='span' else 'whole_recording' if basis=='whole_recording' else 'crop_ready' if valid else
                                     'legacy_crop' if start is not None and basis!='selected_cluster' else
                                     'stale_channel_label' if relabeled and start is not None else
                                     'stale_sort' if start is not None else
                                     'insufficient_spikes' if selected_count is not None and requested is not None and selected_count<requested else
                                     'needs_spike_sort')
                    if span:
                        entry['crop']['interval_seconds']={'start':span.start,'end':span.end}
                        if requested==1000:entry['first_1000_spikes_seconds']=entry['crop']['interval_seconds']
                    for encoded,intervals in json.loads(tremors).items():
                        identity=json.loads(encoded)
                        entry['emg_tremor_segments'].append({'channel':identity[0],
                            'channel_key':identity,'intervals_seconds':clipped_intervals(normalize_span_types(intervals),span)})
                view=None
                # Resolve the whole-recording interval and current sort independently of crop annotations.
                try:
                    views,_=reader.recordings([path],source_cache)
                    view=views[0] if views else None
                    if view is not None:
                        whole=entry['crop']['mode']=='whole_recording'
                        use_span=entry['crop']['mode']=='span'
                        if use_span:
                            selected_span=SpanStore(self.flags).load(view)
                            if selected_span is not None:
                                entry['crop']['interval_seconds']={'start':selected_span.start,'end':selected_span.end}
                            else:entry['status']='span_unavailable'
                        if whole:
                            entry['crop']['interval_seconds']={'start':0.,'end':view.duration}
                        channels=reader.channel_options(view,source_cache)
                        if entry['spike_channel'] is None:
                            candidates=[c for c in channels if (key,channel_identity(c)) in sorted_revisions
                                        and role_for_key(c.key,saved_labels)=='Spike']
                            candidates.sort(key=lambda c: (unit_reviews.get((key,channel_identity(c))) or (None,None,None))[2]!='accepted')
                            if candidates:entry['spike_channel']=list(candidates[0].key)
                        channel=next((c for c in channels if list(c.key)==entry['spike_channel']),None)
                        saved=(SpikeSortStore(self.flags).load(view,channel,SpanStore(self.flags).load(view))
                               if channel is not None else None)
                        unit=unit_reviews.get((key,channel_identity(channel))) if channel is not None else None
                        current=bool(saved is not None and unit and sorted_revisions.get((key,channel_identity(channel)))==unit[:2])
                        if (whole or use_span) and saved is not None:
                            entry['detected_spikes']=len(saved.times)
                            entry['selected_cluster']=saved.selected+1
                            entry['selected_cluster_spikes']=len(saved.spike_times)
                            entry['crop_basis']=entry['crop']['mode']
                        if current:
                            _,_,decision,distinct,refractory,cardiac,evidence,notes,reviewed_at=unit
                            entry['single_unit_review']={'decision':decision,'distinct_waveforms':distinct,
                                'clear_3_ms_refractory':refractory,'cardiac_assessment':cardiac,
                                'cardiac_evidence':evidence,'notes':notes,'reviewed_at':reviewed_at}
                        entry['single_unit_analysis_ready']=bool(current and unit[2]=='accepted' and
                            entry['status'] in ('whole_recording','span_ready','crop_ready'))
                except (OSError,ValueError,KeyError,TypeError,struct.error) as error:
                    entry['recording_range_error']=str(error)
                    if entry['crop']['mode']=='span':entry['status']='span_unavailable'
                    entry['single_unit_analysis_ready']=False
                if path.suffix.lower() in ('.mpx','.plx') or good_selectors:
                    try:
                        source=(view.sources[0] if view is not None else
                                source_cache.source(path) if source_cache else reader.index_file(path))
                        def channel_entry(channel_id, definition):
                            return {'channel':definition['name'],
                                    'channel_key':[definition['name'],channel_id,definition['fs'],
                                                   definition['amp'],definition['gain']]}
                        if path.suffix.lower()=='.plx':
                            entry['channel_labels']=[{**channel_entry(channel_id,definition),
                                'label':saved_labels[selector]}
                                for channel_id,definition in source.definitions.items()
                                if definition.get('sample_count',0)>0
                                if (selector:=self.flags.channel_selector((definition['name'],channel_id,
                                    definition['fs'],definition['amp'],definition['gain']))) in saved_labels]
                        if path.suffix.lower() in ('.mpx','.plx'):
                            entry['spike_channels']=[channel_entry(channel_id,definition)
                                for channel_id,definition in source.definitions.items()
                                if ((path.suffix.lower()=='.mpx' and re.match(r'^c?spk(?:[_ /-]*\d|[_ /-]|$)',definition['name'],re.I))
                                    or (path.suffix.lower()=='.plx' and role_for_key(
                                        (definition['name'],channel_id,definition['fs'],definition['amp'],definition['gain']),
                                        saved_labels)=='Spike'))
                                and definition['fs']>=reader.MIN_FS
                                and definition.get('sample_count',0)>0]
                            if entry['spike_channel'] is None and entry['spike_channels']:
                                entry['spike_channel']=entry['spike_channels'][0]['channel_key']
                        if good_selectors:
                            entry['good_ecog_channels']=[channel_entry(channel_id,definition)
                                for channel_id,definition in source.definitions.items()
                                if ((path.suffix.lower()=='.plx' and role_for_key(
                                        (definition['name'],channel_id,definition['fs'],definition['amp'],definition['gain']),
                                        saved_labels)=='ECoG') or
                                    (path.suffix.lower()!='.plx' and re.search('ecog',definition['name'],re.I)))
                                and definition.get('sample_count',0)>0
                                and self.flags.channel_selector((definition['name'],channel_id,
                                    definition['fs'],definition['amp'],definition['gain'])) in good_selectors]
                    except (OSError,ValueError,KeyError,TypeError,struct.error) as error:
                        entry['channel_index_error']=str(error)
                if entry['crop']['mode']=='span' and entry['crop']['interval_seconds'] is None:
                    entry['status']='span_unavailable'
                    entry['single_unit_analysis_ready']=False
                if entry['crop']['mode']=='span' and row:
                    interval=entry['crop']['interval_seconds']
                    selected_span=RecordingSpan(interval['start'],interval['end']) if interval else None
                    for segment in entry['emg_tremor_segments']:
                        segment['intervals_seconds']=(clipped_intervals(segment['intervals_seconds'],selected_span)
                                                      if selected_span else [])
                # Every span with its type. emg_tremor_segments keeps its [start, end] movement intervals.
                for segment in entry['emg_tremor_segments']:
                    intervals=segment['intervals_seconds']
                    entry['emg_spans'].append({'channel':segment['channel'],'channel_key':segment['channel_key'],
                        'spans':[{'start':a,'end':b,'type':kind[0] if kind else None} for a,b,*kind in intervals]})
                    segment['intervals_seconds']=[[a,b] for a,b,*kind in intervals if kind!=['rest']]
                recordings.append(entry)
        return {'format':'viz-test-good-channels-v3','recordings':recordings}
