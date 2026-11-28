# CVSky Monitor

Prüft alle 2 Minuten, ob auf CVSky-Flügen São Vicente (VXE) → Praia (RAI)
am **5. und 6. Januar 2027** wieder ein Platz frei ist, und schickt dann sofort
eine Telegram-Nachricht mit Flug, Zeiten, Preisen und Buchungslink.

- `monitor.py` – die Prüfung (ein Durchlauf pro Start)
- `state.json` – Gedächtnis: was schon gemeldet wurde (wird automatisch gepflegt)
- `.github/workflows/monitor.yml` – startet die Prüfung auf GitHub
- Zugangsdaten liegen nur in den GitHub-Secrets `TELEGRAM_BOT_TOKEN` und `TELEGRAM_CHAT_ID`

Keine automatische Buchung. Gebucht wird von Hand über den Link in der Nachricht.
