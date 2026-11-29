# Bauplan: Historische Daten-Lücken schliessen (Backfill + Fetch-Härtung)

> **Status:** In Arbeit. Entstanden aus einem vollständigen Audit aller ~36
> Provider (2026-11-24): für jeden `load_*` in `data/build_db.py` wurde
> geprüft, ob ALLE Dateien im Samsung-Archiv
> (`/Volumes/samsung/winefeed-data/WeinAuktionspreise/`) tatsächlich vom
> jeweiligen Loader erfasst werden. Auslöser war ein Race-Condition-Bug beim
> Koppe-Rebuild (DB-Build lief, während der Archiv-Sync noch schrieb) — das
> hat eine systematische Prüfung aller Häuser nötig gemacht statt nur
> Stichproben.
>
> **🔴 NEUER, VORRANGIGER FUND (2026-11-24, beim Verifizieren des Koppe-Fixes
> entdeckt): Doppelzählung, nicht nur fehlende Daten.** 57 Auktionen über
> 5 Häuser (hdh 83.841 Lots über 42 Auktionen, sylvies 11.994, winefields
> 4.851, finarte 4.039, koppe 902 — total ~105.627 doppelt gezählte
> Lot-Zeilen) werden aus ZWEI verschiedenen Archiv-Dateipfaden geladen, die
> dieselbe echte Auktion enthalten (bestätigt für koppe/10: identisches
> erstes Lot "Chateau Haut-Brion 1998, 6.000 EUR" in
> `Koppe/10.json` UND `Koppe/2026/08_August/auction-10.json`). Vermutete
> Ursache: ältere, datierte Archiv-Struktur (vor dem Manifest-System) +
> aktueller Fetcher kennt diese alten IDs nicht im Manifest und schreibt sie
> erneut flach ins Archiv — der Loader lädt dann beide. **Das betrifft die
> BEREITS AUSGELIEFERTE Produktions-DB, nicht nur offene Backlog-Arbeit —
> wird VOR dem Rest von Phase 1/2 behoben.** Siehe Phase 0 unten.

> **Arbeitsweise (zwingend, user-vorgegeben):** Strikt sequenziell, ein Punkt
> nach dem anderen. Ein Punkt gilt erst als erledigt, wenn (a) die Daten
> wirklich verarbeitet/gefixt sind, (b) ein Sanity-Check das mit echten
> Zahlen belegt, (c) Senior-Review vor Commit durchlaufen ist
> ([[feedback_senior_review_before_commit]]). Erst dann der nächste Punkt.
> Reihenfolge innerhalb einer Phase ist ein Vorschlag (aufsteigende
> Komplexität, um das Sanity-Check-Muster günstig zu etablieren), kein Dogma.

---

## Phase 0 — 🔴 Doppelzählung durch Mehrfach-Dateipfade pro Auktion fixen — ✅ erledigt

- [x] Vollen Umfang bestätigt: nicht nur die ersten 57 "exakt gleiche
  Lot-Zahl"-Fälle — eine strukturelle Prüfung (flacher Pfad `Haus/<id>.json`
  UND datierter Pfad `Haus/<jahr>/<monat>/<id>.json` für dieselbe
  auction_id gleichzeitig vorhanden) fand **119 Auktionen über 6 Häuser**
  (hdh 94, finarte 9, winefields 6, pandolfini **5 — auch der bestehende
  LIVE-Loader, nicht nur meine neue Legacy-Variante!**, besch-cannes 4,
  koppe 1) plus **sylvies** als eigenes Muster (6 Monate, .zip UND .json
  für dieselben Monate geladen — kein Pfad-, sondern ein Format-Duplikat).
  steinfels (146) und weinboerse (9) wurden geprüft und als FALSCH-POSITIV
  verifiziert — das sind reine Mehrseiten-Paginierungen derselben Auktion
  (`Resultfile1/2/3/4.json`), kein Duplikat.
- [x] Fix in `data/build_db.py`: neue `_dedupe_auction_files(files, id_fn)` —
  liest jede Kandidaten-Datei einmal vorab, gruppiert nach der Auction-ID,
  die der jeweilige Loader daraus bauen würde, behält pro ID nur die Datei
  mit den MEISTEN Lots (jeder Stichprobe von Hand bestätigte: die
  vollständigere Fassung ist nie eine disjunkte andere Auktion, immer
  dieselbe, nur evtl. unterschiedlich oft nachgefetcht). Angewendet auf
  `load_hdh`, `load_winefields`, `load_beschcannes`, `load_finarte`,
  `load_koppe`, `load_pandolfini` (Live-Loader). Für `load_sylvies_fetched`
  stattdessen gezielter Fix: überspringt jetzt Monate, die
  `load_sylvies_html` (die "volle Fidelity"-Quelle laut eigenem Docstring)
  bereits geladen hat, über die schon vorhandene
  `_sylvies_html_covered_months`-Prüfung.
- [x] Sanity-Check: strukturelle Duplikat-Abfrage nach dem Fix erneut
  laufen lassen (in-memory, gegen das echte Archiv) — **0 verbleibende
  Fälle**. Vorher/Nachher pro Haus (in-memory-Testlauf):
  hdh 569.785→342.114 (**-227.671**), sylvies-fetched 279.472→267.478
  (**-11.994**), winefields 93.838→88.987 (**-4.851**),
  besch-cannes 60.345→60.249 (**-96**), finarte 20.631→16.592 (**-4.039**),
  koppe 16.751→15.849 (**-902**), pandolfini (Live) 2.379→2.229 (**-150**).
  **Total: ~249.703 doppelt gezählte Lot-Zeilen entfernt** — deutlich mehr
  als die erste grobe Schätzung (105.627), weil die erste Abfrage nur
  exakt gleiche Lot-Zahlen fand, nicht alle flach/datiert-Paare mit leicht
  abweichender Zahl (z.B. 920 vs. 1018 bei hdh/1109 — derselbe Fall,
  nur zu unterschiedlichen Zeitpunkten nachgefetcht).
- [ ] **Noch ausstehend:** finaler Rebuild gegen die echte Samsung-DB mit
  allen Phase-0- UND Phase-1-Fixes zusammen (nicht einzeln, um nicht
  mehrfach einen 15-20-min-Vollbuild zu fahren) — läuft nach Abschluss von
  Pandolfini (Senior-Review) und den übrigen Phase-1-Punkten.

---

## Phase 1 — 6 Auktionshäuser: historische Rohdaten nachverarbeiten

Ziel pro Haus: ein Parser, der die bisher unverarbeiteten Rohdateien liest
und als zusätzliche Auktionen/Lots in die Master-DB einspeist (zusätzlich zum
bestehenden Loader, keine Ersetzung). Jeder Parser landet als eigene
`load_<haus>_legacy`-Funktion (oder äquivalent) in `data/build_db.py`, in
`HOUSES` registriert.

**Sanity-Check-Schema je Haus (Mindestanforderung):**
1. Dateianzahl vorher/nachher: wie viele Rohdateien wurden gelesen vs. wie
   viele existieren tatsächlich im Archiv (100% Abdeckung oder begründete
   Differenz, z.B. Index-/Leerdateien).
2. Stichprobe: mindestens 2 Dateien manuell gegen die Live-Lot-Liste in der
   DB geprüft (Weinname, Preis, Datum stimmen).
3. `_validate_gates` läuft ohne neue Fehler durch (Duplicate-Lot-Warnungen,
   Foreign-Key-Check etc.).
4. Vorher/Nachher-Zeilenbilanz dokumentiert (Auktionen+/Lots+ pro Haus).

### 1. Pandolfini — ✅ vollständig erledigt (alle 3 wiederherstellbaren Auktionen)
- [x] Rohdateien gesichtet: **3** wiederherstellbare historische Auktionen
  (11.12.2015, 15.04.2016, 20.10.2016). `2018/Catalogo_vini_ottobre_bassa.pdf`
  (29./30.10.2018) ist NUR ein Vorverkaufskatalog (188 Seiten, ausschliesslich
  "Euro X/Y"-Schätzpreise, kein "Price realized" je gefunden) — kein
  Ergebnis je archiviert, nicht wiederherstellbar, kein Fund.
- [x] Erste Runde fand 2 Auktionen (HTML-basiert) + stellte die dritte
  (Ottobre2016) zurück, weil ein erster Spalten-PDF-Prototyp nur 194/255
  Lots schaffte. **Senior-Review (automatisch vor jedem Commit) deckte dabei
  einen weiteren, schwereren Fund auf**, bevor committed wurde: die
  2015-12-11-Auktion hatte eigentlich 256 verkaufte Lots
  (`sold-unsold-list-2015.pdf`), die erste Fassung hatte davon nur 91 aus
  den HTML-Seiten geladen — 177 echte, preisbelegte Lots fehlten. Das
  bestätigt nochmal, warum die Senior-Review-Pflicht vor jedem Commit
  wichtig ist (siehe [[feedback_senior_review_before_commit]]).
- [x] **Generischer, spalten-bewusster PDF-Katalog-Parser gebaut**
  (`_pandolfini_catalog_lots`, `_pdf_lot_price_table` in `data/build_db.py`)
  statt die Lücke nur zu dokumentieren — Nutzer-Entscheidung im Chat:
  "Generellen Parser jetzt bauen". **Schlüssel-Fix:** Los-Nummern stehen in
  ~22pt-Schrift, aller andere Text in ~8.5pt — Erkennung über Schriftgrösse
  statt über eine monotone Ziffernfolge-Heuristik behob zwei false-positives
  auf einen Schlag (eine einzeln umgebrochene Mengenangabe wie "6 bt" wurde
  fälschlich als neue Losnummer erkannt und hat den VORHERIGEN Lot-Block
  abgeschnitten; Losnummern mit Sternchen-Suffix wie "180*" wurden von der
  reinen Ziffern-Regex gar nicht erkannt). Ergebnis: **255/255** (Ottobre2016)
  bzw. **280/280** (2015-12-11, inkl. der 5 Showcase-Lots, die vorher nur aus
  dem HTML bekannt waren) Katalog-Einträge, keine leeren Blöcke mehr.
- [x] Encoding-Bug (2016-04-15-Pfad, HTML): Seiten deklarieren `iso-8859-1`,
  tatsächlich aber `cp1252` (€-Zeichen = Byte 0x80) — behoben.
