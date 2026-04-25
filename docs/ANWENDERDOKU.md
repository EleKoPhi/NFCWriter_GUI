# NFCWriter GUI — Anwenderdokumentation

## Inhalt

1. [Start und Verbindung](#start-und-verbindung)
2. [Aufladen & Credits](#aufladen--credits)
3. [Analyse](#analyse)
4. [Abrechnung](#abrechnung)
5. [Konfiguration](#konfiguration)

---

## Start und Verbindung

Beim Programmstart sucht die GUI automatisch nach dem Terminal-Gerät auf den vorhandenen COM-Ports.

- Der zuletzt erfolgreiche COM-Port wird bevorzugt zuerst getestet.
- Der aktuelle Verbindungsstatus ist unten im Statusbalken sichtbar (grüne Markierung „Terminal: COMx" bei Verbindung; während der Suche erscheint „Terminal: Suche COMx").
- Im Bereich **System** auf der rechten Seite des Hauptfensters steht der Button **Mühle abrufen**, der nach erfolgreicher Verbindung aktiv wird.

---

## Aufladen & Credits

### Karte aufladen

1. Karte auf den Leser legen — die Karte wird automatisch erkannt.
2. Im Bereich **Aufladung** den gewünschten Tarif wählen:
   - **Tarif 1** (Standard-Kaffeepreis)
   - **Tarif 2** (Ermäßigung)
   - **Service** (interne Sonderbuchung ohne Kreditabbuchung)
3. Den aufzuladenden Betrag in Euro eingeben.
4. **Aufladen** drücken.

### Bestätigungsdialog

Bevor die Aufladung auf die Karte geschrieben wird, erscheint ein Bestätigungsdialog mit einer Zusammenfassung:

| Zeile | Bedeutung |
|---|---|
| Betrag | Eingegeben Euro-Betrag |
| Credits | Umgerechnete Kreditpunkte, die auf die Karte geschrieben werden |
| Tarif | Verwendeter Preis pro Kaffee |
| Restbetrag (sofern sichtbar) | Verbleibender Euro-Betrag bei Kredit-Aufladung, der als Vorkasse vorgemerkt wird |

Der Bestätigungsdialog zeigt den Restbetrag in **gelber Kursivschrift**, wenn ein Restbetrag aus einer Kredit-Aufladung als Pending-Vorkasse vorgemerkt wird (siehe unten).

### Vorkasse vs. Kredit

**Vorkasse**: Geld wird zuerst eingezahlt, anschließend werden Credits aufgeladen.
- Buchung: positiver `account_delta` in der Datenbank
- Erscheint in der Abrechnung als Guthaben

**Kredit**: Credits werden sofort aufgeladen, Bezahlung erfolgt nachträglich.
- Buchung: negativer `account_delta` in der Datenbank
- Erscheint in der Abrechnung sofort als Schuld

### Pending Balance / Restguthaben-Übernahme

Wenn bei einer **Kredit-Aufladung** der eingegebene Euro-Betrag nicht exakt durch den Kaffeepreis teilbar ist, entsteht ein Restbetrag:

- Beispiel: 5,00 € bei einem Preis von 0,40 €/Kaffee ergibt 12 Credits (= 4,80 €). Restbetrag: **0,20 €**.
- Der Restbetrag wird automatisch als separater **Vorkasse**-Eintrag mit der Notiz „Restbetrag aus Kredit-Aufladung" gespeichert.
- Beim nächsten Aufladen erscheint der Restbetrag als **Pending Balance** im Bestätigungsdialog und verrechnet sich automatisch.

### Karte benennen

Menü: **Einstellungen → Karte benennen**

Ordnet der aufgelegten Karte einen Klarnamen (z. B. Mitarbeitername) zu. Der Name wird lokal in der Datenbank gespeichert und erscheint in allen Ansichten.

---

## Analyse

Menü: **Analyse → Analyse & Logs**

Das Analyse-Fenster hat vier Tabs:

### Tab: Benutzerübersicht

Zeigt pro Karte/Nutzer:
- aktuellen Kartenstand (Credits auf der Karte)
- aufsummierte Aufladungen (Delta+)
- Mühlen-Verbrauch seit dem letzten Reset

Aktionen:
- **CSV-Export** des aktiven Tabs über den Export-Button

### Tab: Aufladehistorie

Chronologische Liste aller Buchungen mit:
- Datum/Uhrzeit
- Kartenname und Karten-ID
- Betrag, Credits, Buchungstyp, Notiz
- Kontostand nach Buchung

Buchungstypen: `Vorkasse`, `Kredit`, `Service`, `PayPal`, `Korrektur`, `Transfer`

### Tab: Mill-Auslesungen

Zeigt die von der Kaffeemühle importierten Verbrauchsdaten.

- **Mühle abrufen**: Holt aktuelle Log-Daten von der MillControl über das Terminal-Gerät. Erfordert aktive Verbindung.
  - Der Button ist auch direkt im Hauptfenster (Bereich **System**) verfügbar.
- **Ansicht**: Umschalten zwischen Einzel-Auslesungen und Mühlenverbrauch pro Nutzer.

### Tab: Plausibilisierung

Vergleicht erfasste Aufladungen mit dem Mühlen-Verbrauch und identifiziert Unstimmigkeiten.

Statusfarben:
- **Grün**: Plausibel — Aufladungen und Verbrauch stimmen überein
- **Orange**: Offen — möglicher asynchroner Snapshot-Effekt (noch keine Abweichung)
- **Rot**: Abweichung — persistente Drift erkannt, manuelle Prüfung empfohlen

---

## Abrechnung

Menü: **Abrechnung → Monatsabrechnung**

### Abrechnungsfenster öffnen

Das Fenster zeigt für alle bekannten Nutzer den aktuellen Euro-Kontostand und ermöglicht den monatlichen Abschluss.

### Struktur des Abrechnungsfensters

**Metrik-Karten** (oben):
- Offene Posten Gesamt
- Einzahlungen im Zeitraum
- Verbrauch im Zeitraum
- Monatssaldo

**Haupttabelle**:
Listet pro Nutzer:

| Spalte | Bedeutung |
|---|---|
| Name | Kartenname |
| Tarif | Tarif 1 oder Tarif 2 |
| Vortrag | Übertrag aus dem Vormonat |
| Einzahlungen | Alle Vorkasse/Kredit/PayPal-Buchungen im Zeitraum |
| Verbrauch | Kaffees × Kaffeepreis aus Mühlen-Log |
| Saldo | Vortrag + Einzahlungen − Verbrauch |

### Zeitraum wählen

Über die Datumsfelder oben im Fenster kann der Abrechnungszeitraum angepasst werden. Standardmäßig wird der aktuelle Kalendermonat angezeigt.

### Monatsabschluss

**Monatsabschluss starten** (Button unten rechts):

1. Aktuellen Saldo als Vortrag in die nächste Periode übernehmen
2. Snapshot der Abrechnung in der Datenbank speichern
3. Exportdatei generieren (XLSX/PDF je nach Konfiguration)

Der Abschluss ist reversibel, solange er nicht endgültig bestätigt wurde.

### XLSX-Export

Der aktuelle Stand der Abrechnung kann jederzeit als Excel-Datei exportiert werden — unabhängig davon, ob ein Monatsabschluss durchgeführt wurde.

---

## Konfiguration

### Preise einstellen

Menü: **Einstellungen → Preis pro Kaffee einstellen**

- **Tarif 1**: Preis pro Kaffee in Euro (z. B. 0,50 €)
- **Tarif 2**: Ermäßigter Preis (z. B. 0,30 €)
- Preisänderungen gelten für zukünftige Abrechnungen, nicht rückwirkend.

### Credit-Korrektur und Transfer

Menü: **Einstellungen → Korrektur / Transfer**

- **Manuelle Korrektur**: Credits auf der aktiven Karte korrigieren (z. B. nach Fehlbezug)
- **Transfer**: Credits von einer Karte auf eine andere übertragen (Quell- und Zielkarte nacheinander auflegen)
- Korrekturen und Transfers verändern nur Karten-Credits, nicht den Euro-Kontostand

### PayPal-Import

Menü: **Einstellungen → PayPal-Import**

Ermöglicht den Import von PayPal-Zahlungseingängen:

1. PayPal-Aktivitätsdatei (CSV oder TAB) aus PayPal exportieren
2. Datei in der GUI auswählen
3. Vorgeschlagene Nutzerzuordnungen prüfen und ggf. korrigieren
4. Zu übernehmende Buchungen auswählen und Abgleich bestätigen

Hinweise:
- Nur positive, erfolgreiche Buchungen in der eingestellten Währung werden importiert
- Bereits importierte Buchungen werden nicht doppelt übernommen
- Der letzte Abgleichzeitpunkt wird gespeichert, um künftige Imports einzugrenzen

### Synchronisation / Backup

Menü: **Einstellungen → Synchronisation / Backup**

Mehrere Rechner dürfen nicht gleichzeitig dieselbe `cards.sqlite3` öffnen. Jede Station arbeitet mit einer eigenen lokalen Datenbank. Der Sync erfolgt über JSON-Bundles in einem gemeinsamen Ordner (Netzlaufwerk, SharePoint, OneDrive oder S3).

- Sync-Ordner konfigurieren
- Automatischen Sync aktivieren/deaktivieren und Intervall einstellen
- Manuellen Sync oder Backup anstoßen

### Mühle konfigurieren

Menü: **Einstellungen → Mühle konfigurieren**

Setzt WiFi-Zugangsdaten (SSID, Passwort) und Auth-Key für die MillControl-Verbindung. Diese Einstellungen werden in das Terminal-Gerät (EEPROM) übertragen und dauerhaft gespeichert.

### Lokale Datenbanktabellen zurücksetzen

Menü: **Einstellungen → Lokale Datenbanktabellen zurücksetzen**

Ermöglicht das gezielte Leeren einzelner lokaler Tabellen:
- `cards`, `topups`, `mill_consumption`, `mill_resets`

**Achtung**: Betrifft nur die lokale GUI-Datenbank — Daten auf der MillControl werden nicht gelöscht.

### Mühlen-Logs zurücksetzen

Im Analyse-Fenster → Tab **Mill-Auslesungen** → **Zurücksetzen**

Löscht die Logs auf der MillControl (nicht nur lokal). Dieser Vorgang ist nicht umkehrbar.


## Zweck
Die GUI ist die Bedienoberflaeche fuer:
- Karten aufladen
- Namen vergeben
- Historie und Uebersichten
- Mill-Logs abrufen/zuruecksetzen
- Plausibilisierung fuer Rekonstruktion und Drift-Erkennung

## Start und Verbindung
Beim Start versucht die GUI automatisch, das Terminal auf einem COM-Port zu finden.

Hinweise:
- Der zuletzt erfolgreiche COM-Port wird gespeichert und bevorzugt zuerst getestet.
- Unter `System` siehst du den aktuellen Verbindungsstatus.

## Aufladen
Im Bereich `Aufladung` gibt es drei Modi:
1. Tarif 1
2. Tarif 2
3. Service

Vorgehen:
1. Karte auflegen.
2. Tarif waehlen.
3. Betrag/Schritt mit dem Spin-Feld setzen.
4. `Aufladen` druecken.

## Preise einstellen
Menue: `Einstellungen` -> `Preis pro Kaffee einstellen`

Es oeffnet ein Dialog mit beiden Tarifen untereinander:
- Tarif 1 (pro Kaffee)
- Tarif 2 (pro Kaffee)

Mit `OK` werden beide Werte uebernommen und lokal gespeichert.

## Abrechnung
Menue: `Abrechnung`

Die Abrechnung zeigt fuer alle bekannten Nutzer den aktuellen Euro-Kontostand.

Grundlage:
- `Kontostand = Startsaldo + Buchungen - Verbrauch`
- der Verbrauch wird aus dem zuletzt lokal importierten Muehlen-Snapshot berechnet
- pro Nutzer gilt entweder `Tarif 1` oder `Tarif 2`

Im Abrechnungsfenster kannst du pro Nutzer pflegen:
- Name
- Tarif (`Tarif 1` oder `Tarif 2`)
- Startsaldo in Euro

Hinweise:
- positiver Startsaldo = vorhandenes Guthaben
- negativer Startsaldo = bestehende Schuld
- `Vorkasse` wird als positive Buchung erfasst
- `Kredit` wird als negative Buchung erfasst und erscheint damit sofort als Schuld in der Abrechnung
- Zahlungen koennen direkt in der Abrechnung ohne Kartenkontakt als `Zahlung` gebucht werden, z. B. fuer Online-Zahlungen oder Ueberweisungen
- `Korrektur / Transfer` schreibt direkt Karten-Credits um; das Euro-Konto bleibt dabei unveraendert

CSV-Export der Abrechnung ist direkt aus dem Abrechnungsfenster moeglich.

## PayPal-Import
Menue: `PayPal-Import`

Mit dem PayPal-Import koennen seit dem letzten bestaetigten Abgleich eingegangene Zahlungen aus einer von PayPal exportierten Aktivitaetsdatei geladen werden.

Ablauf:
- PayPal-Aktivitaetsdatei (`CSV` oder `TAB`) aus PayPal exportieren
- Datei in der GUI auswaehlen und einlesen
- vorgeschlagene Nutzerzuordnung pro Buchung pruefen und bei Bedarf aendern
- auswaehlen, welche Buchungen als Einzahlungen uebernommen werden
- Abgleich bestaetigen

Hinweise:
- importiert werden positive erfolgreiche Buchungen in der eingestellten Waehrung
- Buchungen vor dem letzten bestaetigten Abgleich werden uebersprungen
- bereits frueher uebernommene PayPal-Buchungen werden nicht doppelt importiert
- bestaetigte Korrekturen werden fuer kuenftige Vorschlaege lokal gemerkt
- uebernommene Buchungen erscheinen in der Historie mit Typ `PayPal`
- der letzte Abgleichszeitpunkt wird lokal gespeichert

## Credit-Korrektur und Transfer
Menue: `Korrektur / Transfer`

Moeglichkeiten:
- manuelle Credit-Korrektur auf der aktiven Karte
- Rueckerstattungen bei Fehlbezug
- Credit-Uebertrag auf eine andere Karte

Hinweise:
- fuer einen Uebertrag werden Quelle und Ziel nacheinander aufgelegt
- jeder Vorgang wird in der lokalen Historie mit Typ und Notiz gespeichert
- Korrekturen und Uebertraege veraendern nur Karten-Credits, keine Geldbetraege

## Analyse-Menue
Menue: `Analyse`

Enthaelt:
- Historie anzeigen
- Benutzeruebersicht anzeigen
- Plausibilisierung anzeigen
- Mill-Logs anzeigen

## Historie und Benutzeruebersicht
Dialog mit Tabs:
1. Aufladungs-Historie
2. Benutzeruebersicht
3. Mill-Plausibilisierung

CSV-Export ist fuer den jeweils aktiven Tab moeglich.

Begriffe in der Analyse:
- `Guthaben`: Kartenstand
- `Stand danach`: Kartenstand direkt nach einer Aufladung
- `Delta +`: Summe der seit dem letzten Mill-Reset hinzugefuegten Guthabenpunkte
- `Notiz`: Freitext fuer Korrekturen, Transfers und Sonderbuchungen

## Mill-Logs-Dialog
Menue: `Analyse` -> `Mill-Logs anzeigen`

Tabs:
1. Mill-Logs
2. Plausibilisierung

Aktionen:
- `Abrufen`: holt aktuelle MillControl-Logs
- `Zuruecksetzen`: loescht Logs auf MillControl (nicht nur lokal)

## Plausibilisierung (fachlich)
Die Plausibilisierung beruecksichtigt asynchrone Aufladungen und Mill-Importe.

Ziele:
- Rekonstruktion verlorener Guthabenstaende bei geloeschter Karte
- Erkennung von Langzeit-Drift (Unregelmaessigkeiten ueber mehrere Intervalle)

Statusfarben:
- Gruen: plausibel
- Orange: offen (z. B. asynchroner Snapshot-Effekt)
- Rot: Abweichung (persistente Drift)

## Lokale Datenbanktabellen zuruecksetzen
Menue: `Einstellungen` -> `Lokale Datenbanktabellen zurücksetzen`

Du kannst gezielt lokale Tabellen leeren:
- `cards`
- `topups`
- `mill_consumption`
- `mill_resets`

Wichtig:
- Das betrifft nur die lokale GUI-Datenbank.
- MillControl-Geraetedaten werden dadurch nicht geloescht.

## Mehrere Aufladeterminals synchronisieren
Menue: `Einstellungen` -> `Synchronisation / Backup`

Mehrere Rechner duerfen nicht direkt dieselbe `cards.sqlite3` oeffnen. Jede Station arbeitet mit einer eigenen lokalen SQLite-Datenbank. Der gemeinsame Ordner auf Netzlaufwerk, SharePoint/OneDrive oder S3-Sync dient nur als Austauschordner fuer einmalig geschriebene JSON-Bundles.

Einrichtung pro Rechner:
1. Eindeutige `Terminal-ID` setzen, z. B. `terminal-theke-01`.
2. Gemeinsamen `Sync-Ordner` auswaehlen.
3. `GesamtSync ausfuehren`.

Der GesamtSync macht:
- lokales Sicherungsbackup vor dem Sync
- Import neuer Bundles anderer Terminals
- Export des lokalen Aenderungsstandes, aber nur wenn sich etwas geaendert hat
- Snapshot und Checkpoint fuer spaetere Aufraeumung
- Archivierung alter aktiver Events, wenn alle bekannten Terminals den Checkpoint bestaetigt haben

AutoSync:
- Wenn ein Sync-Ordner gesetzt ist, laeuft beim Programmstart automatisch ein leichter Sync im Hintergrund.
- Danach wird zyklisch im eingestellten Intervall synchronisiert.
- Der AutoSync erzeugt keine Vollbackups und keine neuen Snapshots; er importiert/exportiert nur notwendige Bundles, bestaetigt Checkpoints und raeumt alte Events auf, wenn dies sicher moeglich ist.
- Der schwere `GesamtSync` bleibt fuer Wartung, neue Terminals, Monatsabschluss oder gezielte Kontrolle.
- Beim Programmende wird kein normaler GesamtSync mehr angeboten. Nur wenn lokale Aenderungen offen sind und der letzte GesamtSync nicht im aktuellen Monat liegt, wird ein monatlicher GesamtSync vorgeschlagen.

Neues Terminal:
- Auf einem neuen Rechner zuerst eine eindeutige Terminal-ID setzen.
- Danach den gemeinsamen Sync-Ordner auswaehlen.
- Wenn die lokale Datenbank leer ist, kann `Neues Terminal aus Sync initialisieren` verwendet werden.
- Dabei wird der neueste Snapshot uebernommen und danach werden neuere aktive Events angewendet.
- Eine nicht leere lokale Datenbank wird nicht automatisch ueberschrieben.

Wichtige Regeln:
- OneDrive/SharePoint darf zeitverzoegert synchronisieren; das ist beruecksichtigt.
- Bestehende Sync-Dateien werden nicht bearbeitet, sondern nur neue Dateien geschrieben.
- Wenn der Sync-Ordner offline ist, lokal weiterarbeiten und spaeter `GesamtSync ausfuehren`.
- Konflikte werden nicht still ueberschrieben, sondern als offene Sync-Konflikte gezaehlt.
- Neue Terminals sollten vor produktiver Nutzung einmal mit einem aktuellen Sync-Ordner synchronisiert werden.
- Eine `cards.sqlite3` darf nicht direkt gemeinsam ueber SharePoint/OneDrive geoeffnet werden. SharePoint ist nur fuer Sync-Bundles und Snapshots gedacht.

Backup-Regeln:
- Normale Aufladungen erzeugen keine eigenen Vollbackups.
- `GesamtSync` erzeugt ein kleines Vorher-Backup in `backups/pre_sync`.
- Manuelle Backups koennen im Sync-Dialog erzeugt werden.
- Alte Tages- und Sync-/Restore-Backups werden nach den eingestellten Grenzwerten bereinigt.

## Monatsabschluss
Menue: `Abrechnung` -> `Monatsabschluss...`

Der Monatsabschluss ist der gefuehrte Ablauf fuer den Monatswechsel:
- zuerst wird ein GesamtSync ausgefuehrt
- danach werden zuordenbare PayPal-Zahlungen bis zum Abschlusszeitpunkt importiert
- danach wird erneut ein GesamtSync ausgefuehrt
- anschliessend werden Monatsrechnung und Abschlussprotokoll im Sync-/OneDrive-Ordner abgelegt

Ein Monatsabschluss ist auch vor Monatsende moeglich. Der Abschlusszeitpunkt ist dann der aktuelle Zeitpunkt. Buchungen, die danach entstehen, werden in der naechsten offenen Abrechnungsperiode beruecksichtigt.

Die Ausgabe liegt im Sync-Ordner:
- `rechnungen/JJJJ/JJJJ-MM_Monatsrechnung.xlsx`
- `rechnungen/JJJJ/JJJJ-MM_Monatsrechnung.pdf`
- `closings/JJJJ/JJJJ-MM_close.json`

Abrechnungsrelevante Einstellungen wie Waehrung, Tarifpreise und Exportordner werden in `settings/monthly_accounting.json` im Sync-Ordner gehalten. Wenn lokale Werte davon abweichen, weist die GUI vor dem Abschluss darauf hin.

## PayPal-Zuordnungen
Menue: `Abrechnung` -> `PayPal-Zuordnungen...`

Hier koennen gemerkte PayPal-Namen, E-Mail-Adressen und Hinweise verwaltet werden. Ein Hinweis kann z. B. ein anderer PayPal-Account oder ein Name im Verwendungszweck sein. Nutzer existieren erst nach Chip-Zuordnung, deshalb wird ein Synonym immer einer bestehenden Karte zugeordnet.

Beim PayPal-Import werden gemerkte Zuordnungen und Hinweise bevorzugt vorgeschlagen. Nicht mehr passende Zuordnungen koennen geloescht werden.

## Was wird lokal gespeichert?
- Preise (Tarif 1/2)
- Letzter erfolgreicher COM-Port
- Lokale SQLite-Datenbank fuer Karten, Aufladungen, Mill-Importe, Reset-Marker
- Terminal-ID und Sync-Einstellungen

Dateien:
- `terminal_config.json`
- `cards.sqlite3`
- `backups/`

## Typische Probleme
- Kein Terminal gefunden:
  - Kabel/Port pruefen
  - Terminal neu anstecken
- Mill-Logs nicht abrufbar:
  - MillControl-WLAN und API-Key pruefen
- Unerwartete Plausibilisierung:
  - zuerst Mill-Reset + neuen Abrufzyklus durchfuehren
