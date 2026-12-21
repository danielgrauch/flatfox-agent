# Flatfox-Wohnungsagent (Zürich)

Täglicher Suchagent gemäss `ARBEITSANWEISUNG.md`. Läuft als **GitHub Action ohne KI-Modell und ohne Browser**:
ein Python-Skript (nur Standardbibliothek) fragt die öffentliche Flatfox-Schnittstelle ab, prüft die Kriterien
regelbasiert, ermittelt die ÖV-Zeit über transport.opendata.ch und meldet nur Neues oder Geändertes.
Kosten pro Lauf: ca. 30 Sekunden Actions-Laufzeit (im Gratiskontingent), keine Modell-Credits.

## Aufbau

| Pfad | Inhalt |
|---|---|
| `agent/flatfox_agent.py` | Suche, Prüfung, Verlauf, E-Mail |
| `agent/config.json` | Kriterien (Budget, Zimmer, Zeitraum, Toleranzen, max. ÖV-Minuten) |
| `data/history.json` | Verlauf: gemeldete Inserate (inkl. «nicht mehr online», ausgeblendet), ausgeschlossene (Fingerabdruck), Reisezeit-Cache |
| `.github/workflows/daily.yml` | täglicher Lauf 07:00 Europe/Zurich |
| `.github/workflows/toggle-hidden.yml` | Angebot von Hand aus- oder wieder einblenden |

## Einrichtung (ca. 10 Minuten)

1. **Privates Repository anlegen** und diese Dateien hochladen (Branch `main`).
2. **Gmail-App-Passwort** erstellen (Google-Konto → Sicherheit → 2-Faktor aktiv → App-Passwörter).
3. **Secrets** setzen (Settings → Secrets and variables → Actions):

   | Secret | Wert |
   |---|---|
   | `SMTP_HOST` | `smtp.gmail.com` |
   | `SMTP_PORT` | `465` |
   | `SMTP_USER` | Gmail-Adresse des Absenders |
   | `SMTP_PASS` | App-Passwort |
   | `MAIL_TO` | `daniel.grau.ch@gmail.com` (mehrere mit Komma) |
   | `MAIL_FROM` | optional, sonst = `SMTP_USER` |

4. **Schreibrechte**: Settings → Actions → General → Workflow permissions → «Read and write permissions».
5. **Erster Lauf**: Actions → «Flatfox täglich» → Run workflow. Der erste Lauf meldet alle aktuell passenden Inserate.

## Logik in Kürze

- **Suche**: Kartenausschnitt Stadt Zürich, Mietwohnungen, max. CHF 4'000, ab 2 Zimmer, möbliert. Erreicht ein
  Ausschnitt die Trefferobergrenze von Flatfox, wird er automatisch geteilt. Details werden gebündelt (50 pro Abfrage) geladen.
- **Nur Neues prüfen**: Jedes Inserat erhält einen Fingerabdruck aus Miete und Verfügbarkeit. Unveränderte bekannte,
  ausgeschlossene und ausgeblendete Inserate werden nicht neu bewertet; die Reisezeit wird pro Adresse nur einmal ermittelt.
- **Kategorien**: *passend* (alles nachgewiesen), *separat prüfen* (Angabe fehlt; wird benannt), *ausgeschlossen* (nicht gemeldet).
  Was nicht im Inserat steht, gilt als «nicht angegeben».
- **Waschmaschine** und **Untermiete** werden aus Beschreibung und Merkmalen erkannt (Stichwörter in `flatfox_agent.py`, `WM_POS`, `WM_SHARED`, `SUBLET`).
  Nur «Waschküche» ohne Hinweis auf ein eigenes Gerät = ausgeschlossen.
- **Zeitraum**: ±7 Tage = voll passend, bis 21 Tage = leicht abweichend (in `config.json` anpassbar).
  Ohne Zeitraum bzw. unbefristet ab Ende April/Mai 2027 → separat prüfen. Daten werden wörtlich aus dem Inserat angezeigt.
- **ÖV-Zeit**: nächstgelegene 3 Haltestellen, Fussweg (Luftlinie × 1,3 bei 80 m/Min.) + schnellste Verbindung nach
  Zürich HB am nächsten Werktag um 07:30. Ohne Strassenangabe als «geschätzt» gekennzeichnet.
- **Ausblenden**: Actions → «Angebot aus-/einblenden» → Run workflow → ID eintragen (die Zahl am Ende des Flatfox-Links)
  und `hide` bzw. `unhide` wählen. Geht auch in der GitHub-App. Ausgeblendete Angebote erscheinen nie mehr in der Mail.
- **Fehler**: Ist Flatfox nicht erreichbar, kommt eine kurze Fehlermail – nie eine «keine Angebote»-Meldung.
  Kein Treffer = keine E-Mail.

## Lokal testen

```bash
python agent/flatfox_agent.py run --dry-run   # zeigt die E-Mail an, sendet und speichert nichts
```
