"""Trusted Viz annotation schemas. Never execute schema supplied by a share file."""

SCHEMA = {'channel_label_migrations': 'CREATE TABLE channel_label_migrations (\n'
                             '                name TEXT PRIMARY KEY, applied_at TEXT NOT NULL DEFAULT '
                             'CURRENT_TIMESTAMP)',
 'crop_reviews': 'CREATE TABLE crop_reviews (\n'
                 '            recording_id TEXT PRIMARY KEY,\n'
                 '            source_files TEXT NOT NULL,\n'
                 '            patient TEXT NOT NULL,\n'
                 '            spike_channel TEXT,\n'
                 '            crop_start REAL,\n'
                 '            crop_end REAL,\n'
                 '            detected_spikes INTEGER NOT NULL DEFAULT 0,\n'
                 '            sort_updated_at TEXT,\n'
                 "            tremors TEXT NOT NULL DEFAULT '{}',\n"
                 "            good_ecog TEXT NOT NULL DEFAULT '[]',\n"
                 '            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP\n'
                 '        , selected_cluster INTEGER, selected_cluster_spikes INTEGER, crop_basis TEXT NOT '
                 "NULL DEFAULT 'all_detected', requested_spikes INTEGER)",
 'neuron_notes': 'CREATE TABLE neuron_notes (\n'
                 '                recording_id TEXT PRIMARY KEY,\n'
                 '                source_files TEXT NOT NULL,\n'
                 '                note TEXT NOT NULL,\n'
                 '                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP\n'
                 '            )',
 'patient_channel_labels': 'CREATE TABLE patient_channel_labels (\n'
                           '            patient_key TEXT NOT NULL,\n'
                           '            channel_selector TEXT NOT NULL,\n'
                           '            label TEXT NOT NULL CHECK (label IN '
                           "('Spike','ECoG','EMG','Other')),\n"
                           '            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,\n'
                           '            PRIMARY KEY (patient_key,channel_selector)\n'
                           '        )',
 'patient_channel_modes': 'CREATE TABLE patient_channel_modes (\n'
                          '                    patient_key TEXT PRIMARY KEY,\n'
                          '                    automatic INTEGER NOT NULL CHECK (automatic IN (0, 1))\n'
                          '                )',
 'patient_channels': 'CREATE TABLE patient_channels (\n'
                     '                    patient_key TEXT PRIMARY KEY,\n'
                     '                    channel_selectors TEXT NOT NULL,\n'
                     '                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP\n'
                     '                )',
 'patient_good_ecog': 'CREATE TABLE patient_good_ecog (\n'
                      '            patient TEXT PRIMARY KEY,\n'
                      '            channel_selectors TEXT NOT NULL,\n'
                      '            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP\n'
                      '        )',
 'recording_channel_labels': 'CREATE TABLE recording_channel_labels (\n'
                             '            recording_id TEXT NOT NULL,\n'
                             '            source_files TEXT NOT NULL,\n'
                             '            channel_key TEXT NOT NULL,\n'
                             '            label TEXT NOT NULL CHECK (label IN '
                             "('Spike','ECoG','EMG','Other')),\n"
                             '            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,\n'
                             '            PRIMARY KEY (recording_id,channel_key)\n'
                             '        )',
 'recording_flag_history': 'CREATE TABLE recording_flag_history (\n'
                           '                    id INTEGER PRIMARY KEY AUTOINCREMENT,\n'
                           '                    recording_id TEXT NOT NULL,\n'
                           '                    patient TEXT NOT NULL,\n'
                           '                    recording TEXT NOT NULL,\n'
                           '                    old_good INTEGER,\n'
                           '                    new_good INTEGER NOT NULL CHECK (new_good IN (0, 1)),\n'
                           "                    changed_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%d "
                           "%H:%M:%f', 'now')),\n"
                           "                    origin TEXT NOT NULL DEFAULT 'app'\n"
                           '                )',
 'recording_flag_migrations': 'CREATE TABLE recording_flag_migrations (\n'
                              '            name TEXT PRIMARY KEY,applied_at TEXT NOT NULL DEFAULT '
                              'CURRENT_TIMESTAMP)',
 'recording_flags': 'CREATE TABLE recording_flags (\n'
                    '                    recording_id TEXT PRIMARY KEY,\n'
                    '                    patient TEXT NOT NULL,\n'
                    '                    recording TEXT NOT NULL,\n'
                    '                    source_files TEXT NOT NULL,\n'
                    '                    good INTEGER NOT NULL CHECK (good IN (0, 1)),\n'
                    '                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP\n'
                    '                )',
 'recording_spans': 'CREATE TABLE recording_spans (\n'
                    '                recording_id TEXT PRIMARY KEY,\n'
                    '                source_files TEXT NOT NULL,\n'
                    '                start_seconds REAL NOT NULL,\n'
                    '                end_seconds REAL NOT NULL,\n'
                    '                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,\n'
                    '                CHECK (start_seconds >= 0 AND end_seconds > start_seconds)\n'
                    '            )',
 'spike_features': 'CREATE TABLE spike_features (\n'
                   '                recording_id TEXT NOT NULL, channel_key TEXT NOT NULL, sort_token TEXT '
                   'NOT NULL,\n'
                   '                method TEXT NOT NULL, results TEXT NOT NULL,\n'
                   '                calculated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,\n'
                   '                PRIMARY KEY(recording_id,channel_key,sort_token,method))',
 'spike_sort_history': 'CREATE TABLE spike_sort_history (\n'
                       '                id INTEGER PRIMARY KEY AUTOINCREMENT,\n'
                       '                recording_id TEXT NOT NULL, channel_key TEXT NOT NULL, source_files '
                       'TEXT NOT NULL,\n'
                       '                source_signature TEXT NOT NULL, span_start REAL NOT NULL, span_end '
                       'REAL NOT NULL,\n'
                       '                sampling_rate REAL NOT NULL, selected_cluster INTEGER NOT NULL,\n'
                       '                parameters TEXT NOT NULL, events BLOB NOT NULL,\n'
                       "                applied_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%d "
                       "%H:%M:%f','now')), action TEXT NOT NULL DEFAULT 'apply')",
 'spike_sorts': 'CREATE TABLE spike_sorts (\n'
                '                recording_id TEXT NOT NULL, channel_key TEXT NOT NULL, source_files TEXT '
                'NOT NULL,\n'
                '                source_signature TEXT NOT NULL, span_start REAL NOT NULL, span_end REAL NOT '
                'NULL,\n'
                '                sampling_rate REAL NOT NULL, selected_cluster INTEGER NOT NULL,\n'
                '                parameters TEXT NOT NULL, events BLOB NOT NULL,\n'
                '                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, selected_spike_count '
                'INTEGER,\n'
                '                PRIMARY KEY (recording_id,channel_key))',
 'unit_acceptance': 'CREATE TABLE unit_acceptance (\n'
                    '            recording_id TEXT NOT NULL, channel_key TEXT NOT NULL,\n'
                    '            sort_updated_at TEXT NOT NULL, selected_cluster INTEGER NOT NULL,\n'
                    '            decision TEXT NOT NULL, distinct_waveforms INTEGER NOT NULL,\n'
                    '            clear_refractory INTEGER NOT NULL, cardiac TEXT NOT NULL,\n'
                    '            cardiac_evidence TEXT NOT NULL, notes TEXT NOT NULL,\n'
                    "            reviewed_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),\n"
                    '            PRIMARY KEY (recording_id, channel_key))',
 'viz_test_migrations': 'CREATE TABLE viz_test_migrations (name TEXT PRIMARY KEY, applied_at TEXT NOT NULL '
                        'DEFAULT CURRENT_TIMESTAMP)'}
