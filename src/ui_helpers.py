import sys
from pathlib import Path

from PyQt5 import QtWidgets, QtGui, QtCore


# ──────────────────────────────────────────────────────────────────────────────
# Sortable / filterable table helpers
# ──────────────────────────────────────────────────────────────────────────────

class _NumericSortProxy(QtCore.QSortFilterProxyModel):
    """Proxy model that sorts numerically when possible, otherwise alphabetically."""

    def lessThan(self, left, right):
        left_data = left.data(QtCore.Qt.DisplayRole)
        right_data = right.data(QtCore.Qt.DisplayRole)
        try:
            return float(left_data) < float(right_data)
        except (ValueError, TypeError):
            return str(left_data or "").lower() < str(right_data or "").lower()


class _BackgroundSyncSignals(QtCore.QObject):
    finished = QtCore.pyqtSignal(dict, str)


def _make_item(text, tooltip=None):
    """Create a non-editable QStandardItem."""
    item = QtGui.QStandardItem(str(text))
    item.setEditable(False)
    if tooltip:
        item.setToolTip(str(tooltip))
    return item


def _make_table_widget_item(text, tooltip=None):
    """Create a non-editable QTableWidgetItem."""
    item = QtWidgets.QTableWidgetItem(str(text))
    item.setFlags(item.flags() & ~QtCore.Qt.ItemIsEditable)
    if tooltip:
        item.setToolTip(str(tooltip))
    return item


HEADER_TOOLTIPS = {
    "ID": "Interne Kennung des Eintrags",
    "Zeitpunkt": "Zeitpunkt der Buchung oder des Eintrags",
    "Änderung": "Art der Änderung",
    "Details": "Details zur Änderung",
    "Karten-ID": "Eindeutige Kartenkennung",
    "Name": "Name des Nutzers",
    "Nutzer": "Zugeordneter Nutzer",
    "Tarif": "Zugeordneter Kaffeetarif",
    "Startsaldo": "Kontostand vor dem betrachteten Zeitraum",
    "Buchungen": "Summe aller Zahlungen und Aufladungsbuchungen",
    "Abbuchungen": "Abbuchungen im gewählten Zeitraum",
    "Aufladungen": "Aufladungen und Einzahlungen im gewählten Zeitraum",
    "Verbrauch (Cr.)": "Verbrauchte Credits",
    "Verbrauch (EUR)": "Euro-Gegenwert der verbrauchten Credits",
    "Verbr. Credits": "Verbrauchte Credits",
    "Verbr. EUR": "Euro-Gegenwert der verbrauchten Credits",
    "Verbl. Credits": "Verbleibende Credits",
    "Verbl. EUR": "Euro-Gegenwert der verbleibenden Credits",
    "Verf. Credits": "Verfügbare Credits laut letztem bekannten Stand",
    "Kontostand": "Aktueller Kontostand",
    "Preis/Kaffee": "Preis pro Kaffee / Credit",
    "Letzte Aktivität": "Letzte bekannte Aktivität",
    "Kreuze Jahr": "Verbrauchte Credits im ausgewählten Jahr",
    "Rang Jahr": "Rang im ausgewählten Jahr, wenn aktiv",
    "Aktive Nutzer": "Anzahl aktiver Nutzer im ausgewählten Jahr",
    "Kreuze gesamt": "Gesamtsumme verbrauchter Credits pro Nutzer",
    "Rang Gesamt": "Gesamtrang nach verbrauchten Credits",
    "Nutzer gesamt": "Anzahl Kaffeenutzer gesamt",
    "Guthaben": "Positive Kontostände",
    "Ausstände": "Negative Kontostände als offene Ausstände",
    "Einsparung ggü. Dallmayr": "Einsparung gegenüber Dallmayr Espresso",
    "Name / Zahler": "PayPal-Zahlername",
    "E-Mail": "PayPal-Absender-E-Mail-Adresse",
    "Betrag": "Betrag",
    "Datum": "Datum der Buchung",
    "Betreff": "PayPal-Betreff oder Hinweis",
    "Betreff / Hinweis": "PayPal-Betreff oder Hinweis",
    "Vorschlag": "Automatischer Zuordnungsvorschlag",
    "Übernehmen": "Auswahl, ob die Buchung übernommen wird",
    "Zahler": "PayPal-Zahlername",
    "Letztes Guthaben": "Zuletzt bekannter Karten-Creditstand",
    "Stand danach": "Karten-Creditstand nach der Buchung",
    "Typ": "Buchungsart",
    "Notiz": "Notiz zur Buchung",
    "Mill Guth.": "Von der Mühle zuletzt gemeldetes Kartenguthaben",
    "Abbuch.": "Von der Mühle gezählte Abbuchungen",
    "Erstatt.": "Von der Mühle gezählte Erstattungen",
    "Netto": "Netto-Verbrauch der Mühle: Abbuchungen minus Erstattungen",
    "Import": "Importzeitpunkt der Auslesung",
    "Batch": "Kennung des Auslesungs-Batches",
    "Delta Abbuch.": "Abbuchungsdifferenz im gewählten Zeitraum",
    "Delta Erstatt.": "Erstattungsdifferenz im gewählten Zeitraum",
    "Delta Netto": "Netto-Verbrauchsdifferenz im gewählten Zeitraum",
    "Bis Import": "End-Importzeitpunkt des Delta-Vergleichs",
    "Bis Batch": "End-Batch des Delta-Vergleichs",
    "Status": "Plausibilisierungsstatus",
    "Hinweis": "Hinweis zur Plausibilisierung",
    "Reset": "Guthabenstand zum letzten Reset",
    "Auflad.": "Seit Reset geladene Credits",
    "Delta +": "Seit Reset geladene Guthabenpunkte",
    "Rekonstr. Guth.": "Aus Reset, Aufladungen und Verbrauch rekonstruierter Guthabenstand",
    "Mill Netto": "Netto-Verbrauch laut Mühle",
    "Diff Import": "Differenz zum letzten Import",
    "Mill-Import": "Importzeitpunkt der Mühlendaten",
}


