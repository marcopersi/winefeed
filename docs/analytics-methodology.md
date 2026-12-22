# Analytics-Methodik: Performance & Volatilität pro Wein, Länder-Rollup

Stand: 2026-12-22 -- Precompute-Schritt `data/analytics/build_analytics.py`, läuft
in `process.yml` nach dem Forecast-Build (gleiche Stelle/Konvention wie
`data/forecast/build_price_forecasts.py`). API: `GET /v1/analytics/wines/top`,
`GET /v1/analytics/countries` (`api/routes.py`). Formel-Details auch im Code
(Docstrings in `data/analytics/build_analytics.py`) -- dieses Dokument ist die
nutzerseitige Zusammenfassung, keine zweite, unabhängig gepflegte Quelle.

## Warum nicht die naiven Ansätze

- **"Erster Lot bis historisches Maximum, aus rohen Einzel-Lots"**: ein
  einzelner Dateneingabefehler (falsch erfasster Schätzpreis/Zuschlag) würde
  als Top-Performer ranken. Bestätigt auf der echten DB: ~28k `OUTLIER`-,
  ~43k `QTY_SUSPECT`- und ~84 `DUP_CANDIDATE`-markierte Lots unter den
  priceable Lots (gleiche Flags, die `forecast_input`, `data/build_db.py`,
  bereits aus demselben Grund ausschließt) -- dieses Modul schließt sie
  ebenfalls aus.
- **"Log-Returns zwischen aufeinanderfolgenden Lots"**: misst nur Streuung
  INNERHALB einer Auktion (mehrere Flaschen desselben Weins am selben Tag zu
  leicht unterschiedlichen Preisen), nicht echte Marktbewegung über Zeit.

## Methodik

