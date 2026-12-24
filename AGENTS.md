# Winefeed — Projekt-Hinweise

## Wichtige Pfade

- **Kanonischer Speicherort (Samsung, "cold storage"):**
  `/Volumes/samsung/winefeed-data/wine_auction_prices.sqlite` (Master-DB) +
  `/Volumes/samsung/winefeed-data/WeinAuktionspreise/` (Archiv Rohdaten je Haus).
- **Lokale Arbeitskopie (seit 2026-11-27, Standard für aktive Arbeit):**
  `/Users/marcopersi/development/winefeed-local-data/wine_auction_prices.sqlite`
  + `.../WeinAuktionspreise/`. **Immer `ARCHIVE_PATH=/Users/marcopersi/development/winefeed-local-data/WeinAuktionspreise/`
  setzen** (nicht den veralteten Google-Drive-Default in `data/build_db.py` /
  `data/run_ingest.py`, und nicht mehr direkt gegen `/Volumes/samsung/...`
  arbeiten).
- **Grund für den Wechsel:** die Samsung-SSD wurde wiederholt unkontrolliert
  unmounted (Disk unterwegs getrennt, während sie stundenlang für einen
  Ingest-Lauf gemounted war) und verlor dadurch die primäre GPT-Partitions-
  tabelle (Backup-GPT war zum Glück intakt, per TestDisk wiederhergestellt —
  kein Datenverlust, aber knapp). Workflow jetzt: Disk nur kurz mounten zum
  Sync, nicht während der eigentlichen Arbeit.
- **Sync-Workflow:**
  1. Vor einer Arbeitssession (falls die Samsung-Disk neue Daten hat, die
     lokal fehlen): `rsync -a /Volumes/samsung/winefeed-data/WeinAuktionspreise/
     ~/development/winefeed-local-data/WeinAuktionspreise/` und ebenso die
     `.sqlite`-Datei.
  2. Während der Arbeit (Parser-Entwicklung, `build_db.py`-Läufe, Verifikation):
     ausschließlich gegen die lokale Kopie, Samsung kann ausgesteckt sein.
  3. Nach Abschluss: Ergebnis (neue/aktualisierte `.sqlite`, neue Archiv-
     Dateien) per `rsync -a` zurück auf `/Volumes/samsung/winefeed-data/...`
     synchronisieren, danach Disk sauber auswerfen (nicht einfach abziehen).
  4. Lokale Kopie ist bewusst **kein** dauerhaftes Backup — Samsung bleibt die
     kanonische Quelle; die lokale Kopie ist nur Arbeitskopie für die Dauer
     einer Session.

## Manuelle Ingest-Schritte

- **Sothebys** läuft nur lokal (camoufox + residential IP, Turnstile).
  Quick-Start: `docs/runbook.md`.
- **idealwine**: läuft jetzt im CI mit (`data/run_idealwine_delta.py`,
  eigener Schritt in `ingest.yml`) — archiviert neue Zuschläge als JSON
  unter `IDealwine_normalized/_delta/` statt sie direkt in die DB zu
  schreiben, mit eigenem zeitstempel-basiertem Checkpoint
  (`ingest_manifest.json`'s `idealwine.last_sold_at`, volle ISO-Präzision --
  ein reines Datum würde Zuschläge vom selben Tag doppelt archivieren)
  statt der
  ID-basierten Standard-Dedup — die Cote-Seiten ändern sich über Zeit,
  ein einmal "erledigter" Eintrag wäre hier falsch.
- **christies** (Backfill): `data/run_christies_backfill.py` (lokal).
- **dobiaschofsky**: die alte Highlights-Seite (`/d346.html`, ~14
  statische Showcase-Lots) läuft weiter wie bisher über den normalen
  `run_ingest.py`-Schritt, deckt aber nie die echte Auktionshistorie ab.
  Echte Coverage läuft jetzt zusätzlich im CI (`data/
  run_dobiaschofsky_capture.py`, eigener Schritt in `ingest.yml`, wie
  idealwine oben): capture-while-open (Katalog, kat=415) / finalize-once-
  closed (Ergebnisliste, Join über die angezeigte Losnummer) --
  Zwischenstand lebt in `ingest_manifest.json`'s
  `dobiaschofsky._pending_catalog`. Eine Auktion, die zwischen zwei
  Läufen live war UND wieder geschlossen hat, ohne je als "aktuell"
  gesehen zu werden, wird von diesem Skript selbst nicht automatisch
  erwischt (sichtbar via `##[warning]`, nicht still) -- ist aber NICHT
  strukturell verloren: jede Los-Detailseite (`/d147-A<n>-<id>.html`)
  bleibt dauerhaft erreichbar, auch Jahre nach Auktionsschluss (siehe
  `fetch_lot_detail`-Docstring). Mit bekanntem Los-Bereich (z.B. aus der
  "AUKTIONS-EINTEILUNG"-Seite einer beliebigen Departement-PDF derselben
  Auktion) lässt sich eine übersprungene Auktion nachträglich per
  Backfill vollständig rekonstruieren.