def _set_model_headers(model, headers, tooltips=None):
    """Set model headers and attach expanded header tooltips."""
    model.setHorizontalHeaderLabels([str(header) for header in headers])
    tooltip_map = dict(HEADER_TOOLTIPS)
    if isinstance(tooltips, dict):
        tooltip_map.update(tooltips)
    for column, header in enumerate(headers):
        item = model.horizontalHeaderItem(column)
        if item is not None:
            item.setToolTip(str(tooltip_map.get(str(header), str(header))))


def _set_table_widget_headers(table, headers, tooltips=None):
    """Set QTableWidget headers and attach expanded header tooltips."""
    table.setHorizontalHeaderLabels([str(header) for header in headers])
    tooltip_map = dict(HEADER_TOOLTIPS)
    if isinstance(tooltips, dict):
        tooltip_map.update(tooltips)
    for column, header in enumerate(headers):
        item = table.horizontalHeaderItem(column)
        if item is not None:
            item.setToolTip(str(tooltip_map.get(str(header), str(header))))


def _make_filter_row(placeholder="Suchen…"):
    """Return (QHBoxLayout, QLineEdit) for a search bar above a table."""
    row = QtWidgets.QHBoxLayout()
    lbl = QtWidgets.QLabel("Suche:")
    lbl.setStyleSheet("font-weight: 600; color: #6b3a2a; background: transparent;")
    edit = QtWidgets.QLineEdit()
    edit.setPlaceholderText(placeholder)
    edit.setClearButtonEnabled(True)
    row.addWidget(lbl)
    row.addWidget(edit)
    return row, edit


def _make_table_view():
    """Return a configured QTableView."""
    view = QtWidgets.QTableView()
    view.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
    view.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
    view.setAlternatingRowColors(True)
    view.setSortingEnabled(True)
    view.horizontalHeader().setStretchLastSection(True)
    view.verticalHeader().setVisible(False)
    view.setShowGrid(True)
    return view


def _make_proxy(model):
    """Create a case-insensitive all-column numeric-aware sort proxy."""
    proxy = _NumericSortProxy()
    proxy.setSourceModel(model)
    proxy.setFilterCaseSensitivity(QtCore.Qt.CaseInsensitive)
    proxy.setFilterKeyColumn(-1)
    return proxy


def _style_primary_button(button):
    # Use the global QPushButton theme so action buttons match the Sync/Backup footer.
    button.setStyleSheet("")


def _style_secondary_button(button):
    button.setStyleSheet(
        "QPushButton { background-color: #f8fafc; color: #1f2937; border: 1px solid #cbd5e1; "
        "border-radius: 8px; padding: 6px 10px; font-weight: 600; font-size: 10pt; }"
        "QPushButton:hover { background-color: #eef2f7; }"
        "QPushButton:pressed { background-color: #e5e7eb; }"
        "QPushButton:disabled { background-color: #f3f4f6; color: #9ca3af; border-color: #e5e7eb; }"
    )


def _make_vertical_separator():
    line = QtWidgets.QFrame()
    line.setFrameShape(QtWidgets.QFrame.VLine)
    line.setFrameShadow(QtWidgets.QFrame.Plain)
    line.setStyleSheet("color: #d8e0ea; background: transparent;")
    line.setFixedWidth(10)
    return line


def _asset_path(*parts):
    base_dir = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
    return base_dir.joinpath(*parts)


