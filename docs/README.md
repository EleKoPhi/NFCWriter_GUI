# NFCWriter — Entwickleranleitung

## Überblick

NFCWriter ist ein dreischichtiges System für NFC-basiertes Kaffee-Kreditmanagement in einem Büroumfeld.

```
┌──────────────────────┐       USB/Serial       ┌─────────────────────────┐
│   NFCWriter_GUI      │ ─────────────────────► │  NFCWriter_Terminal     │
│   Python / PyQt5     │ ◄───────────────────── │  ESP8266 (D1 Mini)      │
│   Windows-Desktop    │   Textprotokoll         │  NFC-Reader (MFRC522)   │
└──────────────────────┘                         └──────────┬──────────────┘
                                                            │  WiFi / HTTP
                                                            ▼
                                                 ┌─────────────────────────┐
                                                 │  NFCWriter_MillControl  │
                                                 │  ESP32 (NodeMCU-32S)    │
                                                 │  Kaffeemühle + OLED     │
                                                 └─────────────────────────┘
```

---

## Komponente 1 — NFCWriter_GUI

### Zweck
Desktop-Anwendung für Kartenmanagement, Buchhaltung und Mühlenprotokoll-Auswertung.

### Technologie
- Python 3, PyQt5
- SQLite (`data/cards.sqlite3`) als lokale Datenbank
- JSON-Konfiguration (`data/terminal_config.json`)
- PlatformIO-Build ist nicht notwendig; direkt mit `python main.py` starten

### Verzeichnisstruktur

```
NFCWriter_GUI/
├── main.py                  Einstiegspunkt (startet ApplicationWindow)
├── src/
│   ├── app.py               Haupt-Fensterklasse (ApplicationWindow + Mixin-Kette)
│   ├── terminal.py          CardReader – serielle Kommunikation + SQLite-Backend
│   ├── protocol_utils.py    Serialisierung/Deserialisierung des Drahtprotokolls
│   ├── config.py            Pfade, DEFAULT_TERMINAL_CONFIG, JSON-Persistenz
│   ├── ui_helpers.py        Wiederverwendbare Qt-Widgets und Hilfsfunktionen
│   ├── paypal_import.py     CSV/TAB-Parser und Matching für PayPal-Exporte
│   ├── version.py           APP_VERSION, APP_NAME, SYNC_SCHEMA_VERSION
│   └── dialogs/
│       ├── accounting_dialogs.py  Monatsabrechnung, Abschluss, Statistik
│       ├── analyse_dialogs.py     Analyse & Logs (Tabs: Übersicht, Historie,
│       │                          Mill-Auslesungen, Plausibilisierung)
│       └── paypal_dialogs.py      PayPal-Import-Assistent
├── gui/
│   ├── GUI.ui               Qt Designer Quelldatei
│   └── GUI.py               Generiert aus GUI.ui (nicht manuell bearbeiten)
├── data/
│   ├── cards.sqlite3        Lokale Laufzeit-Datenbank
│   └── terminal_config.json Lokale Konfiguration
└── tests/
    └── ...                  Unit-Tests (python -m unittest discover -s tests)
```

### Klassenarchitektur

`ApplicationWindow` erbt von vier Klassen per Mixin-Kette:

```
ApplicationWindow
  ├── AccountingDialogsMixin   (accounting_dialogs.py)
  ├── PayPalDialogsMixin       (paypal_dialogs.py)
  ├── AnalyseDialogsMixin      (analyse_dialogs.py)
  └── QMainWindow
```

### Modul: terminal.py (CardReader)

`CardReader` ist der Kern des Backends. Er läuft als Daemon-Thread und verwaltet:

| Verantwortlichkeit | Details |
|---|---|
| Serielle Verbindung | Auto-Scan aller COM-Ports, bevorzugt letzten bekannten Port |
| Kartenprotokoll | `ping/pong`, `CARD\|id\|credit\|uid`, `WriteCreditV2`, `ResetCreditV2`, `InitV2` |
| SQLite-Backend | Tabellen: `cards`, `topups`, `mill_consumption`, `mill_resets`, `monthly_closings` |
| Mühlen-Bridge | HTTP-Abruf über Terminal-Firmware (`fetch_mill_logs`) |
| Buchhaltungslogik | `get_monthly_accounting_overview`, `get_monthly_period`, `get_card_pending_topup_balance` |
| Sync | JSON-Bundle-Export/Import über Netzwerkordner |

### Modul: protocol_utils.py

Definiert das Drahtprotokoll zwischen GUI und Terminal-Firmware:

| Kommando | Format | Richtung |
|---|---|---|
| Ping | `ping` | GUI → Terminal |
| Pong | `pong` | Terminal → GUI |
| Karteninfo | `CARD\|<id>\|<credit>\|<uid_hex>` | Terminal → GUI |
| Credit schreiben | `WriteCreditV2\|<uid_hex>\|<credit>` | GUI → Terminal |
| Seite initialisieren | `InitV2\|<timeout_ms>` | GUI → Terminal |
| Seite zurücksetzen | `ResetCreditV2\|<uid_hex>` | GUI → Terminal |
| Mill-Config setzen | `SetMillConfigV2\|<ssid_hex>\|<pw_hex>\|<key_hex>` | GUI → Terminal |

Felder mit `V2`-Suffix sind hex-kodierte Strings (`encode_hex_field`) zum Schutz vor Sonderzeichen.

