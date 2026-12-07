"""Clinical summary for the selected patient, read from a local file that is never exported or committed."""

import json
from html import escape

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QLabel, QVBoxLayout

import library_paths


def load():
    try:
        data = json.loads((library_paths.TEST_SUPPORT / 'clinical-data.json').read_text(encoding='utf-8'))
        return data['patients'] if data.get('version') == 1 else {}
    except (OSError, ValueError, KeyError, AttributeError):
        return {}


def summary(record):
    """Label and value for each line of the window. Values missing from the database read Not recorded."""
    years = lambda value: None if value is None else f'{value} years'
    scores = record['updrs3_off']
    rows = [('Diagnosis', record['diagnosis']), ('Target', record['target']),
            ('Sex', {'M': 'Male', 'F': 'Female'}.get(record['sex'], record['sex'])),
            ('Age at surgery', years(record['age_at_surgery'])), ('Disease duration', years(record['disease_duration'])),
            (f'{record["scale"] or "UPDRS"}-III OFF total', scores['total'])]
    if scores['total'] is not None:
        rows += [(name.capitalize(), scores[name]) for name in ('tremor', 'rigidity', 'bradykinesia', 'axial')]
        if record['exam']:rows.append(('Exam', record['exam']))
    if record['notes']:rows.append(('Notes', record['notes']))
    return [(label, 'Not recorded' if value is None else str(value)) for label, value in rows]


class ClinicalDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        layout = QVBoxLayout(self);self.text = QLabel();self.text.setWordWrap(True);self.text.setMinimumWidth(380)
        self.text.setTextFormat(Qt.RichText);self.text.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.text.setAlignment(Qt.AlignTop);layout.addWidget(self.text)

    def show_patient(self, name):
        self.setWindowTitle(f'Clinical data · {name}')
        record = load().get(name)
        if record is None:
            self.text.setText(f'<h3>{escape(name)}</h3>No clinical data for this patient.')
        else:
            rows = ''.join(f'<tr><td style="color:#5F6672;padding:3px 18px 3px 0;white-space:nowrap">{escape(label)}</td>'
                           f'<td style="padding:3px 0">{escape(value)}</td></tr>' for label, value in summary(record))
            other = '' if record['database_id'] == name else f'<p>Listed as {escape(record["database_id"])} in the clinical spreadsheet.</p>'
            self.text.setText(f'<h3>{escape(name)}</h3>{other}<table>{rows}</table>')
        self.adjustSize()