def _make_espresso_mark_widget(parent=None):
    asset_path = _asset_path("assets", "espresso_mark.png")
    pixmap = QtGui.QPixmap(str(asset_path))
    if pixmap.isNull():
        return EspressoMarkWidget(parent)

    label = QtWidgets.QLabel(parent)
    label.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents, True)
    label.setFocusPolicy(QtCore.Qt.NoFocus)
    label.setFixedSize(125, 86)
    label.setAlignment(QtCore.Qt.AlignCenter)
    label.setPixmap(
        pixmap.scaled(
            92,
            92,
            QtCore.Qt.KeepAspectRatio,
            QtCore.Qt.SmoothTransformation,
        )
    )
    return label


class EspressoMarkWidget(QtWidgets.QWidget):
    """Small decorative espresso mark drawn without external image assets."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(76, 58)
        self.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents, True)
        self.setFocusPolicy(QtCore.Qt.NoFocus)

    def sizeHint(self):
        return QtCore.QSize(76, 58)

    def paintEvent(self, event):
        del event
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.Antialiasing, True)

        rect = self.rect().adjusted(2, 2, -2, -2)
        brown = QtGui.QColor("#7a1b0c")
        pen = QtGui.QPen(brown, 3.0, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap, QtCore.Qt.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(QtCore.Qt.NoBrush)

        # Saucer sweep, based on the provided cup mark.
        saucer = QtGui.QPainterPath()
        saucer.moveTo(rect.left() + 9, rect.bottom() - 15)
        saucer.cubicTo(rect.left() - 1, rect.bottom() - 8, rect.left() + 13, rect.bottom() - 1, rect.left() + 31, rect.bottom() - 1)
        saucer.cubicTo(rect.left() + 45, rect.bottom(), rect.left() + 61, rect.bottom() - 4, rect.right() - 4, rect.bottom() - 10)
        painter.drawPath(saucer)

        # Cup bowl outline.
        cup = QtGui.QPainterPath()
        cup.moveTo(rect.left() + 16, rect.top() + 30)
        cup.cubicTo(rect.left() + 12, rect.top() + 39, rect.left() + 20, rect.bottom() - 6, rect.left() + 38, rect.bottom() - 7)
        cup.cubicTo(rect.left() + 54, rect.bottom() - 8, rect.left() + 60, rect.top() + 41, rect.left() + 56, rect.top() + 30)
        cup.cubicTo(rect.left() + 45, rect.top() + 26, rect.left() + 28, rect.top() + 27, rect.left() + 16, rect.top() + 30)
        painter.drawPath(cup)

        rim = QtGui.QPainterPath()
        rim.moveTo(rect.left() + 16, rect.top() + 30)
        rim.cubicTo(rect.left() + 27, rect.top() + 22, rect.left() + 45, rect.top() + 24, rect.left() + 56, rect.top() + 30)
        rim.cubicTo(rect.left() + 42, rect.top() + 29, rect.left() + 27, rect.top() + 37, rect.left() + 16, rect.top() + 30)
        painter.drawPath(rim)

        handle = QtGui.QPainterPath()
        handle.moveTo(rect.left() + 57, rect.top() + 32)
        handle.cubicTo(rect.right() - 1, rect.top() + 20, rect.right() + 2, rect.top() + 42, rect.left() + 56, rect.top() + 47)
        handle.moveTo(rect.left() + 59, rect.top() + 35)
        handle.cubicTo(rect.right() - 8, rect.top() + 29, rect.right() - 7, rect.top() + 41, rect.left() + 60, rect.top() + 43)
        painter.drawPath(handle)

        # Coffee bean emblem on cup.
        painter.setPen(QtCore.Qt.NoPen)
        painter.setBrush(brown)
        bean_rect = QtCore.QRectF(rect.left() + 30, rect.top() + 36, 16, 12)
        painter.drawEllipse(bean_rect)
        painter.setBrush(QtGui.QColor("#f4f7fb"))
        bean_curve = QtGui.QPainterPath()
        bean_curve.moveTo(bean_rect.left() + 2, bean_rect.center().y() + 2)
        bean_curve.cubicTo(bean_rect.left() + 7, bean_rect.bottom() - 1, bean_rect.right() - 5, bean_rect.top() + 1, bean_rect.right() - 1, bean_rect.center().y() - 1)
        bean_curve.cubicTo(bean_rect.right() - 5, bean_rect.top() + 5, bean_rect.left() + 8, bean_rect.bottom() + 2, bean_rect.left() + 2, bean_rect.center().y() + 2)
        painter.drawPath(bean_curve)

        painter.setBrush(brown)
        for x_offset, lean in ((31, -7), (41, 7)):
            steam = QtGui.QPainterPath()
            steam.moveTo(rect.left() + x_offset, rect.top() + 25)
            steam.cubicTo(rect.left() + x_offset + lean, rect.top() + 16, rect.left() + x_offset + lean, rect.top() + 11, rect.left() + x_offset + 1, rect.top() + 3)
            steam.cubicTo(rect.left() + x_offset + 9, rect.top() + 12, rect.left() + x_offset + 2, rect.top() + 17, rect.left() + x_offset + 4, rect.top() + 26)
            painter.drawPath(steam)

        painter.end()