1. Gruppierung auf `(wine_ref_id, vintage)` -- nie Jahrgänge mischen (gleiche
   Regel wie überall sonst, siehe `api/db.py`'s `PRICEABLE`-Kommentar), nur
   `bottle_size_dl = 7.5`. Zusätzlich zu `PRICEABLE` werden `ppb_flags`
   `OUTLIER`/`QTY_SUSPECT`/`DUP_CANDIDATE` ausgeschlossen (siehe oben).
2. Pro Kalenderjahr (aus `lot_date`) ist der Serienpunkt der MEDIAN von
   `price_per_bottle_eur` -- nicht ein einzelner Lot. Ein Jahr zählt nur als
   valide Periode mit **mindestens 2 Lots** (ein "Median" aus 1 Beobachtung
   ist nur diese eine Beobachtung).
3. Mindestanforderungen, bevor ein Wein für irgendein Ranking in Frage kommt:
   - mindestens **3 valide Perioden** (Kalenderjahre mit >=2 Lots),
   - mindestens **3 Jahre Spanne** zwischen erster und letzter validen
     Periode.
   Diese zwei Bedingungen allein reichen für "Performance" NICHT aus (siehe
   Punkt 4).
4. **Performance** (CAGR-artig, von der ersten validen Periode zum
   historischen Maximum, nicht zur letzten Periode -- ein Wein, dessen
   letzte verfügbare Periode zufällig ein Tief ist, soll nicht so bewertet
   werden, als hätte er sich nie erholt):
   `(max_median / first_median)^(1 / (peak_jahr - first_jahr)) - 1`.
   Zusätzliche Bedingung: **mindestens 2 Jahre Abstand zwischen erster
   Periode und Peak-Periode**. Ohne diese Schwelle würde ein einzelner
   Sprung im zweiten Jahr der Serie (bei exakt erfüllter 3-Jahre-
   Gesamtspanne) als "die" Performance durchgehen -- derselbe
   Single-Anomaly-Fehler, den die Flag-Filterung oben schon vermeiden soll,
   nur eine Ebene höher.
5. **Volatilität**: Standardabweichung der Jahr-zu-Jahr-LOG-RETURNS der
   Jahres-Mediane -- aber NUR zwischen unmittelbar aufeinanderfolgenden
   validen Jahren (ein 5-Jahre-Sprung zwischen zwei validen Perioden ist
   keine 1-Jahres-Bewegung und wird nicht als Return gezählt). Mindestens
   **2 solcher Returns** nötig, sonst keine Zahl. Dies ist AUSDRÜCKLICH
   **keine annualisierte Volatilität** im klassischen Finanzsinn
   (kein `sqrt(252)`/`sqrt(12)` -- das gilt für regelmäßige tägliche/
   monatliche Kurse, nicht für seltene, unregelmäßige Auktionsereignisse).
   Spaltenname in der DB bewusst `volatility_log_return_stdev`, nicht
   "annualized_volatility".
6. Jede Zahl (Performance, Volatilität) ist unabhängig `NULL`, wenn ihre
   eigene Bedingung nicht erfüllt ist -- ein Wein kann z.B. für Performance
   eligible sein, aber für Volatilität nicht (oder umgekehrt), siehe
   `eligible_performance`/`eligible_volatility` in `wine_analytics`.

## Länder-Rollup

- Join-Pfad: `lots.origin_id -> wine_origins.origin_id -> country_code`.
  `origin_id` sitzt auf **Lot**-Ebene, nicht auf Wine-Ebene -- ein Wein
  bekommt sein Land per **Mehrheitsentscheid** über alle seine priceable,
  unflagged Lots (gepoolt über alle Jahrgänge, nicht nur die für Performance
  eligiblen -- mehr Datenbasis für die Abstimmung). Gleichstand wird
  deterministisch über den kleineren `origin_id`-String aufgelöst.
- **Bekannte Abdeckungslücke, ehrlich dokumentiert**: `origin_id` ist auf der
  echten DB für ca. **70% der priceable Lots NULL** (Herkunftsauflösung lief
  für diese Lots bisher gar nicht, `origin_status` ist dort leer, nicht
  "resolved"/"excluded"/"ambiguous"). `country_analytics` deckt also nur die
  aufgelöste Teilmenge ab -- die Zahlen sind für diese Teilmenge korrekt,
  aber keine vollständige Länder-Bilanz des gesamten Datenbestands. Das ist
  eine vorgelagerte Datenlücke in der Origin-Auflösung, kein Bug dieses
  Moduls; eine Behebung ist ein eigenes, größeres Vorhaben.
- `wine_record_count` pro Land: Summe der priceable, unflagged LOTS mit
  aufgelöstem `origin_id` zu diesem Land (nicht distinkte Weine -- ein Preis-
  Datensatz ist ein Lot, konsistent mit `GET /v1/stats`' eigener
  `price_record_count`-Definition).
- `median_performance_cagr` pro Land: Median der `performance_cagr`-Werte
  aller eligiblen `(wine_ref_id, vintage)`-Serien, deren Wein (per
  Mehrheitsentscheid) diesem Land zugeordnet ist -- erst ab **mindestens 5
  eligiblen Serien** gezeigt (sonst würde 1-2 Weine für "ein Land" stehen),
  sonst `NULL`. `eligible_series_count` ist immer sichtbar, damit die UI die
  Datenbasis hinter einer fehlenden Zahl erklären kann.

## Schwellenwerte im Überblick

| Konstante | Wert | Grund |
|---|---|---|
| `MIN_LOTS_PER_PERIOD` | 2 | ein "Median" aus 1 Beobachtung ist nur diese eine Beobachtung |
| `MIN_VALID_PERIODS` | 3 | unter 3 Jahrespunkten ist "historisch" nicht sinnvoll |
| `MIN_SPAN_YEARS` | 3 | Mindest-Zeitspanne erste/letzte valide Periode |
| `MIN_PERFORMANCE_SPAN_YEARS` | 2 | erste Periode -> Peak; verhindert "ein Sprung = Performance" |
| `MIN_RETURNS_FOR_VOLATILITY` | 2 | Standardabweichung von 1 Zahl ist nicht sinnvoll |
| `MIN_COUNTRY_SERIES` | 5 | ein Land-Median soll nicht von 1-2 Weinen abhängen |

## Qualitätskontrolle (vor Fertigstellung durchgeführt)

Ein Testlauf gegen eine Kopie der echten lokalen Preis-DB zeigte in den
Top-20 nach Performance zwei Klassen echter Datenprobleme, nicht Artefakte
dieses Moduls selbst:

1. Einige `wines`-Zeilen waren reine Verpackungs-/Zustandsnotizen ohne
   echten Weinnamen (z.B. `"Conditionnement : (Caisse Bois d'origine)"`),
   `review_status='AUTO_RESOLVED'` -- exakt die Klasse, die PR #222
   ("collapse wine-name fragmentation from vintage/condition noise") bereits
   behoben hat. Die hier verwendete lokale DB-Kopie wurde VOR diesem Fix
   gebaut (`builds.started_at`: 2026-12-14; Fix gemerged: 2026-12-21) --
   nach dem nächsten vollen Rebuild sollte diese Klasse verschwinden.
2. **Neu gefunden**: `raw_producer = "Comando G"` (ein echter Erzeuger aus
   der Sierra de Gredos, Spanien) wurde systematisch auf `"Domaine Georges
   Roumier"` fehlzugeordnet -- 1290 Lots über 84 verschiedene Wein-Gruppen
   (u.a. "Vinos de Madrid", "La Brena", "Rumbo al Norte"). Ursache:
   `ProducerMatcher`'s allgemeiner Token-Coverage-Abgleich kollidiert über
   das einzelne Token "G" mit `producers.csv`'s eigenem Abkürzungs-Alias
   "G. Roumier" -- derselbe Fehlermodus, den `load_producer_overrides`'
   eigener Docstring bereits für "Jacques" (Jacques Tatasciore) dokumentiert.
   Behoben in dieser PR via `data/reference/producer_alias_overrides.csv`
   (kuratierter Exact-Match-Override, gleicher Mechanismus wie der
   bestehende Tatasciore-Eintrag) + Regressionstest
   (`data/tests/test_producer_match.py`).

Nach dem nächsten vollen DB-Rebuild (der beide Fixes enthält) sollten beide
Artefakt-Klassen aus den Top-Rankings verschwinden; eine aktualisierte
Top-20-Liste gehört in den PR-Beschreibungstext, nicht in dieses Dokument
(das die Methodik beschreibt, nicht einen Snapshot).
