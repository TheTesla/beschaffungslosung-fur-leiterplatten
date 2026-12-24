# Beschaffung: Angebote, Preisvergleich, Antrag

Holt Angebote ein, rechnet sie auf einen vergleichbaren Bruttopreis frei Haus um und erzeugt:

- `Preisvergleich.xlsx` mit nachrechenbaren Formeln
- `Beschaffungsantrag.docx` mit Freigabefeldern
- `protokoll.json` und `rohdaten/` für die Vergabeakte (mit SHA-256-Prüfsummen)

Das Programm **bestellt nichts** und versendet keine E-Mails.

## Aus KiCad per Knopfdruck

1. `python3 kicad_paket.py` baut `beschaffung-kicad.zip`. In KiCad: *Plugin and Content Manager > Aus Datei installieren*.
2. Einmalig in der KiCad-Eingabeaufforderung: `python -m pip install pyyaml openpyxl python-docx`.
3. Im Platineneditor auf **Senden: Preise vergleichen** klicken. Der Vergleich öffnet sich im Browser.

Die Seite hat drei Reiter: **Leiterplatte**, **Bauteile** und **Bestückung** (PCBA).
Jeder zeigt die Preise **je Stück**: Stückzahlen untereinander, Anbieter nebeneinander, günstigster gültiger Preis grün.

- Sind Oberfläche und Lackfarbe im Lagenaufbau festgelegt, startet der Abruf sofort. Sonst einmal prüfen und
  **Preise abrufen** klicken; die Bestätigung wird für die nächsten Klicks gemerkt.
- Übertragen werden nur technische Eckdaten, an PCBWay und JLCPCB auch PLZ und Ort.
- **Preis eintragen** in der Spalte für Fertiger ohne Schnittstelle, mit Link zu deren Webseite.
- **Design zu AISLER hochladen** überträgt nach Rückfrage die Gerberdaten und verlinkt die Projektseite mit dem Preis.
  AISLER gibt den Preis auf diesem Weg nicht maschinell zurück.
- Ändert sich die Platine, werden früher erfasste Preise automatisch als nicht wertbar markiert.
- **Beschaffungsantrag erstellen** erzeugt Antrag und Preisvergleich für eine Stückzahl zum Herunterladen.

### Bauteile

- Die Stückliste kommt aus der Platine. Herstellernummern werden aus Feldern wie `MPN` oder `Manufacturer Part Number` gelesen
  und lassen sich auf der Seite ergänzen (`-` = nicht beschaffen). Gesucht wird nur nach der exakten Nummer.
- DigiKey, TME und Farnell liefern mit Zugangsdaten Preise und Bestand automatisch. RS hat keine öffentliche Schnittstelle:
  dafür **Angebotsanfrage erstellen** und den Preis eintragen. Ohne Zugangsdaten gilt das auch für die anderen drei.
- Mindestmengen, Verpackungseinheiten, Preisstufen und Bestand sind berücksichtigt. Gewertet wird ein Distributor nur,
  wenn er alle Positionen liefern kann. Darunter steht, welcher Distributor je Position am günstigsten ist.
- Versandkosten je Distributor in `konfig.yaml` prüfen. Bei TME und bei Farnell unter 75 € fehlen sie und müssen eingetragen werden.

### Bestückung

- Umfang wählen: komplett mit Leiterplatten und Bauteilen, oder nur Bestückung mit beigestelltem Material.
- **Angebotsanfrage erstellen** packt Anfragetext, Gerberdaten, Stückliste und Bestückungskoordinaten in eine ZIP-Datei.
  Sie versenden sie selbst und tragen die Preise danach ein.

Die Seite läuft nur auf dem eigenen Rechner (127.0.0.1) und nur, solange KiCad geöffnet ist.
Der Link lässt sich deshalb nicht an andere weitergeben; dafür die Excel- und Word-Dateien nutzen.

Einstellungen: `~/.beschaffung/konfig.yaml`. API-Schlüssel: `~/.beschaffung/zugang.env` (Zeilen `NAME=Wert`, Klartext:
Datei nur für das eigene Konto lesbar machen). Vorgänge liegen neben der Platine im Ordner `beschaffung/`.

Getestet mit KiCad 7.0 unter Linux. Neuere Versionen und Windows sind noch nicht geprüft.
Ohne KiCad: `python3 -m beschaffung staffel beispiel/bedarf.yaml --konfig beispiel/konfig.yaml`

## Schnellstart