- **langtons**: dieser Mac ist von langtons.com.au geo-geblockt
  (Cloudflare 403 "not accessible from this location", `/cdn-cgi/trace`
  zeigt `loc=CH`) — CI selbst ist NICHT betroffen (letzter erfolgreicher
  CI-Lauf: 2026-12-01). Für lokale Verifikation `LANGTONS_PROXY_URL` auf
  einen Proxy/VPN-Exit setzen, der nicht geblockt ist; CI braucht das
  nicht gesetzt.

## Daten-Pipeline (Überblick)

- Monatlicher CI-Ingest (20 Häuser, plus iDealwine als eigener Schritt --
  siehe oben): `.github/workflows/ingest.yml` (cron `0 0 1 * *`)
  → `.github/workflows/process.yml` (DB-Build als Artifact).
- Lokaler DB-Build: `python3 data/build_db.py` (atomar, tmp + `os.replace`).
- Preis-Annotation in `data/build_db.py`: `_annotate_fx` (NLG→EUR),
  `_apply_premium_policy` (Premium/Fees), `_apply_tax` (MwSt aufs Aufgeld),
  `_fill_lot_date` (auction_date → lot_date).
- **FX-Kurse (`fx_rates`-Tabelle, Marktwährungen AUD/USD/GBP/CHF/HKD/SGD/CNY/
  TWD) kommen aus `data/reference/fx/EUR<CCY>.json`, im Repo committet**
  (2026-12-24 gefixt — vorher zeigte `fetch_fx.py`'s Default auf die
  Samsung-Disk, die laut obigem Workflow während der Arbeit bewusst NICHT
  gemountet ist, UND CI hatte dafür überhaupt keinen Pfad; beides liess
  `fx_rates` seit jeher leer, nur eine leicht übersehbare `WARN`-Zeile im
  Build-Log -- **jeder** CI-gebaute Produktions-DB-Build hatte deshalb für
  praktisch jeden Nicht-EUR-Lot [Steinfels/Weinbörse.ch/die meisten
  internationalen Häuser] nie einen `price_per_bottle_eur`: ~1,3 Mio.
  betroffene verkaufte Lots, 387k "priceable" Preispunkte statt ~1,43 Mio.
  auf der echten Produktions-DB bestätigt). `_load_fx_rates` bricht den
  Build jetzt bei leerem Cache-Verzeichnis hart ab (vorher: warnen und mit
  leerer Tabelle weiterbauen). Zum Auffrischen: `EODHD_API_TOKEN=...
  python3 data/fetch_fx.py` laufen lassen (schreibt standardmässig direkt
  nach `data/reference/fx/`) und den Diff committen -- `EURTWD.json` fehlt
  weiterhin (kein `EODHD_API_TOKEN` in dieser Umgebung verfügbar), bekannte,
  separat getrackte Lücke (`docs/price-prediction-plan.md`s "0.2b TWD",
  dort mit 568 TWD-Lots in einem weiteren Scope gemessen am 2026-11-05;
  am 2026-12-24 gegen Produktion enger nachgemessen -- "verkauft UND sonst
  sauber" -- 303), ein paar hundert Lots, nicht die hier gefixten ~1,3 Mio.

## Webapp-Architektur

- Server/Client-Trennung: `api/` (FastAPI, REST unter `/v1/...`) ist die
  einzige Komponente mit Datenzugriff; `price-service-ui/` (React/Vite)
  spricht ausschließlich diese API an. Siehe
  `docs/adr-0001-server-client-boundary.md` für die verbindliche Regel
  (insbesondere: kein Supabase-Key je im Frontend) und
  `docs/data-api-security-plan.md` für das Security-/Tiering-Konzept
  dahinter (Stufe 0-7, nur teilweise umgesetzt).

## CI-Quality-Gates und Git-Hooks

- `.github/workflows/ci.yml`: gitleaks, pip-audit, npm audit,
  dependency-cruiser, Semgrep (`--error`) und tsc (`price-service-ui`, JS via
  JSDoc) sind blocking. Details/Historie: `docs/ci-quality-gates.md`.
- **Husky-Hooks (`.husky/pre-commit`, `.husky/pre-push`) brauchen `npm
  install` im Repo-Root** (nicht in `price-service-ui/` -- husky braucht
  `.git` im cwd beim Ausführen seines `prepare`-Scripts). Dieser
  `npm install` wurde bewusst nicht automatisch ausgeführt: er schreibt
  `core.hooksPath` in die (zwischen allen Worktrees geteilte) `.git/config`.
  **Wichtig, kein einmaliger globaler Schritt:** `core.hooksPath` selbst ist
  zwar geteilt, aber `.husky/_` (das husky dort anlegt) ist lokal pro
  Worktree und `.gitignore`d -- jeder Worktree/jedes Arbeitsverzeichnis
  braucht sein **eigenes** `npm install`, sonst laufen dort gar keine Hooks
  (auch nicht mehr das alte, nicht versionierte `.git/hooks/pre-commit`
  [Gradle+npm-Build bei jedem Commit] -- `core.hooksPath` ersetzt die
  Lookup dorthin komplett, sobald es *irgendwo* gesetzt wurde, auch wenn
  der jeweilige Worktree kein eigenes `.husky/_` hat). Verifiziert per
  Test-Checkout + `git worktree add`.

## Stats-Teaser (GET /v1/stats)

- Precompute wie Stufe 5 (price_forecasts): `data/build_stats.py` füllt
  `stats_summary` (ein Singleton-Row: wine_count, price_record_count,
  earliest/latest priceable lot_date) -- läuft in CI als Schritt NACH
  dem Forecast-Build in `process.yml`. Grund: COUNT(*)/MIN/MAX über die
  ~1.48M PRICEABLE-Lots dauert auf der lokalen Kopie 2-3.5s warm,
  20-27s kalt -- zu langsam für eine Pre-Login-Hero-Seite auf dem
  2-vCPU-Server. `api/db.py`'s `get_stats()` hat einen Live-Fallback
  (per DB-Datei-Identität gecacht) für den Fall, dass `stats_summary`
  auf einer DB noch fehlt (z.B. direkt nach dem Feature-Rollout, vor dem
  nächsten monatlichen Rebuild).

## Analytics-Tab (GET /v1/analytics/wines/top, /v1/analytics/countries)

- Precompute wie Stufe 5/Stats-Teaser: `data/analytics/build_analytics.py`
  füllt `wine_analytics` (Performance/Volatilität pro (wine_ref_id,
  vintage)) und `country_analytics` (Länder-Rollup) -- läuft in CI als
  Schritt NACH dem Stats-Build in `process.yml`. Volle Methodik samt
  Schwellenwerten: `docs/analytics-methodology.md`.
- Länder-Zuordnung läuft über `lots.origin_id -> wine_origins.origin_id
  -> country_code` (Mehrheitsentscheid pro Wein) -- `origin_id` ist auf
  der echten DB für ca. 70% der priceable Lots NULL (Herkunftsauflösung
  lief dafür nie), `country_analytics` deckt also nur die aufgelöste
  Teilmenge ab. Vorgelagerte Datenlücke, kein Bug dieses Moduls.
- Bei der Qualitätskontrolle (Top-20 nach Performance gegen die lokale
  DB-Kopie) wurden zwei bekannte Datenprobleme bestätigt: (1) Wein-Namen,
  die reine Verpackungs-/Zustandsnotizen sind (z.B. "Conditionnement :
  (Caisse Bois d'origine)") -- die lokale Kopie wurde VOR PR #222
  ("collapse wine-name fragmentation") gebaut, sollte nach dem nächsten
  Rebuild weg sein; (2) `raw_producer="Comando G"` wurde systematisch zu
  "Domaine Georges Roumier" fehlgeordnet (Token-Kollision über "G" in
  `producers.csv`'s "G. Roumier"-Alias) -- behoben via
  `data/reference/producer_alias_overrides.csv` (gleicher Mechanismus
  wie der bestehende Jacques-Tatasciore-Eintrag).

## Preis-Prognose (Stufe 0-5, docs/price-prediction-plan.md)

- Stufe 0-4 (Datengrundlage, Baselines, local_level/Kalman, Kalibrierung)
  sind abgeschlossen; Stufe 3 bewusst als REGEL statt Modell (KISS,
  siehe Plan-Dokument). `data/forecast/calibrate.py` erzeugt
  `data/forecast/calibration_table.json` (manuell/selten neu laufen
  lassen, backtest-schwer -- nicht Teil von CI).
- Stufe 5 (Serving): `data/forecast/build_price_forecasts.py` füllt die
  `price_forecasts`-Tabelle (EUR-pro-Flasche, haus-neutral) direkt in
  der frisch gebauten Master-DB -- läuft in CI als eigener Schritt NACH
  dem DB-Build in `process.yml`, mit der committeten
  `calibration_table.json`. API: `GET /wines/{id}/forecast`
  (`api/main.py`). UI: `ForecastChart.jsx` -- seit 2026-11-23 sind beide
  Horizonte ("next"/"12m") in `SearchPanel.jsx` verdrahtet (`price_
  forecasts` liefert je Horizont/Dichteklasse ohnehin schon eine eigene
  forecast/INSUFFICIENT_DATA-Entscheidung, `ForecastChart` zeigt das pro
  Horizont korrekt an). "next" trifft sein Coverage-Band weiterhin nur
  in der Dichteklasse "10+" (die anderen 4 zeigen dort "Not enough
  data", kein Fehler -- 3.6), siehe `docs/forecast-calibration-report.md`.
