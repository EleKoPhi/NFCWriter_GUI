# AGENTS.md

## Zweck des Projekts

`NFCWriter_GUI` ist eine lokale PyQt5-Desktop-Anwendung zum Verwalten von NFC-Karten fuer eine Kaffee-/Guthaben-Umgebung.

Die GUI unterstuetzt insbesondere:
- Karten erkennen und anzeigen
- Karten initialisieren, aufladen und zuruecksetzen
- Namen fuer Karten lokal speichern
- Mill-Logs vom Terminal/der Muehle abrufen oder zuruecksetzen
- Lokale Plausibilisierung und Rekonstruktion von Guthaben
- CSV-Export aus Analyseansichten

## Tech-Stack

- Python
- PyQt5 fuer die Desktop-GUI
- `pyserial` fuer die serielle Kommunikation mit dem NFC-/Terminal-Geraet
- SQLite fuer lokale Persistenz
- `unittest` fuer bestehende Tests

## Einstiegspunkte

- `main.py`
  - Startpunkt der Anwendung
  - enthaelt `ApplicationWindow`
  - verbindet UI, Menues, Dialoge und Hintergrund-Thread fuer das Terminal
- `terminal.py`
  - Hardware-nahe Logik
  - serielle Kommunikation mit dem Terminal
  - lokale SQLite-Datenbank und Fachlogik fuer Mill-Logs/Plausibilisierung
- `protocol_utils.py`
  - Hilfsfunktionen fuer das serielle Protokoll
  - Aufbau/Parsing von Kommandos und Kartenantworten
- `config.py`
  - Laden/Speichern von `terminal_config.json`
  - Default-Werte fuer Preise und zuletzt genutzten COM-Port
- `GUI.ui`
  - Qt-Designer-Datei
- `GUI.py`
  - aus `GUI.ui` generierter Python-Code

## Wichtige Dateien und Daten

- `terminal_config.json`
  - wird lokal erzeugt
  - speichert Preise, Service-Bezeichnung und letzten erfolgreichen COM-Port
- `cards.sqlite3`
  - wird lokal erzeugt
  - enthaelt lokale Tabellen:
    - `cards`
    - `topups`
    - `mill_consumption`
    - `mill_resets`
- `ANWENDERDOKU.md`
  - Endnutzer-Dokumentation
- `tests/test_protocol_utils.py`
  - aktuell vorhandene automatisierte Tests fuer Protokoll-Helfer

## Anwendung starten

Typischer Start:

```powershell
python main.py
```

## Tests ausfuehren

```powershell
python -m unittest discover -s tests
```

## Architekturhinweise

- Die GUI startet in `main.py` ein `Terminal`-Objekt und einen Hintergrund-Thread fuer laufende Hardware-Kommunikation.
- Die Kommunikation mit dem Geraet laeuft ueber eine serielle Verbindung und ein textbasiertes Zeilenprotokoll.
- Protokoll-Strings wie `InitV2`, `WriteCreditV2`, `ResetCreditV2` und `SetMillConfigV2` werden in `protocol_utils.py` gebaut.
- Mill-Logs werden lokal importiert und in SQLite gespeichert; darauf bauen Analyse- und Plausibilisierungsdialoge auf.
- Die Anwendung versucht beim Start bzw. periodisch, das Terminal auf einem COM-Port zu finden. Der letzte funktionierende Port wird bevorzugt.

## Hinweise fuer KI-Assistenten

- Vor aenderungen an Hardware- oder Protokolllogik immer `terminal.py` und `protocol_utils.py` gemeinsam betrachten.
- `GUI.py` ist generierter Code. Bevorzuge Aenderungen in `GUI.ui` oder in `main.py`, wenn Verhalten/Styling nachtraeglich gesetzt wird.
- UI-Texte sind ueberwiegend deutsch. Neue sichtbare Texte sollten denselben Stil beibehalten.
- Das Projekt ist stark zustandsbehaftet: GUI, serielle Verbindung, Hintergrund-Thread und lokale SQLite-Daten greifen ineinander.
- Aenderungen an Datenbankschemata muessen migrationsfreundlich sein. Bestehende Tabellen werden in `Terminal.init_database()` defensiv erweitert.
- Hardware kann beim Entwickeln fehlen. Wenn moeglich, Logik so kapseln, dass sie ohne angeschlossenes Geraet testbar bleibt.
- Vorsicht bei "Cleanup"-Aenderungen: Loeschen lokaler Daten oder Reset-Kommandos koennen fachlich relevant sein.

## Aenderungsregeln

- Keine Protokoll-Kommandos oder Antwortformate aendern, ohne die Gegenstelle zu beruecksichtigen.
- Keine vorhandenen SQLite-Tabellen/Spalten stillschweigend entfernen oder umbenennen.
- Keine unaufgeforderten Aenderungen an persistenten Default-Werten fuer Mill-WLAN/Auth vornehmen.
- Bestehende CSV-Exporte, Menuepfade und Analysebegriffe moeglichst stabil halten.

## Empfehlenswerte Vorgehensweise bei neuen Tasks

1. Zuerst `README.md`, dieses `AGENTS.md` und die betroffene Kern-Datei lesen.
2. Fuer GUI-Aenderungen meist `main.py` plus `GUI.ui` pruefen.
3. Fuer Karten-/Terminalprobleme `terminal.py` plus `protocol_utils.py` lesen.
4. Nach Logik-Aenderungen mindestens `python -m unittest discover -s tests` ausfuehren.
5. Bei Hardware-nahen Aenderungen klar angeben, ob die Funktion nur statisch geprueft oder real getestet wurde.