### SQLite-Schema (Auszug)

```sql
cards(card_id, card_name, created_at)
topups(id, card_id, amount, credit_delta, credit_after, topup_type,
       account_delta, note, sync_origin_terminal, sync_origin_id, created_at)
mill_consumption(id, batch_id, card_id, net_consumption, latest_credit, imported_at)
monthly_closings(id, month, closed_at, operator, snapshot_json)
```

`topup_type` Werte: `Normal`, `Vorkasse`, `Kredit`, `Service`, `PayPal`, `Korrektur`, `Transfer`

`account_delta` Vorzeichen-Konvention:
- **Vorkasse**: positiv (Guthaben)
- **Kredit**: negativ (Schuld)
- Restbetrag bei Kredit-Aufladung: wird als separater `Vorkasse`-Eintrag gespeichert → erscheint beim nächsten Aufladen als Pending Balance

### ui_helpers.py

Alle Hilfsfunktionen sind `_`-prefixed und werden von `import *` **nicht** exportiert. Expliziter Import erforderlich:

```python
from .ui_helpers import _BackgroundSyncSignals, _make_table_view, ...
```

---

## Komponente 2 — NFCWriter_Terminal

### Zweck
ESP8266-Firmware als serielle Brücke zwischen GUI und NFC-Karte sowie als HTTP-Client zur MillControl.

### Hardware
- Board: D1 Mini (ESP8266)
- NFC-Reader: MFRC522 auf Pins D2 (SS), D4 (RST)
- Arbeitsseite: `WORK_PAGE = 0x13` (konfigurierbar)
- EEPROM: 96 Byte (SSID 0–31, Passwort 32–63, Auth-Key 64–95)

### Serielles Protokoll (115200 Baud)

| Kommando (von GUI) | Antwort | Bedeutung |
|---|---|---|
| `ping` | `pong` | Verbindungstest |
| `Noop` | — | Leitungsbereinigung |
| `ReadCard` | `CARD\|id\|credit\|uid` | Karte lesen |
| `WriteCreditV2\|uid\|n` | `Write OK!` / `ERR\|...` | Credit schreiben |
| `ResetCreditV2\|uid` | `Write OK!` / `ERR\|...` | Seite zurücksetzen |
| `InitV2\|ms` | `Write OK!` / `ERR\|...` | Seite initialisieren |
| `SetMillConfigV2\|...` | `OK` | Mill-WiFi-Credentials in EEPROM |
| `FetchMillLogs` | mehrzeilig + `MILL_LOG_END` | Mühlen-Logs abrufen |

### EEPROM-Schreibschutz
`EEPROM.commit()` wird **nur** beim expliziten Setzen der Mill-Credentials aufgerufen. Niemals beim Log-Abruf, Reconnect oder `ping`.

---

## Komponente 3 — NFCWriter_MillControl

### Zweck
ESP32-Firmware für die Kaffeemühle: steuert den Mahlvorgang, liest NFC-Karten, verwaltet Kreditabbuchungen, speichert Logs auf LittleFS und stellt einen HTTP-API-Server bereit.

### Hardware
- Board: NodeMCU-32S
- OLED: 128×64 I²C Display
- NFC: MFRC522
- Relay: Mühlenschalter

### Hauptmodule

| Datei | Verantwortlichkeit |
|---|---|
| `Controller.cpp` | Zustandsmaschine (Idle, WaitCard, CheckCard, Grind, …) |
| `LogManager.cpp` | Append-only Transaktionslog auf LittleFS (`/cardlog.csv`) |
| `MillWiFi.cpp` | WiFi-AP + HTTP-Server (Log-Abruf, Reset, Status) |
| `UserHandler.cpp` | NVS-basierte Nutzerkonfiguration und Timing-Einstellungen |
| `Drawer.cpp` | OLED-Rendering |

### HTTP-API (erreichbar über Terminal-Firmware)

| Endpoint | Methode | Funktion |
|---|---|---|
| `/logs` | GET | Mühlen-Transaktionslog abrufen |
| `/reset_logs` | POST | Log auf Gerät löschen |
| `/status` | GET | Gerätestatus |

### Flash-Lebensdauer
Designziel: 10 Jahre bei ~50 Transaktionen/Werktag.
- Log ist append-only (~1,3 MB über 10 Jahre)
- `CARDSTATE_FILE` schreibsensitiv — kein Rewrite pro Transaktion
- `WiFi.persistent(false)` verhindert SDK-seitige Flash-Schreibvorgänge

---

## Build & Run

```powershell
# GUI starten
cd NFCWriter_GUI
python main.py

# GUI-Tests
python -m unittest discover -s tests

# Terminal-Firmware
cd NFCWriter_Terminal
platformio run -t upload
platformio device monitor -b 115200

# MillControl-Firmware
cd NFCWriter_MillControl
platformio run -e nodemcu-32s_128x64_debug
platformio run -t upload
platformio device monitor -b 9600
```

---

## Weiterführend

- Zustandsmaschine MillControl: [docs/state_machine.md](../../NFCWriter_MillControl/docs/state_machine.md)
- Anwenderdokumentation GUI: [ANWENDERDOKU.md](ANWENDERDOKU.md)
- Workspace-weite Regeln: [AGENTS.md](../../AGENTS.md)