```bash
pip install -r requirements.txt
python3 -m beschaffung antrag beispiel/bedarf.yaml --konfig beispiel/konfig.yaml   # Demo mit erfundenen Daten
```

## Eigener Vorgang

1. In `konfig.yaml` Dienststelle, **Ihre Wertgrenze und Rechtsgrundlage** eintragen. Voreingestellt ist der Bund.
2. `beispiel/bedarf.yaml` in einen eigenen Ordner kopieren und ausfüllen, z. B. `vorgaenge/2027-001/bedarf.yaml`.
3. `python3 -m beschaffung anfragen vorgaenge/2027-001/bedarf.yaml --frist 15.01.2027`
   erzeugt den Anfragetext und je Fertiger einen Erfassungsbogen (AISLER, Eurocircuits usw.).
4. Preise in die Bögen eintragen, Angebots-PDF oder Bildschirmfoto als `beleg` daneben legen.
5. `python3 -m beschaffung vergleich vorgaenge/2027-001/bedarf.yaml` zeigt den Stand, `antrag` erzeugt zusätzlich den Antrag.

Unter drei gültigen Angeboten verschiedener Anbieter entsteht nur mit `--begruendung-weniger "..."` ein Antrag.
Die Begründung steht dann im Dokument. Für andere Waren `art: allgemein` setzen und die Spezifikation frei benennen.

## Schnittstellen

| Anbieter | Zugang | Stand |
|---|---|---|
| **LeitOn (DE)** | MCP, ohne Registrierung | **live getestet am 24.12.2026**; Prototypenkalkulator, bis 0,4 m² Gesamtfläche; Versand (8 €) und Fertigungsland aus der Konfiguration |
| AISLER (DE) | MCP mit Kontoanmeldung (OAuth); Upload aus KiCad ohne Token | Upload nur gegen nachgestellte Antworten getestet. MCP: Token wird unterstützt, Anmeldung nicht. Werkzeug für reine Leiterplattenpreise nicht belegt; bis dahin Kalkulator und Erfassungsbogen |
| Eurocircuits, Multi-CB, Beta LAYOUT, Würth | keine öffentliche Preis-API gefunden | Erfassungsbogen |
| PCBWay (CN) | `PCBWAY_API_KEY`, Partnerfreischaltung | fertig, nur gegen nachgestellte Antworten getestet |
| JLCPCB (CN) | `JLCPCB_APP_ID`, `JLCPCB_ACCESS_KEY`, `JLCPCB_SECRET_KEY` | Signatur geprüft; Codes und Preisfelder aus dem Portal eintragen |

| DigiKey (US) | `DIGIKEY_CLIENT_ID`, `DIGIKEY_CLIENT_SECRET` | nur gegen nachgestellte Antworten getestet |
| TME (PL) | `TME_TOKEN`, `TME_SECRET` (API v2) | nur gegen nachgestellte Antworten getestet |
| Farnell | `FARNELL_API_KEY` | nur gegen nachgestellte Antworten getestet |
| RS | keine öffentliche Schnittstelle gefunden | Angebotsanfrage |
| PCBWay Bestückung (CN) | `PCBWAY_API_KEY` | nur Bestückungskosten bei beigestelltem Material; nur gegen nachgestellte Antworten getestet |

Für Bauteile gilt `nur_eu` nicht; mit `nur_eu_bauteile: true` werden nur Lieferungen aus der EU gewertet.
Mit `nur_eu: true` werden Angebote ohne EU-Fertigung ausgeschlossen. Für PCBWay und JLCPCB auf `false` setzen.

MCP-Dienst einrichten: Werkzeuge mit `python3 -m beschaffung mcp-werkzeuge <Adresse>` anzeigen,
dann `werkzeug`, `argumente` und `felder` in `konfig.yaml` eintragen. Preise werden nur aus ausdrücklich
zugeordneten Feldern gelesen. Prüfen Sie beim ersten Mal, ob das Feld netto und für die Gesamtmenge gilt.

## Grenzen

- Keine Rechtsberatung. Wertgrenzen unterscheiden sich nach Bund, Land, Kommune und Fördermittelgeber.
- Preisauskünfte aus Kalkulatoren sind keine förmlichen Angebote. Oberhalb der Direktauftragsgrenze ist das Ergebnis nur Markterkundung.
- Einfuhrnebenkosten (20 €) sind eine Annahme, der Zollsatz ist in TARIC zu prüfen.

Tests: `pip install pytest && python3 -m pytest`
