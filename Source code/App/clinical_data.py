"""Clinical summary for the selected patient, read from a local file. Exports include it. Git does not."""

import json
from html import escape

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QLabel, QVBoxLayout

import library_paths


def load():
    try:
        data = json.loads(library_paths.CLINICAL.read_text(encoding='utf-8'))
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
            self.text.setText(f'<h3>{escape(name)}</h3>No clinical data')
        else:
            rows = ''.join(f'<tr><td style="color:#636363;padding:3px 18px 3px 0;white-space:nowrap">{escape(label)}</td>'
                           f'<td style="padding:3px 0">{escape(value)}</td></tr>' for label, value in summary(record))
            other = '' if record['database_id'] == name else f'<p>Spreadsheet ID: {escape(record["database_id"])}</p>'
            self.text.setText(f'<h3>{escape(name)}</h3>{other}<table>{rows}</table>')
        if self.isWindow():self.adjustSize()

    def set_embedded(self, embedded):
        margin = 0 if embedded else 11
        self.layout().setContentsMargins(margin, margin, margin, margin)
        if not embedded:self.adjustSize()
