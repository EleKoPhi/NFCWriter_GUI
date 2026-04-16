# Anwenderdokumentation NFCWriter GUI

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

## Was wird lokal gespeichert?
- Preise (Tarif 1/2)
- Letzter erfolgreicher COM-Port
- Lokale SQLite-Datenbank fuer Karten, Aufladungen, Mill-Importe, Reset-Marker

Dateien:
- `terminal_config.json`
- `cards.sqlite3`

## Typische Probleme
- Kein Terminal gefunden:
  - Kabel/Port pruefen
  - Terminal neu anstecken
- Mill-Logs nicht abrufbar:
  - MillControl-WLAN und API-Key pruefen
- Unerwartete Plausibilisierung:
  - zuerst Mill-Reset + neuen Abrufzyklus durchfuehren