- [x] Einzelwert-Schätzpreis-Bug (kein "/", z.B. nur "€ 1.500") gefixt:
  wurde vorher silently auf `None` gesetzt statt als low=high gespeichert.
- [x] Sanity-Check je Auktion (alle in-memory gegen das echte Archiv
  verifiziert): 2015-12-11 → 280 Lots total, 256 mit Preis, 280 mit
  Weinname, 0 Duplikate; 2016-10-20 → 255 Lots, 207 mit Preis, 255 mit
  Weinname, 0 Duplikate; 2016-04-15 (unverändert HTML-basiert, Preis-Zahl
  261 Verkauft gegen `Resultat_2016.pdf`s eigene 261 Verkaufszeilen exakt
  gegengerechnet) → 276 Lots, 261 mit Preis. `PRAGMA integrity_check` ok.
  Stichproben (Lot 1 "Salon", 1.562€; Lot 100 "Château Lafite Rothschild
  2000", 2.280€; Ottobre2016 Lot 1, 2.818€) direkt gegen Rohtext verifiziert.
- [x] **Noch nicht in die echte Master-DB eingespielt** — läuft im finalen
  Rebuild am Ende von Phase 1 (siehe unten), nicht einzeln, um nicht
  mehrfach einen 15-20-minütigen Vollbuild zu fahren.
- [ ] **Bekannter, NICHT neu eingeführter Nebenbefund (Senior-Review):**
  Mehrflaschen-/Magnum-Lots (z.B. "1 bt DMg") werden weder hier noch im
  bestehenden `load_pandolfini` (Live-JSON-Loader) korrekt in
  `bottle_size_dl`/`quantity` aufgelöst — betrifft 162/276 bestehende UND
  einen Teil der 811 neuen Zeilen. Das ist eine vorbestehende, auftrags-
  übergreifende Datenqualitätsfrage (nicht Teil von "fehlende Auktionen
  nachladen"), separat vormerken, nicht hier blockieren.

### 2. Sothebys — ⏸ zurückgestellt nach Versuch (deutlich aufwändiger als erwartet, siehe unten)
- [x] Nutzer-Entscheidung im Chat bestätigt: genereller spalten-bewusster
  Parser sollte gebaut werden (gilt für Sothebys UND Pandolfini-Ottobre2016
  — Letzteres ist bereits fertig, siehe Punkt 1).
- [x] Katalog-Layout analysiert: 2-spaltig (nicht 3 wie Pandolfini), Los-
  Nummer sitzt MITTEN im Block (nach Weinname/Beschreibung, vor den 3
  "per lot: <WÄHRUNG><Spanne>"-Zeilen GBP/USD/EUR) statt am Blockanfang —
  brauchte eine eigene Segmentierungslogik (Pandolfinis "Marker startet
  Block" passt hier nicht).
- [x] Font-Unterscheidung gefunden (Los-Nummer in "...-Book", Fliesstext in
  "...-Light", gleiche Grösse 9.5pt — anders als Pandolfini, wo die Grösse
  selbst der Marker war).
- [ ] **Abgebrochen nach drei Iterationen, weil die Spaltenposition NICHT
  konstant ist**: Recto/Verso-Seiten (Druck-Bindung) verschieben die
  Spalten-x-Positionen zwischen z.B. x0≈35/301 und x0≈48/314 abwechselnd,
  UND die Font-Namen-Zuordnung über Zeichen-Position war zusätzlich
  fehleranfällig (Rundungs-Mismatch) — mit `extract_words(extra_attrs=...)`
  statt manueller Zeichen-Positions-Lookup-Tabelle gefixt, aber selbst
  danach nur **151 von 403 Lots** auf der ersten geprüften Auktion
  (L11710, 05.10.2011) zuverlässig erkannt — zu unvollständig für einen
  stillen Import, und mit noch unbekannter Ursache für die verbleibende
  Lücke.
- [ ] **Entscheidung: zurückgestellt, NICHT weiter Zeit investiert jetzt** —
  Begründung: 10 Auktionen mit mindestens 2 Katalog-Vorlagen (L-London,
  weitere HK/N-Varianten ungeprüft) bei bereits 3 gefundenen Encoding-/
  Positions-Problemen auf nur EINER Auktion ist ein deutlich größeres,
  unsicheres Aufwands-Fass als Pandolfini war. Steinfels/Weinboerse (vom
  Nutzer am Anfang der Session explizit als wichtig genannt, AUEX-Plattform)
  und MunichWineCompany/Koppe-Rest haben Priorität — Sothebys wird NACH
  diesen fortgesetzt, nicht verworfen. Alle Zwischenergebnisse/Skripte
  liegen im Scratchpad (`sothebys_catalog3.py`), nicht committed (noch
  nicht zuverlässig genug für Produktionscode).

<details>
<summary>Ursprünglicher Befund vor dem Parser-Versuch (unverändert als Kontext)</summary>

~10 Auktionen, 2011–2015 — **grösser/härter als erster Audit dachte**
- [ ] Rohdateien klassifiziert (2026-11-24, voller Scan aller 32 PDFs via
  pdftotext + Grep): zwei Dateitypen pro Auktion (plus ein paar
  Nicht-Treffer wie der 2015 Annual Report und eine Navigationsseite,
  beide ignoriert):
  - `<SaleNr>-Results.pdf` (oder `Results<SaleNr>.pdf`, `<SaleNr>_Results.pdf`):
    kurz (2-8 Seiten), **reine Lot/Preis-Tabelle ohne Weinnamen**
    (`LOT GBP  LOT GBP  LOT GBP ...` mehrspaltig) — genau wie Pandolfinis
    Ottobre2016-Preistabelle, aber SAUBER (einfaches Tabellenformat, kein
    Katalog-Rauschen).
  - `<SaleNr>-SALE.pdf` (bzw. `-t.pdf`, `_wine.pdf`): lang (64-236 Seiten),
    **voller Katalog mit Weinname + Beschreibung + Schätzpreis, aber OHNE
    Resultate** — 2-spaltiges Layout, Losnummer steht als kleine Zahl vor
    der Mengenangabe ("1   9 bts (cn)"), Schätzung als "per lot: £X-Y"
    (zusätzlich parallel in USD/EUR, nur GBP relevant).
  - Gleiche Problemklasse wie Pandolfini-Ottobre2016: Preis und Weinname
    stehen in ZWEI verschiedenen Dokumenten, müssen über die Losnummer
    gejoint werden — aber hier für **~10 Auktionen statt 1**, mit
    mindestens 2 erkennbaren Katalog-Vorlagen (Londoner `L*`-Sales 2-spaltig
    wie oben gezeigt; `HK*`/`N*`-Sales noch nicht einzeln geprüft, evtl.
    weitere Layout-Varianten).
  - Nicht relevant (geprüft, verworfen): `Sotheby's Wine 2015 Annual Report.pdf`,
    `Sotheby's | Auctions...pdf` (Navigationsseite), `04042015.pdf`/`14112015.pdf`
    (noch unklar, niedrige Priorität, kein Results-Pendant gefunden)
- [ ] Parser-Versuch: siehe oben, abgebrochen bei 151/403 Lots, zurückgestellt.

</details>

### 3. MunichWineCompany — ✅ erledigt (8 von 8 wirklich erhaltenen Auktionen, 8.394 neue Lots)
- [x] Vollständige Dateityp-Prüfung über ALLE 27 Monatsordner (nicht nur die
  vom Erst-Audit vermuteten ~11): April2023 (64 Dateien), September2020
  (57), September2021 (61) sind **zu 100% tote Fehlerseiten** (exakt
  944 Bytes, identischer "veralteter Link"-Platzhaltertext) — keine
  echten Daten, nichts zu holen. Die numerischen Jahresordner (2007-2024)
  enthalten `.json` und sind bereits vom bestehenden Loader erfasst.
  März2016/September2015/Oktober2018/Maerz2021 sind einzelne PDF/XLS-
  Dateien (anderes Format) — nicht verfolgt, niedrigeres Volumen, bei
  Bedarf separat.
- [x] **8 wirklich echte historische Auktionen** gefunden und geladen.
  **Senior-Review fand 3 weitere echte Bugs, alle gefixt:** (1) Region/
  Mengenangabe waren an falscher Position gelesen (fixe `body[N]`-Indizes
  statt Muster-Suche) und kamen bei praktisch jedem Lot als `None` zurück
  — jetzt per Pattern-Suche robust gegen variable Zeilenzahl gefunden;
  (2) 3 der 8 Daten (Juni2016, September2019, November2019) waren bereits
  SPARSAMER im bestehenden JSON-Loader vorhanden (z.B. Juni2016: nur 160
  von 1.176 Lots, unter numerischen IDs `154`/`156`) — hätte doppelt
  gezählt; jetzt fragt der Loader vor dem Laden die schon vorhandenen
  `lot_no`s für dasselbe Datum ab und überspringt sie, statt die
  7x-vollständigere HTML-Fassung entweder zu duplizieren oder ganz zu
  verwerfen; (3) Herkunfts-Datei zeigte für JEDEN Lot auf die zuletzt
  verarbeitete Seite statt die tatsächliche — jetzt pro Lot korrekt
  mitgeführt. **Finale Zahl nach allen Fixes: 7.974 neue Lots** (nicht
  8.394 — die Differenz sind genau die beim bestehenden JSON-Loader schon
  vorhandenen, korrekt nicht doppelt geladenen Lots).
- [x] Format: Fliesstext-Listen-Seiten (kein Spalten-Layout wie bei
  Pandolfini/Sothebys — viel einfacher), Lot-Block endet immer am Link
  "» merken", Preis als "Zuschlag bei EUR X" (= hammer, nur bei verkauft)
  bzw. nur "EUR X - Y" (Schätzung) bei unverkauft.
- [x] **Zweite Senior-Review (Multi-Agent) fand 6 weitere echte Bugs, alle
  gefixt:** Pagination-Ziffern ("11","12",...,"19") konnten fälschlich als
  Losnummer erkannt werden (jetzt ausgeschlossen: echte Losnummer steht
  nie direkt vor einer weiteren nackten Zahl); Region-Regex erkannte eine
  nackte Jahreszahl in Klammern wie "(2015)" fälschlich als Region (jetzt
  Ziffer-Only ausgeschlossen); Dedup gegen den bestehenden JSON-Loader
  verglich lot_no ohne führende Nullen zu normalisieren; Titel-Suche brach
  beim ERSTEN title-Tag ab statt bei einem mit erkennbarem Datum (hätte
  den Datums-Dedup für genau die 3 überlappenden Monate lautlos
  deaktiviert); doppelte Preis-Parsing-Funktion entfernt (euro_int
  wiederverwendet statt eigene Kopie); Dedup zwischen den zwei
  Namenskonventionen (live-wineauction-pN.html vs. ResultatfileN.html)
  bevorzugt jetzt explizit die Kopie MIT Zuschlag statt blind die zuletzt
  verarbeitete Datei zu nehmen. Alle Fixes erneut gegen das echte Archiv
  verifiziert (gleiche 7.974 Lots, 0 Cross-Auktion-Duplikate, 0
  Jahreszahl-als-Region-Fälle).
- [x] **Fund: November2017 ist eine ECHTE, aber UNVOLLSTÄNDIGE Aufnahme**:
  alle 68 archivierten Seiten enthalten identisch dieselben ersten ~20
  Lots — ein Paginierungs-Bug im ursprünglichen Scrape-Lauf selbst (nicht
  mein Parsing), der Rest dieser Auktion wurde nie wirklich erfasst.
  Geladen mit den echten 20 Lots, nicht übersprungen, aber als bekannte
  Lücke dokumentiert — nicht weiter rekonstruierbar ohne die Originalseite.
- [x] Sanity-Check: rohe Lot-Nummern-Lücken pro Auktion geprüft — Juni2016
  (0 Lücken, 1-1176 lückenlos), September2016/November2018 (2-3 Lücken,
  plausibel = vom Haus zurückgezogene/nie vergebene Nummern wie bei
  Koppe/Pandolfini), November2016/Oktober2018 (~160-260 verstreute
  Einzel-Lücken, gleiche plausible Erklärung, KEIN systematisches Muster
  wie bei November2017). 0 doppelte `lot_no` über alle 8 Auktionen.
  `PRAGMA integrity_check` ok. Datum korrekt aus Titel-Text extrahiert
  (Bug gefixt: einstellige Tage/Monate wie "4.06.2016" wurden zunächst
  nicht erkannt).
- [ ] Noch nicht in die echte Master-DB eingespielt — läuft im finalen
  Rebuild am Ende von Phase 1.

### 4. Koppe — Teil A ✅ erledigt (44 Auktionen, 2015-2024, 51.136 neue Lots); Teil B offen
- [x] **Umfang neu vermessen**: nicht nur "2015-2020" — die Katalog/
  Ergebnis-PDF-Paare reichen durchgehend von **2015 bis 2024** (volle
  Inventur der ganzen Koppe-Verzeichnisstruktur: **44 vollständige
  Paare**, plus 10 bestätigte, echte Lücken — 8x nur Katalog ohne
  Ergebnis irgendwo im Archiv, 1x nur Ergebnis ohne Katalog
  [September 2019, Weinnamen nicht rekonstruierbar], 1x zunächst
  fälschlich als Lücke gezählt, dann als echtes Paar erkannt
  [September 2016: `katalog.pdf` ohne Nummer im Dateinamen + separates
  `357_Ergebnis.pdf` — beide über den Header-Datumsabgleich
  "Ergebnis Düsseldorf, 10.09.2016" bestätigt zusammengehörig]).
  Format: Ergebnis-PDF ist eine einfache "Lotnr./Preis"-Tabelle
  (wiederverwendbar mit `_pdf_lot_price_table`, bereits gebaut für
  Pandolfini) — Katalog-PDF hat dasselbe 2-spaltige "Marker-mitten-im-
  Block"-Layout wie Sothebys, aber mit einem robusten, positions-
  unabhängigen Erkennungsmerkmal (siehe unten), das bei Sothebys fehlte.
- [x] **Löser-Signal gefunden**: die Losnummer ist das einzige fette
  ~10pt-Wort unmittelbar links vom wörtlichen "EUR" auf seiner eigenen
  Datenzeile — unabhängig von jeder angenommenen Spalten-x-Position
  (bricht deshalb NICHT wie ein x0-Anker-Ansatz über die beiden
  Katalog-Ären hinweg, die unterschiedlich breite Ziffern-Einrückungen
  haben).
- [x] **6 echte, beim Validieren gefundene und gefixte Bugs** (alle
  gegen das echte Archiv nachverifiziert, nicht nur angenommen):
  Ziffern-Einrückung verschiebt sich zwischen den Ären (1-stellige vs.
  2-stellige Losnummern); zwei Lose (je eines pro Spalte) können auf
  exakt dieselbe gerundete Zeilen-Höhe fallen, wodurch "EUR" zweimal
  auf einer zusammengeführten "Zeile" auftaucht; eine Jahrgangszahl im
  Titel kann fälschlich als Losnummer gelesen werden, wenn sie auf
  derselben zusammengeführten Zeile wie die echte Losnummer landet
  (gelöst: immer das EUR-nächste, nie das am weitesten linke Kandidat);
  die Spaltengrenze für die Textzuordnung darf nicht in der Mitte
  zwischen den beiden Markern liegen (Spalte 1's eigener umgebrochener
  Text reicht weiter nach rechts als ihr eigener Marker); Weinidentität
  eines "mehrere identische Flaschen als getrennte Lose"-Laufs kann von
  Spalte 0 direkt in Spalte 1 derselben Seite ODER über einen
  Seitenumbruch weiterlaufen (nicht nur innerhalb einer Spalte); ein
  Lot mit mehreren verschiedenen Weinen ("Mixed Lot") hätte sonst den
  ZWEITEN Weinnamen fälschlich als "Region" des ERSTEN gespeichert.
- [x] **Senior-Review Runde 1 fand 1 weiteren echten, gravierenden
  Befund**: Titel-Text, der physisch am UNTEREN Rand einer Spalte/Seite
  steht (weil er zum NÄCHSTEN Marker gehört, der erst in der nächsten
  Spalte/Seite folgt), fiel nach dem alten Pro-Spalte/Pro-Seite-
  Block-Schnitt einfach heraus (galt als "Rest nach dem letzten
  Marker", wurde nie irgendeinem Block zugeordnet) — konkret
  nachgewiesen an Los 149 (23.05.2015): ein Chateau-Rayas-"Pignan"-
  Titel ging verloren, das Lot wurde fälschlich als reines "Prieure
  Saint Jean de Bebian" statt als korrektes Mixed Lot gespeichert.
  **Komplett neu gelöst**: jedes Wort bekommt einen global sortierbaren
  Schlüssel `(Seite, Spalte, Zeilen-Höhe)`; ein Block ist einfach jedes
  Wort, dessen Schlüssel zwischen zwei aufeinanderfolgenden Markern in
  dieser GLOBALEN Reihenfolge liegt — Lese-Reihenfolge und Block-
  Zuordnung sind jetzt dieselbe einzige Operation, kein Spalten-/Seiten-
  Reset mehr. 3 weitere, kleinere Review-Befunde (stiller Datei-Pfad-
  Skip bei Unicode-Normalisierungs-Unterschieden auf anderen
  Dateisystemen, Code-Duplikat, redundante Guard-Klauseln) ebenfalls
  gefixt.
- [x] **Senior-Review Runde 2 fand 2 weitere echte Befunde, beide mit
  echten Zahlen belegt:** (1) `to_float("0,375") * 10` liest das Komma
  als TAUSENDER-Trennzeichen (`to_float`s eigene Heuristik für eine
  3-stellige Zifferngruppe nach dem Komma), liefert 3750.0 statt 3.75
  — betraf 1.284 Halbflaschen-Lose. Gefixt über `parse_dl(size.replace(
  ",", ".") + " l")` statt `to_float(size) * 10`. (2) Beide Titel-
  Regexe verlangten zwingend das Einheiten-Token "l" nach der
  Grössenzahl — bei bis zu 125 von 51.132 Losen fehlt "l" im Titel
  ganz (z.B. 23052015/Los 85: "Guigal, Etienne Chateauneuf-du-Pape
  1999 0,75" ohne jedes "l"), wodurch Jahrgang UND Grösse komplett
  verloren gingen. Gefixt durch `(?:l\b)?` (optional). **Beim Fixen
  selbst eine Regression gefunden und ebenfalls gefixt**: ein Titel
  mit Jahrgang aber GAR keiner Grösse (Los 507, "...2007" ohne
  jede Zahl danach) wurde jetzt vom "kein-Jahrgang"-Regex-Tier
  fälschlich VOR dem "nur-Jahrgang"-Tier probiert und der Jahrgang
  selbst als "Grösse" gelesen — gelöst über eine dritte Regex-Stufe
  (`_KOPPE_PDF_TITLE_VINTAGE_ONLY_RE`), die zwischen den beiden
  bestehenden Stufen probiert wird.
- [x] **Nach Runde 2 selbst gefunden, bei einer gezielten Sanity-Sweep
  über `bottle_size_dl` (Schwelle >60dl, dann >300dl verschärft):** zwei
  weitere, bis dahin unentdeckte Titel-Varianten lieferten unmögliche
  Flaschengrössen (248 betroffene Lose über alle 44 Auktionen, Werte
  bis 20170.0dl). (1) **Namens-eigener Zahlencode vor dem echten
  Jahrgang** (23052015/Lose 1706-1709, "Arthur, David Cabernet
  Sauvignon Elevation **1147** 1997 0,75 l"; auch bei Weingut Egon
  Müller "Versteigerungswein **2011** 1999 0,75 l" und Lagavulin-Whisky
  "Bottled **2004** 1988 1,0 l", wo die erste Zahl ein Cuvée-/Block-
  Code bzw. ein Versteigerungs-/Abfüll-Jahr ist, nicht der Jahrgang):
  der ungierige "Name"-Teil des Regex stoppte bei der ERSTEN 4-stelligen
  Zahl als "Jahrgang" und griff die NÄCHSTE Zahl (selbst eine
  Ganzzahl ohne Komma) als "Grösse". (2) **Cask-Strength-Whisky-
  Alkoholgehalt** (18032017/Los 955, "...Uigeadaik The Ultimate
  Traditional Strength, 54,2 % Vol. ... 0,7 l Schottland" — der
  Alkoholgehalt ist selbst eine Dezimalzahl, 54,2%, nicht rund). **Ein
  einziger, gut belegter Fix für beide**: jede echte Grösse in diesem
  Archiv hat IMMER ein Komma/Punkt (0,75 / 1,0 / 0,375 / 12,0 ...),
  während jede fehlerhaft gegriffene Zahl eine Ganzzahl ohne
  Dezimaltrennzeichen war (1988, 46, 40, 163, 325 ...) ODER direkt von
  "%" gefolgt wird — beides jetzt im Grössen-Regex-Pattern ausge-
  schlossen (`\d+[.,]\d+` statt `[\d.,]+`, plus negativer Lookahead
  `(?!\s*%)`), was den Regex-Mechanismus selbst zur richtigen Zahl
  zurück-backtracken lässt. Nach dem Fix: **0 von 51.132 Losen** mit
  `bottle_size_dl > 300` (vorher 248), Gesamt-Lot-Zahl unverändert, alle
  14 Unit-Tests grün (2 neue Regressionstests für diese beiden Fälle).
- [x] **Pro-Auktion-Gate**: wenn mehr als 2% der Ergebnis-Lose keinen
  Katalog-Treffer finden, wird die GANZE Auktion mit lauter WARN-
  Meldung übersprungen statt stillschweigend unvollständige Preis-
  Zeilen einzuspielen — bei allen 44 Auktionen nie ausgelöst.
- [x] **Sanity-Check** (isoliert gegen das echte Archiv, alle 44
  Auktionen zusammen, NACH allen oben genannten Fixes): **51.136 neue
  Lots** (51.132 aus dem Katalog-Parser + 4 Lose, die nur im Ergebnis,
  nicht im Katalog auftauchen — über alle 44 Auktionen verteilt, je
  1, weit unter dem 2%-Gate pro Auktion), `PRAGMA integrity_check` ok,
  0 Lot-Nummer-Duplikate innerhalb einer Auktion, 7 Lose mit Zuschlag
  unter der unteren Schätzung (0,014% von 51.132 — geprüft, betrifft
  die von der Titel-Regex unabhängige EUR-Datenzeile, nicht vom
  heutigen Fix verursacht, plausibel echte Reserve-nicht-erreicht-
  Fälle). Weinname fehlt bei nur 4 von 51.136 Losen (99,99%). 3.525
  Lose korrekt als `mixed_lot=1` erkannt. Ein Ad-hoc-Check "Grösse ↔
  Mengen-Text" (z.B. "3,0" sollte "Doppelmagnum" im Mengen-Text
  ergeben) schlägt bei 295 Losen fehl — geprüft und als Fehlalarm der
  Prüfung selbst bestätigt: das Haus schreibt im Mengen-Feld immer
  schlicht "1 Flasche", unabhängig vom tatsächlichen Format, kein
  Parser-Fehler. Stichproben (Los 1-14 der Auktion 483 UND der
  Auktion 429, Los 149 der Auktion vom 23.05.2015, plus alle oben
  namentlich genannten Bug-Lose einzeln nachverifiziert) Zeile für
  Zeile exakt gegen den Rohtext verifiziert.
- [x] **Auktions-ID-Schema**: `legacy-<Hausnummer-oder-Ergebnisdatum>`
  unter dem bestehenden `koppe`-Provider (nicht als eigener Provider —
  Review-Befund: ein eigener Provider hätte `PROVIDER_LOCATIONS`/
  Premium-Policy für dieses Haus nicht mehr automatisch mit-geerbt).
  0 Kollisionsrisiko mit den bestehenden kleinen Ganzzahl-IDs (1-15,
  2026er Live-Loader).
- [ ] **Teil B (3 Auktionen 2026, Wayback)**: noch offen. Echtes
  URL-Schema inzwischen gefunden (`?site=auktiondetail&section=
  artikel&cat=<Los>&auid=<Auktion>&aid=<Seite>`) — "cat" ist pro LOS,
  nicht pro Auktion, die ursprüngliche Notiz "cat=518/519/520" muss
  also nochmal gegen die echten `auid`-Werte der 3 fehlenden Auktionen
  geprüft werden, bevor hier weitergemacht wird.

### 5. Steinfels — ✅ erledigt (63 Auktionen, 2004-2020, 96.855 neue Lots)
- [x] **Umfang deutlich grösser als beide ursprünglichen Schätzungen**
  ("~54 Auktionen #325-378 2004-2015" bzw. der revidierte "ab 2014"-Plan):
  die traditionelle Saal-Auktionsreihe (eigene Nummerierung, parallel zur
  2016+ "eAuktion"-Online-Plattform, die bereits vom bestehenden
  `_load_weinauktion_json`/`_load_steinfels_resultfile_json`-Loader erfasst
  wird) läuft nicht nur bis 2015, sondern **durchgehend bis September
  2021** (#325-401) — erst danach ausschliesslich Online-Plattform.
  Vollständig gesichtet: 325-395 ergeben **63 wiederherstellbare
  Auktionen** (29x "bar" nummeriert 2004-2009 ohne eigenen Resultate-
  Dateinamen, 34x mit "Resultate"/"Ergebnis"-Namen 2009-2020), alle mit
  dem GLEICHEN einfachen Tabellenformat (`[Lot Nr.] Produkt Menge Jahrgang
  Zuschlag`, pdftotext -layout reicht, kein Sothebys-artiges Zwei-
  Dokumente-Problem — Lotliste/Katalog werden für die Haupt-Extraktion
  gar nicht gebraucht, nur als Datums-Beleg, siehe unten).
- [x] **Generischer Parser gebaut** (`_steinfels_legacy_pdf_rows`): Spalten-
  Positionen werden PRO SEITE frisch aus der jeweils wiederholten
  Header-Zeile ermittelt (nicht als fixer Offset angenommen) — **echter,
  gefundener Bug dabei**: `pdftotext` hängt das Seitenumbruch-Formfeed-
  Zeichen direkt vor den Zeilenanfang der nächsten Seite, ohne Zeilen-
  umbruch dazwischen — das verschiebt die aus der Header-Zeile gelesenen
  Spalten-Offsets dieser Seite um 1 Zeichen nach rechts gegenüber den
  (unverschobenen) Datenzeilen darunter und hätte sonst auf JEDER
  Folgeseite (ab Seite 2) praktisch alle Zeilen als "nicht parsebar"
  verworfen. Gefixt durch `out.replace("\x0c", "\n")` vor dem Parsen.
  Batch-verifiziert gegen alle 63 Dateien: 0 "bad lines", 0 Lot-Nummer-
  Duplikate pro Auktion.
- [x] **Datierung ohne Tagesgenauigkeit im Dateinamen/Header gelöst über
  Primärquelle, nicht Metadaten-Raten**: für die neuere "Ergebnisliste
  Auktion NNN"-Kopfzeile (2016+) fehlt das Datum; gelöst über die
  gepaarte Katalog-PDF ("Samstag, DD.M.YYYY"). Für 3 Auktionen (372, 375,
  376) fehlte auch das — gelöst über die JEWEILS VORANGEHENDE Auktion's
  eigenen Katalog, der die nächsten 1-4 geplanten Termine nennt ("Die
  nächsten Auktionen sind wie folgt geplant: Samstag, 14. Juni" in 371's
  Katalog → 372 = 2014-06-14 usw.) — eine PDF-Erstellungsdatum-Vermutung
  stimmte hier zufällig exakt überein, wurde aber nur als Bestätigung
  genutzt, nicht als alleinige Quelle (siehe Weinboerse unten, wo genau
  diese Vermutung bei einer Auktion NACHWEISLICH falsch gelegen hätte).
  355 ist ein echter, geprüfter Quellen-Widerspruch (Dateiname
  "13032010" = Samstag, Header-Text selbst sagt "Sonntag, 14. März 2010")
  — Dateiname/Samstag-Konvention übernommen, Diskrepanz dokumentiert statt
  stillschweigend eine Variante gewählt.
- [x] **2 Auktionen in dieser Serie bewusst NICHT aufgenommen** (gleiche
  Güteklasse Entscheidung wie Sothebys/Koppe-Zurückstellung): 371
  (08.03.2014) — einzige "Resultate"-Datei ist eine reine Lot/CHF-Tabelle
  OHNE Weinnamen, bräuchte einen Join gegen die eigene Lotliste-xlsx
  (gleiches Zwei-Dokumente-Problem wie Sothebys/Koppe, nur für 1 Auktion
  statt ~10/40); 380 (11.06.2016) — der "Resultate"-Ordner (23 Dateien)
  ist keine Ergebnistabelle, sondern ein Browser-Screenshot-zu-PDF der
  Lot-Suchseite, UND zeigt bei genauer Prüfung Inhalt der FALSCHEN Auktion
  (381 statt 380) — die Aufnahme selbst ist unzuverlässig, nicht nur
  anders formatiert. 378 (21.11.2015) hat einen Katalog, aber nachweislich
  keine Resultate-Datei im Archiv — kein Parser-Fund, echte Lücke.
- [x] **Senior-Review (automatisch vor Commit) fand 2 echte Befunde:**
  (1) Lots, bei denen das Produkt-Feld selbst z.B. "1975-1982 mixed" oder
  "CHAMPAGNE mixed" lautet (mehrere verschiedene Weine/Jahrgänge als ein
  Lot), wurden als normales Einzelwein-Lot gespeichert, `mixed_lot` blieb
  leer — gefixt über eine zusätzliche `\bmixed\b`-Erkennung im Namen
  (3.838 von 96.855 Lots betroffen, jetzt korrekt geflaggt). (2) Lange
  Produktnamen werden bei manchen Lots an der Spaltenbreite abgeschnitten
  (z.B. Auktion 379 Lot 14: "...Grand Cru Saint-Emili" ohne das
  abschliessende "on") — **geprüft und bestätigt als echte
  Quell-PDF-Begrenzung, nicht behebbar**: mit `pdfplumber`'s Wort-
  Positionen direkt nachgewiesen, dass der Text "on" im PDF selbst gar
  nicht existiert (nicht nur von `pdftotext -layout` verschluckt) — exakt
  dieselbe Klasse von Befund wie bei den 2004-2008-Dateien schon bekannt,
  jetzt bestätigt dass es die GANZE Serie betrifft, nicht nur die alten
  Jahre. Dokumentiert, nicht fixbar (keine Daten zum Wiederherstellen).
- [x] **Sanity-Check** (in-memory gegen das echte Archiv, inkl. der
  bestehenden `load_steinfels`/`load_steinfels_staging`-Loader davor):
  **96.855 neue Lots über 63 Auktionen**, `PRAGMA integrity_check` ok,
  0 Lot-Nummer-Duplikate innerhalb einer Auktion (ausser einem bereits
  VOR dieser Session bekannten, unveränderten Altfall im 2002er-
  Staging-Sheet). Fill-Raten: Weinname 99.998%, Preis 85% (Rest
  nachvollziehbar unverkauft/zurückgezogen wie bei Koppe/Pandolfini),
  Jahrgang 87%, Menge 99%. Stichproben (384 Lot 1/70/77, 325 Lot 1/31)
  Zeile für Zeile exakt gegen den Rohtext verifiziert.
- [x] **Kollisions-Sonderfall 379 korrekt behandelt**: Auktion 379
  (05.03.2016) ist bereits UNVOLLSTÄNDIG über `load_steinfels_staging`
  geladen (464 von real 2062 Lots, gleiche `auction_id`) — statt eines
  pauschalen Datums-Dedup (wie bei MunichWineCompany) wird hier gezielt
  gegen die bereits vorhandenen `lot_no`s unter genau dieser `auction_id`
  dedupliziert. **Ein pauschales Datums-Dedup wäre hier nachweislich
  falsch gewesen**: Auktion 393 (2019-08-31) teilt sich ihr Kalenderdatum
  zufällig mit einer GÄNZLICH ANDEREN, kleineren Online-Auktion
  ("eAuktion 39", 217 Lots) — beide wurden korrekt als getrennte
  Auktionen geladen, geprüft über die jeweilige `auction_id`, nicht das
  Datum.
- [x] **Korrektur (2026-11-25, beim Start von Phase 2 bemerkt):** der
  Commit `e69a80f` und der erste Status-Report an den Nutzer nannten
  **97.319** als neue Lot-Zahl — das war der GESAMT-Lotstand unter allen
  63 `auction_id`s NACH dem Laden (inkl. der 464 bereits vorher über
  `load_steinfels_staging` geladenen Lots für Auktion 379), nicht die
  tatsächlich vom neuen Loader HINZUGEFÜGTE Zeilenzahl. Per direkter
  SQL-Abfrage bestätigt: `97319 - 464 = 96855`, exakt der vom Build-Log
  selbst gemeldete `steinfels-legacy +96855 lots`-Wert. Der Commit-Text
  bleibt unverändert (kein Amend ohne expliziten Nutzer-Wunsch), aber
  dieser Plan sowie alle künftigen Reports nutzen die korrekte Zahl
  96.855.

### 6. Weinboerse — ✅ erledigt (13 Auktionen, 2010-2019, 17.493 neue Lots)
- [x] **Format schwieriger als der erste Blick vermuten liess**: anders
  als Steinfels ist die Ergebnis-Tabelle ZWEI-SPALTIG (zwei komplette
  "Lot CHF Anz. Jahr Beschreibung"-Tabellen nebeneinander auf jeder
  Seite), mit Produzent als eigener Fliesstext-Zwischenüberschrift
  OBERHALB mehrerer Lots (nicht Teil der Tabelle) UND Fällen, in denen
  Menge/Jahrgang/Beschreibung eines Lots komplett auf die nächste Zeile
  umbrechen (nicht nur die Beschreibung). Trotzdem kein Zwei-Dokumente-
  Join nötig (Name+Preis in derselben Tabelle) — das unterscheidet es
  von Koppe/Sothebys.
- [x] **Generischer 2-Spalten-Parser gebaut** (`_wb_legacy_split_halves`
  + `_wb_legacy_parse_stream`): jede Seite wird anhand der zweiten
  "Lot"-Kopfzeilen-Position in zwei unabhängige, einspaltige Zeilen-
  Ströme zerlegt, die dann je für sich wie eine normale Tabelle verar-
  beitet werden. **Senior-Review (automatisch vor Commit) fand und
  bestätigte mehrere echte, nicht offensichtliche Bugs**, alle vor dem
  Commit gefixt und gegen das komplette 13-Auktionen-Set erneut
  verifiziert:
  - Produzenten-Kopfzeilen-Erkennung über GROSSSCHREIBUNG (erster
    Versuch) ist nachweislich falsch — "DOMAINE D'AUVENAY (Leroy)" und
    "ARTHUR BAROLET et Fils" sind echte Produzenten-Zeilen mit
    Kleinbuchstaben; über Einrückung (Spalte 0 = Kopfzeile, eingerückt =
    Beschreibungs-Fortsetzung) gelöst statt über Fallunterscheidung.
  - CHF-Tausendertrennzeichen ist manchmal ein Leerzeichen statt Apostroph
    (z.B. "1 140" = CHF 1140) — ohne Fix wurde das als "Preis=1,
    Menge=140" fehlinterpretiert und hat die GANZE Zeile falsch
    zerlegt. Gefixt über eine 3-Ziffern-Fortsetzungsregel (eine echte
    Mengenangabe ist praktisch nie 3-stellig).
  - Format-Kürzel-Liste war unvollständig (nur Fl./MG/DM/Div./Imp./Jero.
    angenommen) — echte Gegenprüfung über den gesamten Korpus fand auch
    IMP/IM, JER, ME (Melchior), BAL/BA (Balthazar); fehlende Kürzel
    führten dazu, dass die GANZE Zeile beim Fehlen eines Treffers als
    Produzenten-Kopfzeile fehlklassifiziert und das Lot komplett
    verworfen wurde (vor dem Fix: 14-32% "fehlende" Lot-Nummern pro
    Auktion, nach Prüfung gegen den Rohtext ALLE echte Parserfehler,
    keine echten Lücken).
  - Eine seltene (~0.5% der Lots), nicht zuverlässig auflösbare
    Spalten-Kollision (Preis- und Mengen-Ziffern ohne Leerzeichen
    zusammengeklebt, z.B. "3006 MG" = CHF 300/6x ODER CHF 30/06x —
    beides plausibel) wird jetzt erkannt und Lot-Nr./Einheit/Jahrgang/
    Beschreibung trotzdem gespeichert, Preis/Menge bewusst NICHT geraten
    (`None` statt eine falsche Zahl).
  - **Bug nach der Review selbst gefunden und gefixt** (Dict-Key-
    Mismatch: `"fl.": ...` in der Grössen-Tabelle vs. `.rstrip(".")`
    beim Lookup, der den Punkt vorher entfernt) — hat **bottle_size_dl
    für JEDE "Fl."-Zeile (den mit Abstand häufigsten Fall, >9000 Lots)
    auf `None` gesetzt**, obwohl alles andere korrekt war.
  - **2. Senior-Review-Runde fand 2 weitere echte, mit echten Zahlen
    belegte Befunde:** (1) Die Anz.-Spalte erlaubt (wie bei Steinfels)
    einen angehängten Grössen-Bruch ("24 3/8" = 24 Flaschen à 3/8-Liter)
    — der Code prüfte dafür nur `unit`, nicht `anz` selbst, wo der Bruch
    beim Fehlen eines Buchstaben-Kürzels tatsächlich landet (707 von
    17.493 Lots, 4%) — `bottle_size_dl` blieb für alle 707 `None` statt
    3.75dl. (2) Bei "JER" (Jeroboam) wurde blind zwischen Bordeaux-
    (50dl) und Champagne-Konvention (30dl) geraten, obwohl die
    tatsächliche Grösse praktisch immer direkt in der Beschreibung
    steht ("4.5L, OHK...") — bei allen 10 geprüften "4.5L"-Fällen wurde
    fälschlich 50dl statt der korrekten 45dl vergeben. Beide gefixt
    (Bruch aus `anz` extrahieren, explizite "NL"-Grösse vor der
    Konventions-Vermutung lesen) und erneut verifiziert: `bottle_size_dl`
    Fill-Rate jetzt 98% (vorher 94%, vor dem ersten Fix 0%).
- [x] **3 weitere Auktionen geprüft und als NICHT wiederherstellbar
  bestätigt** (keine Annahme, echte Dateiprüfung): 79 (13.11.2010) ist
  entgegen dem ersten Eindruck (Dateiname "79.pdf" sah wie ein Resultate-
  File aus) tatsächlich NUR ein 48-seitiger Vorverkaufskatalog, keine
  einzige Ergebnis-Tabelle enthalten; 81 (Resultate-Datei ist
  byte-identisch mit Auktion 80's eigener Datei — eine echte
  Archiv-Verwechslung, nur die separate "Nachbörse"-Restposten-Liste mit
  Ausrufpreisen statt Zuschlägen liegt für 81 vor, nicht verwendet); 85
  und 90 sind beide reine Auktionskataloge ohne zugehörige Resultate-
  Datei. 95 und 100 haben nur leere "Gebote"-Vorlagen (0 bzw. 6 von
  ~1500 Zeilen mit echtem Gebot, der Rest reine Formular-Nullen) — kein
  echtes Ergebnis archiviert.
- [x] **Datierung**: wie bei Steinfels wo möglich über Primärquelle
  bestätigt (Katalog/Ankündigung mit explizitem Datum für 86, 87, 91, 96,
  98, 99), sonst über PDF-Erstellungsdatum zurückgerechnet auf den
  vorherigen Samstag (dem einzigen Auktionstag dieses Hauses) — diese
  Heuristik wurde an den 5 primärquellen-bestätigten Fällen exakt
  nachgewiesen (0 Abweichung), bevor sie für 78/80/82/84/89/101
  (keine Primärquelle verfügbar) verwendet wurde. **Auktion 93 ist ein
  echter, dokumentierter Quellen-Konflikt**: Auktion 90's eigener
  Katalog (14 Monate im Voraus gedruckt) plante 93 für "05.09.2015",
  aber 93's eigene Ergebnis-Datei wurde laut Metadaten erst "Do 3. Dez
  2015" erstellt — eine 3-Monats-Lücke, die zu JEDER anderen Auktion
  dieses Hauses (durchgehend 1-5 Tage Erstellungs-Verzug) im Widerspruch
  steht. Das metadaten-gestützte Datum (28.11.2015) wurde übernommen,
  die Unsicherheit im Code dokumentiert statt stillschweigend eine
  Variante zu wählen.
- [x] **Kollisions-Check**: `load_weinboerse_legacy` nutzt bewusst das
  Präfix `legacy-` statt der blossen Haus-Auktionsnummer — Auktion
  "101" (diese Session, "WB 101" vom 09.11.2019) hätte sonst exakt mit
  der schon vorhandenen `auction_id="101"` der bestehenden Plattform-
  Loader-Zählung kollidiert, die aber eine GÄNZLICH ANDERE, 2024er
  Auktion ("WB 111", 09.11.2024) ist — ohne Präfix wären zwei echte,
  unabhängige Auktionen über `add_auction`s INSERT-OR-IGNORE-Fallback
  stillschweigend verschmolzen worden.
- [x] **Sanity-Check** (in-memory gegen das echte Archiv): **17.493 neue
  Lots über 13 Auktionen**, `PRAGMA integrity_check` ok, 0 Lot-Nummer-
  Duplikate. Fehlende Lot-Nummern pro Auktion (0-0.3% nach allen Fixes)
  Stichprobe für Stichprobe gegen den Rohtext verifiziert als echte,
  im Haus selbst zurückgezogene Nummern, keine Parser-Fehler. Fill-Raten:
  Weinname 90%, Produzent 99.6%, Preis 99.4% (98 ambige Spalten-
  Kollisionsfälle bewusst ohne Preis/Menge gespeichert statt geraten),
  Jahrgang 88%, Menge 99.4%, Grösse 98%. Stichproben (Lot 1/2/9 von
  Auktion 89, Lot "0" von Auktion 82) Zeile für Zeile gegen den Rohtext
  verifiziert.

### Abschluss Phase 1 (nach Punkt 6) — ✅ erledigt
- [x] Finaler, vollständiger `build_db.py`-Lauf gegen die Samsung-Disk
  (Archiv vorher nachweislich ruhig geprüft — kein Lock-File, kein
  laufender `rsync`/`build_db`-Prozess). Ergebnis: `providers=31
  auctions=9722 lots=4591991`, published nach
  `/Volumes/samsung/winefeed-data/wine_auction_prices.sqlite`.
- [x] Pro neu hinzugefügtem Haus direkt per SQL gegen die ECHTE DB
  verifiziert (nicht nur die isolierte In-Memory-Prüfung): steinfels-legacy
  **96.855** neue Lots (Build-Log `+96855`; die zuerst gemeldeten 97.319
  waren der GESAMT-Stand unter den 63 auction_ids inkl. 464 bereits
  vorher über `load_steinfels_staging` geladener Lots für Auktion 379 —
  siehe Korrektur in Punkt 5 oben), weinboerse-legacy **17.493** Lots über
  alle 13 `legacy-*` auction_ids (exakt wie im isolierten Test, inkl.
  korrekter Daten pro Auktion, keine Überlappung mit einem anderen
  Loader).
- [x] `_validate_gates` lief automatisch als Teil von `main()` ohne Abbruch
  (der Build wäre sonst nicht erfolgreich durchgelaufen). Das Log zeigt
  zwei WARN-Zeilen (12.753 "duplicate-lot-number LOAD bug"-Fälle,
  218.182 "gleiche lot_no, verschiedene Zeilen"-Fälle) — beide laut
  eigenem Log-Text **"not gated yet"/"needs a per-house review, not a
  build failure"**, also bewusst nicht harte Gates, sondern Dauer-
  Beobachtungsgrössen über ALLE Häuser (dominiert von ackerwines/
  langtons/winefields, nicht spezifisch durch steinfels-/weinboerse-
  legacy verursacht). Keine neue, durch diese Session eingeführte
  Regression gefunden.
- [x] `PRAGMA integrity_check` → `ok`.
- [x] Alle 4 real umgesetzten Häuser (Pandolfini, MunichWineCompany,
  Steinfels, Weinboerse) bereits einzeln committed und gepusht
  (`3689480`, `b380ebd`, `e69a80f`, `77675d3`); Sothebys/Koppe bewusst
  zurückgestellt (siehe Punkt 2/4 oben). Kein zusätzlicher Sammel-Commit
  nötig, da keine Code-Änderung mehr ausstand — nur der Rebuild selbst.

---

## Phase 2 — 5 Fetch-Lücken schliessen (nicht Loader-Bug, sondern "nie/nicht mehr gefetcht")

Ziel pro Punkt: Root Cause fixen, fehlende Daten nachholen, UND einen
Guardrail einbauen, der ein Wiederauftreten künftig automatisch sichtbar
macht (nicht nur den aktuellen Stand reparieren).

**Sanity-Check-Schema je Punkt:**
1. Root Cause bestätigt (nicht nur vermutet).
2. Fix angewendet, fehlende Daten nachgeholt (wo möglich) — mit Vorher/Nachher-Zahlen.
3. Guardrail/Regression-Schutz eingebaut (z.B. CI-Check, Assertion, Monitoring-Hinweis) und einmal bewusst gegen den alten Zustand getestet, dass er wirklich anschlägt.
4. Committen.

### 1. idealwine — ✅ erledigt (Discovery ersetzt, 2.218 neue Zuschläge nachgeholt)
- [x] **Root Cause bestätigt, nicht nur vermutet**: `algolia.idealwine.com`
  DNS tot (NXDOMAIN, von zwei unabhängigen Netzwerken bestätigt). War
  bereits in einem früheren Teil dieser Session mit `continue-on-error:
  true` auf dem CI-Step entschärft (Commit `8320abc`), damit der eine
  tote Schritt nicht mehr `process.yml` für alle 26 anderen Häuser
  blockiert — das war schon erledigt, nicht neu diese Runde.
- [x] **Neuer Fund dieser Runde**: nur `discover()` (Suche nach NEUEN
  Weinen) ist kaputt. `fetch()` (Preisverlauf für BEKANNTE Weine) läuft
  nachweislich unverändert weiter — live gegen mehrere aktuelle UND
  längst abgeschlossene Lose getestet, inkl. echter neuer Zuschläge bis
  2026-10-22. Der reale Such-Host/die Credentials, die der Browser
  heute für Pagination nutzt, waren über Build-Manifest, jeden
  erreichbaren JS-Chunk und mehrere URL/Slug-Varianten NICHT auffindbar
  — bräuchte einen echten Browser-Netzwerk-Trace, hier nicht verfügbar.
- [x] **Nutzer-Entscheidung**: Partial-Fix statt Vollpause oder weiterem
  Reverse-Engineering. `discover_known_products()` ersetzt die
  Algolia-Live-Suche durch eine statische Momentaufnahme
  (`data/idealwine_known_products.json`, 8.012 Produkt/Jahrgang-Paare,
  je mit einer eigenen historischen Zuschlags-`code` als Einstiegspunkt
  — live bestätigt, dass auch ein Monate alter, längst verkaufter `code`
  noch zur aktuellen Produktseite führt). Das deckt NUR bereits bekannte
  Weine ab, keine brandneuen — dokumentiert als bewusste Einschränkung,
  nicht verschwiegen.
- [x] **Senior-Review fand 1 echten Befund**: der Snapshot trug kein
  `format`-Fallback (die alte Algolia-Suche hatte `bottleSize` immer als
  Baseline) — bei einem Lot, dessen aktuelle Seite keine passende
  Varianten-Query mehr einbettet, wäre `format` stillschweigend auf
  `None` gefallen statt auf die zuletzt bekannte Grösse. Gefixt (Snapshot
  trägt jetzt `format` aus der jeweils gewählten Zuschlags-Zeile,
  `fetch()` überschreibt es weiterhin mit der Live-Seite, wenn vorhanden).
- [x] **Nachholen**: echter Lauf gegen das Samsung-Archiv, alle 8.012
  Snapshot-Einträge, 0 Fehlschläge, **2.218 neue Zuschläge** gefunden,
  als 1.154 Produkt/Jahrgang-Dateien unter `IDealwine_normalized/_delta/`
  archiviert, Checkpoint von 2026-07-30 auf 2026-11-06 vorgerückt.
- [x] **Guardrail**: `run_idealwine_delta.py` bricht jetzt mit lautem
  `##[error]` ab, wenn mehr als 20% der Snapshot-Einträge fehlschlagen
  (Indiz für eine erneute Seiten-Struktur-Änderung) — statt eine fast
  leere Delta-Archivierung stillschweigend als Erfolg zu verbuchen.
- [x] **Korrektur (2026-11-26)**: die 2.218 neuen Zuschläge vs. die
  +2.129 Lots, die tatsächlich in der echten DB ankamen, war zunächst
  nur BEHAUPTET ("load_idealwines eigener Dedup"), nicht nachgewiesen
  — jetzt nachgerechnet: exakt **89** der 2.218 neuen `code`s kommen
  auch in den älteren, nicht-Delta-Archivdateien vor (2218-89=2129,
  exakt der beobachtete DB-Zuwachs). Kein Bug, echter Dedup.
- [x] **Echte, bestätigte Einschränkung gefunden**: `lastAdjudications`
  ist auf die **10 jüngsten** Zuschläge pro Produkt/Jahrgang gekappt
  (bestätigt über eine 500-Datei-Stichprobe des Archivs: die Häufigkeits-
  verteilung der Zuschlags-Anzahl pro Datei fällt glatt von 1 auf 9 ab,
  springt aber bei genau 10 wieder nach oben — ein klares Kappungs-
  Signal, kein Zufall). Betrifft 9 von 1.154 Delta-Dateien dieses
  Catchup-Laufs (0,8%) — für diese 9 besonders oft gehandelten Weine
  können zwischen zwei Checkpoints mehr als 10 echte Verkäufe liegen,
  wovon nur die 10 jüngsten sichtbar sind. **Nicht neu durch diesen
  Fix verursacht** (dieselbe Kappung zeigt sich schon in den alten,
  Algolia-Ära-Archivdateien) und von hier aus nicht behebbar (die
  SSR-Seite liefert nachweislich nie mehr als 10) — dokumentiert statt
  verschwiegen, betrifft bei normalem monatlichem Fetch-Rhythmus
  (statt dem einmaligen ~4-Monats-Nachholen hier) deutlich weniger
  Produkte.

### 2. weinauktionator — ✅ erledigt (IDs 23/27 unrecoverable, Guardrail gebaut)
- [x] **Root Cause bestätigt**: die Ergebnis-Seite der Website zeigt nur
  ein kleines rollierendes Fenster der letzten ~6 Auktionen (aktuell
  34-39) — IDs, die zwischen zwei Monatsläufen aus diesem Fenster
  herausgefallen sind, sind weg. Direkter Download-Link für 23 und 27
  → `404`; Wayback-Machine-CDX-Abfrage → keine Snapshots. **Echt
  unwiederbringlich**, kein Parser-/Fetcher-Fehler.
- [x] **Guardrail gebaut** (generisch, nicht nur für dieses Haus):
  `ingest/registry.py::sequence_gaps(manifest, provider)` — findet
  Lücken in der Folge rein-numerischer `auction_id`s, die je im
  Manifest eines Providers standen. In `data/orchestrate.py::
  run_provider` verdrahtet: druckt ein lautes `##[warning]` nach jedem
  Lauf, wenn Lücken gefunden werden. **Senior-Review fand 1 echten
  Befund**: eine einzelne verirrte Riesen-ID (Tippfehler, Parsing-Bug)
  hätte den `range()`/`set()`-Aufbau unbegrenzt aufblasen können —
  gefixt mit einer Span-Obergrenze (100.000).
- [x] Manifest-Nachpflege: `data/ingest_manifest.json`s
  `weinauktionator`-Einträge hatten nur 6 IDs (34-39) obwohl das Archiv
  30 echte Dateien hat (8-39 minus 23/27) — mit den Datei-Zeitstempeln
  nachgetragen, damit der neue Guardrail sofort die reale Lücke zeigt
  statt eine künstlich enge zu sehen.

### 3. franzwermuth — ✅ erledigt (Collection 4 existiert nicht, Collection 2 war ein echter Bug — 629 neue Lots)
- [x] **Collection 4**: nie existiert — Collection 3 (29.10.2016) und
  Collection 5 (29.04.2017) liegen exakt im normalen halbjährlichen
  Rhythmus des Hauses direkt hintereinander, keine Zeitlücke dazwischen.
  Wayback-CDX-Suche über die ganze `Auktionen/`-Historie: keine einzige
  Erwähnung von "Collection 4"/"Coll4" irgendwo. Bewusst vom Haus
  übersprungene Nummer, kein Datenverlust.
- [x] **Collection 2 — echter, gefundener Bug (nicht nur "nie gefetcht")**:
  die Archiv.html-Seite verlinkt sie explizit als "Collection 2
  Ergebnisse (pdf)", aber die verlinkte Datei selbst
  (`FJWermuth_23.4.2016_Ergebnisliste.pdf`, bereits im Archiv unter
  `2016/April/` vorhanden) trägt **keine** "Coll2"-Kennung im eigenen
  Dateinamen — sowohl `_fw_collection_number` (Loader) als auch der
  Fetcher übersprangen sie deshalb lautlos. **629 echte, vollständig
  parsebare Lots mit Zuschlagpreisen** lagen deswegen unverarbeitet im
  Archiv. Gefixt über eine explizite Dateinamen-Ausnahme-Tabelle
  (`_FW_COLLECTION_NUMBER_OVERRIDES`) in `data/build_db.py`.
- [x] **Sanity-Check**: isolierter Lauf gegen das echte Archiv — `coll-2`
  jetzt mit 629 Lots, 0 Kollision mit anderen Collections,
  `PRAGMA integrity_check` ok, Gesamt-Franzwermuth-Lots 8.726→9.355.

### 4. besch-cannes — ✅ erledigt (Pagination-Bug gefixt, 182 neue Auktionen nachgeholt)
- [x] **Root Cause bestätigt**: `discover()` las nur Seite 1 der
  `/past-auctions-results-lots-catalogues`-Liste — die Liste ist real
  26 Seiten tief (`?page=1..26`, bis zurück zu Auktion-ID 6), aber ohne
  jede Pagination-Logik. `auctions_directory.json` (Aug-Snapshot,
  112 IDs) war selbst schon veraltet; die echte, live paginierte Liste
  fand **310 Auktionen total** (IDs 1-425), weit mehr als der
  Snapshot kannte.
- [x] **Fix**: `discover()` paginiert jetzt `?page=N`, bis eine Seite
  0 neue Links liefert (kein hartcodiertes Seitenlimit — wächst mit
  der Seite selbst mit). Senior-Review live gegengecheckt (zwei
  ursprünglich für möglich gehaltene Pagination-Bugs — 0-vs-1-basierter
  Seitenindex, verfrühter Abbruch — beide direkt gegen die echte Seite
  widerlegt).
- [x] **Nachgeholt**: echter Lauf gegen das Archiv — **182 neue
  Auktionen mit echten Lot-Daten** gefunden und archiviert (Rest der
  ~296 vorher fehlenden IDs sind ältere Auktionen, die laut Prüfung nur
  einen PDF-Katalog ohne Online-Listing haben — bestätigt leer, kein
  stiller Datenverlust, `_is_valid` überspringt sie korrekt statt sie
  fälschlich als "gefetcht" zu markieren).
- [x] **Sanity-Check**: isolierter Lauf gegen das echte Archiv danach —
  229 Auktionen, 62.552 Lots total, `PRAGMA integrity_check` ok.
- [x] Der neue `sequence_gaps`-Guardrail (siehe Punkt 2) lief automatisch
  mit und zeigt die verbleibenden, bestätigt leeren alten IDs an.
- [x] **Korrektur (2026-11-26, vor dem nächsten Status-Report gefunden)**:
  die 182 lokal gefetchten IDs waren nach dem Catchup-Lauf im geteilten
  `data/ingest_manifest.json` als "gefetcht" markiert — exakt dasselbe
  Bug-Muster wie Commit `8320abc` (franzwermuth/munich-wine-company)
  schon einmal diese Session gefixt hat: die lokal gefetchten Dateien
  liegen nur auf der Samsung-Disk, NIE im geteilten CI-Archiv-Artifact
  (bestätigt per `gh run download` — das Artifact kennt besch-cannes
  nur mit den ursprünglichen 14 IDs). Der nächste CI-Lauf (Cron
  1. Dezember) hätte diese 182 wegen des Manifest-Dedups für immer
  übersprungen, ohne sie je ins geteilte Archiv zu bekommen. Gefixt:
  die 182 Einträge wieder aus dem Manifest entfernt (Samsung-Disk-
  Dateien UND die bereits gebaute lokale Produktions-DB bleiben
  unverändert, nur die Dedup-Buchhaltung wird zurückgesetzt) — der
  nächste CI-Lauf holt sie jetzt echt ins geteilte Archiv nach.

### 5. Zacky — ✅ erledigt (5 echte Auktionen, 4.883 neue Lots — deutlich grösser als die erste Einschätzung)
- [x] **Erste Stichprobe (1 Datei) war irreführend** — genau die Art
  Fehler, vor der die Zero-Data-Loss-Direktive warnt: diese eine Datei
  sah nach einer reinen Navigationsseite aus. Vollständige Prüfung aller
  248 Dateien fand real strukturierte Lot/Preis-Tabellen in 243 davon.
- [x] **Echte Struktur**: nur **5 verschiedene, über die `<option
  selected>`-ID identifizierte Auktionen**, jede über bis zu 98 Seiten à
  20 Lots paginiert (nicht 201 einzelne Auktionen, wie der erste
  Scope-Check dem Nutzer berichtet hatte — dieser Fehler wurde beim
  tieferen Nachbohren selbst gefunden und korrigiert, bevor der Parser
  gebaut wurde). Keine der 5 existiert in den vorhandenen
  `auction-*.json`-Dateien (Namensabgleich gegen alle 332 bestehenden
  Zacky-Auktionen).
- [x] **Generischer Parser gebaut** (`load_zacky_html` in
  `data/build_db.py`): BeautifulSoup statt Regex für die Zeilen-
  Extraktion (robuster gegen die verschachtelten ASP.NET-Kontroll-IDs);
  Dedup über alle Seiten einer Auktion per `(auction_id, lot_no)` — 0
  Inhalts-Konflikte bei Mehrfach-Vorkommen an Seitengrenzen über das
  gesamte Archiv geprüft.
- [x] **Kollisions-Vermeidung**: die Seiten-eigene interne Auktions-ID
  (z.B. "244") kollidiert nachweislich mit einer bereits vorhandenen,
  GÄNZLICH ANDEREN 2023er-Auktion unter derselben bloßen Zahl im
  bestehenden `load_zacky` (JSON-Pfad) — `html-`-Präfix für alle 5
  Auktionen, gleiche Begründung wie Weinboerse's `legacy-`-Präfix.
  Währung ist pro Auktion konsistent (4x USD, 1x HKD für die Hongkong-
  Auktion) — über das ganze Archiv geprüft, nicht angenommen.
- [x] **Sanity-Check** (isoliert gegen das echte Archiv): **4.883 neue
  Lots über 5 Auktionen**, `PRAGMA integrity_check` ok, 0 Lot-Nummer-
  Duplikate. Verkauft 4.733 (97%), "Passed"/unbekannt 150 (3%,
  korrekt ohne Preis gespeichert statt geraten). 500 Lots mit Grössen-
  Angabe "Mixed" korrekt als `mixed_lot=1` ohne `bottle_size_dl`
  markiert statt eine falsche Einzelgrösse zu raten. Stichprobe (Lot 1
  "Chateau Haut Brion 1994", $1.838) exakt gegen den Rohtext verifiziert.

### Phase 2 — Senior-Review (automatisch vor Commit)
Review lief gegen den gesamten Phase-2-Diff (alle 5 Punkte zusammen,
exkl. der reinen Daten-/Manifest-Dateien). 2 echte, mit `PLAUSIBLE`
markierte Befunde (beide oben bei ihrem jeweiligen Punkt dokumentiert
und gefixt): idealwine's fehlendes `format`-Fallback, registry.py's
unbegrenzte `sequence_gaps`-Spanne. Mehrere weitere, zunächst plausibel
wirkende Kandidaten (besch-cannes Pagination-Index, idealwine-Snapshot-
Dedup, `sequence_gaps`-Aufruf-Timing) wurden live/durch Code-Nachverfolgung
widerlegt, nicht einfach verworfen.

### Abschluss Phase 2 — ✅ erledigt
- [x] Finaler, vollständiger `build_db.py`-Lauf gegen die Samsung-Disk
  (Archiv vorher nachweislich ruhig geprüft). Ergebnis: `providers=31
  auctions=9835 lots=4601935` (vorher 9722/4.591.991), `PRAGMA
  integrity_check` → `ok`.
- [x] Pro Punkt direkt per SQL gegen die ECHTE DB verifiziert (nicht nur
  isoliert): `besch-cannes` **62.552**, `franzwermuth` **9.355**,
  `weinauktionator` **7.797** (unverändert — kein Datenfund, nur
  Guardrail), `zacky` **101.370** gesamt, davon die 5 neuen `html-*`-
  Auktionen exakt **4.883** (904+1950+1106+14+909, Auktion für Auktion
  gegen den isolierten Test gegengerechnet). `idealwine` **36.092**
  (vorher 33.963, **+2.129** — nicht exakt die vom Delta-Lauf gemeldeten
  2.218 "neuen Zuschläge", die Differenz ist `load_idealwine`s eigener,
  bereits bestehender Code-basierter Dedup über alle Archiv-Dateien
  hinweg, kein neuer Fehler).
- [x] Alle 6 Commits (idealwine, sequence_gaps-Guardrail, besch-cannes,
  franzwermuth, zacky-html, Manifest+Doku) einzeln gepusht.

---

## Nicht Teil dieses Plans (bereits erledigt oder separat)

- Sync-Race-Condition-Fix (Build nur bei nachweislich ruhigem Archiv starten) — bereits als Lektion in [[feedback_zero_data_loss_systematic_verification]] festgehalten, nicht nochmal hier.
- Ampersand-Fetcher (neues Haus) — bewusst zurückgestellt, bis dieser Plan (Phase 1 + 2) vollständig abgeschlossen ist.
- **Neue Haus-Kandidaten (2026-11-28, vom Nutzer vorgeschlagen)**:
  - `ackerwines.com/wine-auctions/` — **kein neuer Kandidat**, bereits vollständig
    abgedeckt (`load_ackerwines` in `build_db.py`, läuft in CI über
    `api.ackerwines.com`; die `/wine-auctions/`-Seite ist nur die
    Marketing-Seite derselben Domain).
  - `auctions.brentwoodwine.com` (Brentwood Wine) — neu, klar weinfokussiert,
    läuft auf der White-Label-Plattform **Auction Mobility** (Footer
    bestätigt "Powered by Auction Mobility"). **Technisch geklärt
    (2026-11-28), vielversprechend:**
    - Die echte Backend-API (`production4-server.auctionmobility.com`,
      REST `/v1/auction/...`) verlangt einen `access_token`/
      `client_password` (401 bei direktem anonymem Call) — **aber** die
      normalen Website-Seiten (`auctions.brentwoodwine.com/...`) rendern
      serverseitig und betten das komplette API-Ergebnis als JSON direkt
      ins HTML ein, inkl. `"sold_price":"110.00"` pro Los — **öffentlich,
      ohne Login, kein Auth-Bypass nötig** (verifiziert durch einen
      anonymen `curl` auf eine konkrete Auktionsseite, Preis stimmte
      exakt mit dem im eingeloggten Browser des Nutzers angezeigten
      "SOLD $110" überein).
    - `/auctions/past` listet **926 vergangene Auktionen total**
      (`"total_num_results":926`), paginiert öffentlich über
      `?o=<offset>&n=20` (20 pro Seite, ~47 Seiten) — Scraping-Strategie:
      Seiten 1..~47 der `/auctions/past`-Liste abrufen → `detail_url`/Slug
      je Auktion sammeln → jede Auktionsseite einzeln abrufen → Lots mit
      `sold_price` aus dem eingebetteten JSON parsen (gleiches Muster wie
      bei den bestehenden HTML-Legacy-Loadern, z.B. Koppe/Steinfels).
    - **Fetcher + Loader implementiert, reviewed, getestet (2026-11-28)**:
      `ingest/fetchers/brentwoodwine.py` (`discover`/`discover_backfill`
      über `/auctions/past?page=N`, Cutoff 60 Tage für den monatlichen
      CI-Lauf; `fetch` paginiert `?page=N` innerhalb einer Auktion anhand
      des Server-eigenen `total_num_results`, nicht anhand "keine neuen
      row_ids" — letzteres war ein Senior-Review-Fund, siehe unten),
      `load_brentwoodwine` in `build_db.py`, Registrierung in
      `ingest/fetchers/__init__.py`, `data/orchestrate.py` (`ARCHIVE_DIRS`)
      und `data/run_ingest.py` (monatlicher CI-Lauf). Bottle-Size kommt
      NICHT aus dem Freitext-`title` (genau das Koppe-Kollisions-Risiko
      wurde hier bewusst vermieden), sondern aus dem Plattform-eigenen
      strukturierten `dimensions`-Feld ("750ml", "1.5L", US-Zoll-Einheiten
      wie "23/32 quart"/"1 pint"/"26 2/3 oz" für Importe ohne metrisches
      Label); Vintage kommt aus dem strukturierten `<b>Vintage</b>:`-Label
      in `truncated_description` (Whisky/Spirituosen haben dort kein
      Vintage-Label, Fallback auf `<b>Distilled year</b>:`) — niemals aus
      dem Titel. Die Plattform nutzt selbst **1001** als NV-Sentinel
      (gemappt auf `None`). Kein Buyer's-Premium-Rate strukturiert
      verfügbar (nur Marketing-Freitext "20% Buyer's Premium") → bewusst
      nicht geschätzt, `hammer_price` = Plattform-eigenes `sold_price`
      (bestätigt identisch mit `timed_auction_bid.amount`, also der reine
      Zuschlag ohne Aufgeld).
    - **Senior-Review (5 Funde, alle gefixt)**: (1) `cl`/`L` teilten sich
      eine Regex mit derselben ×10-Umrechnung — "75cl" wurde als 750.0dl
      statt 7.5dl archiviert (100x-Fehler), jetzt getrennte Patterns; (2)
      das "noch nicht geschlossen"-Gate prüfte nur, wenn `effective_end_
      time` vorhanden UND in der Zukunft war — ein fehlendes/unparsebares
      Datum fiel "offen" durch statt sicher zu scheitern (analog
      ackerwines' eigenem `endDate`-Gate), jetzt `raise` bei `None`; (3)
      `bottle_size_raw` (für Formate wie "Magnum", die der Fetcher nicht
      direkt parst) wurde vom Loader nie gelesen → permanenter
      Datenverlust ohne Fallback, jetzt zweite Chance über `parse_dl()`
      (gleiches Muster wie `load_ackerwines`); (4) `run_brentwoodwine_
      backfill.py`s `ARCHIVE`-Default zeigte direkt auf die gemountete
      Samsung-Disk, im Widerspruch zum neuen Workflow in `AGENTS.md` (der
      genau wegen des GPT-Vorfalls existiert) — auf den lokalen
      Staging-Pfad korrigiert; (5) Lot-Pagination stoppte, wenn eine Seite
      "keine neuen row_ids" lieferte — wären `row_id` auf mehreren Seiten
      leer gewesen, hätte das echte Lose fälschlich als Duplikate
      verworfen; jetzt ist `total_num_results` (wie bei ackerwines) das
      primäre Stop-Signal, row_id-Dedup nur noch defensiv außerhalb der
      Schleife. 32/32 Tests grün (`ingest/tests/test_brentwoodwine.py`,
      `data/tests/test_brentwoodwine_load.py`), volle Suiten (231 + 670
      Tests) ohne Regression.
    - **Live-Verifikation gegen die echte Seite**: pro Stichprobe stimmt
      die Summe der extrahierten `hammer_price`-Werte exakt mit der
      Plattform-eigenen `total_hammer_price` je Auktion überein (u.a.
      4-NUTUHF: 29.105,00 USD exakt, 4-NUUFH7 Spirituosen-Auktion:
      58.795,00 USD exakt) — über 11 Stichproben verteilt über die ganze
      7-Jahres-Historie (8/2019 bis 11/2026), durchweg 0 extreme
      Bottle-Sizes, 0 unplausible Vintages.
    - **Backfill ausgeführt (2026-11-29)**: `data/run_brentwoodwine_backfill.py`
      lief über die lokale Staging-Kopie — 926/926 Auktionen erfolgreich,
      0 Skips, 787.160 Lose archiviert. `build_db.py`-Neubau bestätigt
      exakte Übereinstimmung mit dem Archiv: 926 Auktionen, 787.160 Lose,
      150.381 verkauft, Hammer-Summe $28.309.928,00 (exakt gegen Archiv-
      Summe). `PRAGMA integrity_check` ok, keine `vintage=1001`-NV-
      Sentinel-Leaks, keine doppelten `source_lot_key`, Vintage-Range
      1590–2025, `bottle_size_dl`-Range 1.0–180.0 (NULL nur 1.409/787.160
      = 0,18%). Mixed-Lot-Anteil 0 (Feld existiert und ist echt boolesch,
      geprüft live — die Plattform nutzt offenbar schlicht keine Mixed
      Lots). Datumsbereich 2019-08-08 bis 2026-11-27. Ergebnis per rsync
      zurück auf Samsung synchronisiert (Archiv-Diff 0, DB-Backup unter
      `wine_auction_prices.sqlite.bak-pre-brentwood-backfill` angelegt vor
      dem Überschreiben), Samsung-Kopie nach dem Sync erneut
      integrity-geprüft (ok, 787.160 Brentwood-Lose). Ingest-Code bereits
      als `754fd0c` committet und gepusht; die Daten selbst sind wie
      üblich nicht im Git-Repo (nur Samsung/lokale Kopie).
  - `unicornauctions.com` (Unicorn Auctions) — neu, aber überwiegend
    **Spirituosen** (Bourbon/Scotch/Whisky), Wein nur Randkategorie —
    fraglich ob der Aufwand sich für ein Weinauktions-Projekt lohnt.
    Vermutlich dieselbe Auction-Mobility-Plattform (nur indirekt über
    App-Store-IDs erkennbar, nicht bestätigt wie bei Brentwood) — falls
    ja, könnte ein für Brentwood gebauter Loader mit Anpassungen auch
    Unicorn abdecken, aber Wein-Anteil vorher klären. Noch nicht
    begonnen.
