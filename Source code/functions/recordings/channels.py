from dataclasses import dataclass
import json
import math
import re

from functions.recordings import reader
from functions.saving.ratings import RecordingFlags


ROLES = ('Spike', 'ECoG', 'EMG', 'Other')


def is_plx(view):
    return bool(view and view.sources and all(source.path.suffix.lower() == '.plx' for source in view.sources))


def inferred_role_name(name, fs):
    if re.search('ecog', name, re.I):
        return 'ECoG'
    if re.search('emg', name, re.I):
        return 'EMG'
    return 'Spike' if reader.is_neural(name, fs) else 'Other'


def role_for(channel, saved):
    return role_for_key(channel.key, saved)


def role_for_key(key, saved):
    key = tuple(key)
    if key in saved:
        return saved[key]
    selector = RecordingFlags.channel_selector(key)
    if selector in saved:
        return saved[selector]
    name, _, fs, *_ = key
    return inferred_role_name(name, fs)


def packed(selector):
    return json.dumps(selector, ensure_ascii=False, separators=(',', ':'))


class ChannelRoleStore:
    def __init__(self, flags):
        self.flags = flags

    def ensure(self, connection):
        with connection:
            connection.execute('''CREATE TABLE IF NOT EXISTS patient_channel_labels (
            patient_key TEXT NOT NULL,
            channel_selector TEXT NOT NULL,
            label TEXT NOT NULL CHECK (label IN ('Spike','ECoG','EMG','Other')),
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (patient_key,channel_selector)
        )''')
            connection.execute('''CREATE TABLE IF NOT EXISTS channel_label_migrations (
                name TEXT PRIMARY KEY, applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)''')
            if connection.execute("SELECT 1 FROM channel_label_migrations WHERE name='patient_labels_v1'").fetchone():
                return
            if connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='recording_channel_labels'").fetchone():
                self.copy_recording_labels(connection)
            connection.execute("INSERT INTO channel_label_migrations (name) VALUES ('patient_labels_v1')")

    def copy_recording_labels(self, connection):
        rows = connection.execute('''SELECT source_files,channel_key,label,updated_at
            FROM recording_channel_labels ORDER BY updated_at,recording_id,channel_key''')
        for sources, channel, label, updated in rows:
            patient = self.flags.patient_scope(json.loads(sources))
            selector = self.flags.channel_selector(tuple(json.loads(channel)))
            connection.execute('''INSERT INTO patient_channel_labels
                (patient_key,channel_selector,label,updated_at) VALUES (?,?,?,?)
                ON CONFLICT(patient_key,channel_selector) DO UPDATE SET
                label=excluded.label,updated_at=excluded.updated_at''', (patient, packed(selector), label, updated))

    def load(self, view):
        if not is_plx(view) or (self.flags.connection is None and not self.flags.path.exists()):
            return {}
        connection = self.flags.connect()
        self.ensure(connection)
        patient = self.flags.channel_patient(view)
        by_selector = {tuple(json.loads(selector)): label for selector, label in connection.execute(
            'SELECT channel_selector,label FROM patient_channel_labels WHERE patient_key=?', (patient,))}
        return {channel.key: by_selector[selector] for channel in reader.channel_options(view)
                if (selector := self.flags.channel_selector(channel.key)) in by_selector}

    def save(self, view, assignments):
        if not is_plx(view):
            raise ValueError('Channel labels are available for PLX recordings only')
        available = {channel.key for channel in reader.channel_options(view)}
        if any(tuple(key) not in available or label not in ROLES for key, label in assignments.items()):
            raise ValueError('The channel list changed; reopen this recording before saving labels')
        choices = {}
        for key, label in assignments.items():
            selector = self.flags.channel_selector(tuple(key))
            if selector in choices and choices[selector] != label:
                raise ValueError('Channels with the same name need the same patient-wide label')
            choices[selector] = label
        patient = self.flags.channel_patient(view)
        connection = self.flags.connect()
        self.ensure(connection)
        with connection:
            connection.executemany('''INSERT INTO patient_channel_labels
                (patient_key,channel_selector,label) VALUES (?,?,?)
                ON CONFLICT(patient_key,channel_selector) DO UPDATE SET
                label=excluded.label,updated_at=CURRENT_TIMESTAMP''',
                [(patient, packed(selector), label) for selector, label in choices.items()])

    def all_labels(self):
        if self.flags.connection is None and not self.flags.path.exists():
            return {}
        connection = self.flags.connect()
        self.ensure(connection)
        result = {}
        for patient, selector, label in connection.execute(
                'SELECT patient_key,channel_selector,label FROM patient_channel_labels'):
            result.setdefault(patient, {})[tuple(json.loads(selector))] = label
        return result


DEFAULT_MICROVOLTS_PER_COUNT = 1_250_000 / 2**15


@dataclass(frozen=True)
class Calibration:
    microvolts_per_count: float | None
    detail: str


def voltage_calibration(channel):
    unknown = Calibration(None, 'Voltage calibration unavailable. Values are native ADC samples, not microvolts.')
    if channel is None or not hasattr(channel, 'key'):
        return unknown
    sources = [p.source for p in channel.parts] + [s for s, _ in channel.pending]
    factors = []
    seen = set()
    for source in sources:
        if source.path in seen:
            continue
        seen.add(source.path)
        definition = source.definitions.get(channel.key[1], {})
        version = definition.get('format_version')
        if version == 3:
            return Calibration(None, 'Legacy MAP: electrode voltage calibration is unavailable. '
                               'The amplitude field is not the MPX ADC resolution. Values are native ADC samples; '
                               'the acquisition calibration is required to convert them to microvolts.')
        if version != 4:
            return unknown
        try:
            resolution, gain = float(definition['amp']), float(definition['gain']) / 100
        except (KeyError, TypeError, ValueError):
            return unknown
        if not math.isfinite(resolution) or resolution < 0 or not math.isfinite(gain) or gain <= 0:
            return Calibration(None, 'Missing or invalid ADC resolution / total gain. '
                               'Values are native ADC samples; voltage calibration is unavailable.')
        if resolution <= 5:
            resolution = DEFAULT_MICROVOLTS_PER_COUNT
        factors.append(resolution / gain)
    if not factors or any(not math.isclose(value, factors[0], rel_tol=1e-9) for value in factors):
        return unknown
    factor = factors[0]
    return Calibration(factor, f'Input voltage: {factor:.9g} µV per ADC sample '
                       '(ADC resolution ÷ total channel gain).')


def set_voltage_axis(plot, channel, *, filtered=False):
    calibration = voltage_calibration(channel)
    axis = plot.getAxis('left')
    axis.enableAutoSIPrefix(False)
    factor = calibration.microvolts_per_count
    axis.setScale(factor if factor is not None else 1.0)
    if factor is None:
        plot.setLabel('left', 'Uncalibrated', units='')
    else:
        plot.setLabel('left', 'Filtered voltage' if filtered else 'Voltage', units='µV')
    axis.setToolTip(calibration.detail)
    return calibration
