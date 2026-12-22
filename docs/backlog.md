# Backlog

Leichtgewichtiges Ticket-Tracking direkt im Repo (Alternative zu Jira,
bis/falls ein externes Tool aufgesetzt wird). Format pro Eintrag: Titel,
Priorität, Kontext/Begründung, Status. Erledigte Einträge werden nicht
gelöscht, sondern als `✅ erledigt (PR #N)` markiert, damit die Historie
nachvollziehbar bleibt.

Für die detaillierte technische Ausarbeitung von Anti-Scraping/Anti-Bot-
Massnahmen siehe `docs/data-api-security-plan.md` (Stufen 0–7, inkl.
Fortschritts-Tabelle in §1a) — die beiden Tickets unten sind die
Produktsicht/Priorisierung, nicht ein zweiter, konkurrierender Plan.

## Offen

### 1. Cloudflare/WAF vor den Origin schalten
**Priorität: höchste.**

- Entspricht `docs/data-api-security-plan.md` Stufe 1.2 (WAF/Bot-
  Management) + D4 (Edge/WAF-Anbieter) — beides bisher 🟡/⬜, blockiert
  auf eine finale Vendor-Entscheidung. Nutzerwunsch (2026-12-22): das
  jetzt zur Top-Priorität machen, nicht mehr nur "Tendenz".
- Mindestziel: die API/Webapp läuft nicht direkt erreichbar, sondern
  ausschliesslich hinter Cloudflare (Proxy an, Bot Fight Mode/Super Bot
  Fight Mode, WAF-Regeln). Siehe Stufe 1.1 (Origin-Isolation) als
  Voraussetzung.

### 2. Scraping/Bots so mühsam wie möglich machen (Härtung nach Cloudflare)
**Priorität: hoch, nach Ticket 1.**

Nutzerwunsch (2026-12-22): nach der Cloudflare-Basis zusätzliche,
bewusst unbequeme Hürden für automatisierten Zugriff, "abstruse Ideen"
ausdrücklich erwünscht. Bereits im Sicherheits-Plan ausgearbeitet,
hier nur verlinkt statt dupliziert:

- Stufe 3.1 Token-Bucket pro Key UND pro IP (deckt "max. N Requests/Min"
  ab, dort als generischer Mechanismus beschrieben — Zielwert, z. B. die
  vom Nutzer genannten 4 Req/Min pro Token, ist eine Review-Entscheidung
  bei der Umsetzung, nicht vorab im Plan fixiert).
- Stufe 3.3 Sequentieller-Zugriffs-Detektor, 3.4 Progressive Challenge
  (PoW → CAPTCHA → Block), 3.5 Response-Delay-Throttling.
- Stufe 4 Daten-Shaping (opake IDs, Tarif-abhängige Aggregation,
  Feld-Redaktion, Unique-Wine-Tagesbudget).
- Stufe 5.1 Canary-Weine, 5.2 statistisches Wasserzeichen, 5.3 Audit-Log.

**Neu, noch nicht im Plan (aus dem Nutzerwunsch + eigenen Ideen,
2026-12-22) — bei Gelegenheit in Stufe 3 nachtragen:**

- **Fuzzy-IP/Subnetz-Tracking**: Stufe 3.1 limitiert bisher strikt pro
  Einzel-IP. Rotierende Residential-Proxy-Pools umgehen das leicht,
  indem sie innerhalb desselben /24 (IPv4) bzw. /48 (IPv6) wechseln.
  Zusätzliche Aggregation auf Subnetz-Ebene (Anomalie-Schwelle für
  "viele verschiedene IPs im selben Subnetz in kurzer Zeit"), nicht als
  Ersatz für die Pro-IP-Limite, sondern zusätzlich.
- **Kurzlebige Single-Request-Tokens für anonymen Traffic**: Stufe 2
  beschreibt "Key" als Identitäts-/Tarif-Konzept (angemeldete
  Nutzer:innen). Der Nutzerwunsch zielt auf etwas davor: ein serverseitig
  ausgestelltes, kurzlebiges Token pro Seitenaufruf/Session (automatisch
  im Hintergrund, nicht sichtbar für normale Nutzer:innen), das JEDEN
  Request validiert — ein Skript, das die API direkt ohne echten
  Seitenaufruf anspricht, hat keins. Ergänzt, ersetzt nicht, Stufe 3.1's
  Pro-IP-Limite.
- **ASN-/Rechenzentrums-IP-Filterung**: bekannte Cloud-/Hosting-ASNs
  (AWS, Hetzner, OVH, etc.) strenger limitieren als Consumer-ISP-Ranges
  — echte Nutzer:innen sitzen praktisch nie in einem Rechenzentrum.
  Cloudflare liefert ASN-Daten direkt mit, kein eigener Code nötig,
  sobald Ticket 1 steht.
- **TLS-/Client-Fingerprinting (JA3/JA4)**: Cloudflare Bot Management
  score nutzen, statt ihn selbst zu bauen — ergänzt das reine
  User-Agent-Pattern-Matching (leicht fälschbar) um ein Signal, das ein
  Skript schwerer imitieren kann als einen User-Agent-String.
- **Honeypot-Links**: für Menschen unsichtbare Links/Endpunkte (CSS
  `display:none`, `robots.txt`-disallowed Pfade) einstreuen; jeder
  Treffer ist per Definition ein Bot, sofortiges Flag/Sperren.
- **Cloudflare Turnstile vor sensiblen Endpunkten**: `/v1/search` nach
  N Requests ohne Login, statt hartem Cutoff (konkretisiert Stufe 3.4).

### 3. Teergrube (Response-Delay-Throttling) für verdächtigen Traffic
**Priorität: hoch — wird 2026-12-22 direkt umgesetzt (nicht nur Backlog).**

Konkretisiert Stufe 3.5 des Sicherheits-Plans. Nutzerentscheidung
2026-12-22: statt Hard-Block/ZIP-Bombe/aktiver Gegenmassnahme gegen
vermeintliche Scraper (beide explizit geprüft und verworfen, siehe
`data-api-security-plan.md` §7 Review-Log — Kollateralschaden bei
False Positives, ZIP-Bombe wirkt kaum gegen einen kompetenten Scraper)
bremst eine Teergrube verdächtigen Traffic nur zunehmend, statt ihn zu
sperren — trifft einen fälschlich erkannten echten Nutzer nur mit
spürbarer, aber harmloser Verzögerung, keinem Totalausfall.

### 4. Monitoring/Tracking: was passiert, wo und wie werden wir "angegriffen"
**Priorität: hoch.**

Nutzerwunsch 2026-12-22: sichtbar machen, woher verdächtiger Traffic
kommt und welche Muster auftreten — nicht nur reagieren, sondern
beobachten können. Teilweise bereits vorhanden (`search_log`/
`session_activity`/`admin_action_log`, Phase 3c, siehe
`data-api-security-plan.md` Stufe 5), aber bewusst nur als
Teilscope dokumentiert ("volle 5.3-Vision bleibt offen"). Konkret noch
fehlend:
- Dashboard/Auswertung über `search_log` hinaus: Anfragen pro IP/
  Subnetz/Zeitfenster, auffällige Muster (sequentieller Zugriff,
  ungewöhnlich hohe `lot_count`-Abfragen, Treffer auf Honeypot-Links
  sobald die existieren).
- Alarmierung bei Anomalien (entspricht dem Nutzerwunsch "Alarm und
  Kill-Switch" aus dem ursprünglichen Brainstorm, Ticket 2).
- Cloudflare liefert einen Teil davon bereits mit (Security Events im
  Dashboard, sobald Bot Management/Firewall-Regeln aktiv sind) — vor
  eigenem Code zuerst prüfen, was Cloudflare selbst schon zeigt.

✅ **Heute-Scheibe umgesetzt** (2026-12-22, Teil dieser PR): wer von der
Teergrube (Ticket 3) gebremst wurde, wird jetzt tatsächlich sichtbar —
neue `tarpit_hits`-Tabelle (`auth_db.record_tarpit_hit`/
`list_tarpit_hits`, best-effort wie `search_log`), Admin-Endpoint
`GET /v1/admin/tarpit-log`, Admin-UI-Seite `AdminTarpitLog.jsx`
(Zeitpunkt/Endpoint/Verzögerung/maskierte IP, Pagination) + Nav-Link.
**Bewusst nicht heute umgesetzt** (eigenes, grösseres Vorhaben, bleibt
offen): Auswertung über die reine Hit-Liste hinaus (IP/Subnetz-
Aggregation, Mustererkennung), Alarmierung bei Anomalien, Auswertung
von Cloudflares eigenen Security Events.

### 5. SEO/LLM-Optimierung
**Priorität: mittel.**

Nutzerentscheidung 2026-12-22: bewusstes Gegenstück zu Ticket 2's
KI-Crawler-Abwehr — `ai_training` wird geblockt (Massen-Scraping für
Modell-Training), `ai_search` (Perplexity, Google AI Overviews,
ChatGPT-Websuche etc.) bleibt ausdrücklich NICHT geblockt, da die
Seite stattdessen aktiv dafür optimiert werden soll, in KI-
Suchantworten vorgeschlagen zu werden.

✅ **Heute-Scheibe umgesetzt** (2026-12-22): `robots.txt`-Korrektur
(eigene PR #237, s. `data-api-security-plan.md`s Review-Log), neue
`public/llms.txt` (kurze Selbstbeschreibung + Verweis auf `/search`
statt `/v1/*`), Open-Graph-/Twitter-Card-Tags + `<link rel="canonical">`
in `index.html`. **Bewusst nicht heute umgesetzt** (eigenständiges,
umfangreicheres Vorhaben, bleibt offen): strukturierte Daten/Schema.org
für Wein-/Preis-Entitäten, Sitemap, Content-Erweiterung über reine
Preistabellen hinaus.

### 6. `/v1/search` legt die gesamte API schon bei ~20 gleichzeitigen Requests lahm
**Priorität: höchste — potenziell schwerwiegender als der ursprüngliche Scraping-Fund.**

Entdeckt 2026-12-22 beim Lasttest der Teergrube (siehe
`data-api-security-plan.md`s Review-Log, Advisor-Fund (1) und die
direkt folgende Zeile): bereits 20 gleichzeitige, anonyme
`/v1/search`-Requests lassen die GESAMTE API (inkl. `/v1/stats`,
vermutlich auch Login/Admin über denselben Threadpool) für über 15
Sekunden hängen — kein Scraping-Skript nötig, mehrere normale
gleichzeitige Nutzer oder ein harmloser Lasttest reichen bereits.
**Sauber von der Teergrube abgegrenzt**: identisches Hängen tritt auch
gegen den PR-#236-Stand OHNE jede Teergrube-Zeile auf — die Teergrube
selbst macht es nachweislich nicht schlimmer.

Ursache: `api/db.py`s `ulower()` ist eine PYTHON-Funktion, die SQLite
per `conn.create_function` für jede Zeile aufruft (nötig für
Unicode-korrektes case-insensitive `LIKE`, z. B. "graubünden" ==
"GRAUBÜNDEN"). Unter Pythons GIL konkurrieren viele Threads dabei
nicht nur um CPU, sondern bremsen sich gegenseitig fast vollständig
aus, sobald mehrere davon gleichzeitig eine Abfrage über die
~300k-Zeilen-`wines`-Tabelle laufen lassen.

Noch offen (bewusst nicht Teil der Teergrube-PR, eigener Root-Cause
ausserhalb ihres Scopes): eine echte Lösung braucht eigene Analyse —
z. B. Ersatz des Python-UDF durch eine SQLite-native Collation/
Normalisierung (kein Python-Callback pro Zeile mehr), oder eine
Begrenzung gleichzeitig laufender schwerer Abfragen (Semaphore/Queue
vor der DB), oder ein Wechsel auf WAL-Modus + mehrere Worker-Prozesse
statt eines einzelnen `uvicorn`-Prozesses (aktuell bewusste
Architekturannahme, s. `tarpit.py`s eigenes Docstring).

## Erledigt

### Cloudflare-Basiskonfiguration (Ticket 1, Teilscope)
✅ erledigt 2026-12-22 (Dashboard/API, kein PR — reine Cloudflare-
Konfiguration, kein Code): Zone hinter Cloudflare mit eigenem,
scope-eingeschränktem API-Token (Zone: DNS/Bot Management/AI Security/
Firewall Services Edit, Cache Purge; Account: Turnstile Edit; 90 Tage
Laufzeit). Bot Fight Mode aktiv (`fight_mode: true` — Super Bot Fight
Mode nicht verfügbar, Zone läuft auf dem Free-Plan, bräuchte Pro+).
`ai_training` auf `block` (KI-Trainings-Crawler wie GPTBot/CCBot/
Google-Extended tatsächlich an Cloudflares Edge durchgesetzt, nicht
nur per `robots.txt`-Bitte); `ai_search`/`ai_user` bewusst auf
`disabled` belassen (siehe Ticket 5 bzw. die Begründung zu `ai_user`
unten). Cache für `robots.txt` einmalig manuell geleert (Stale-Cache
nach PR #236's Deploy, `cf-cache-status` danach `MISS` beobachtet;
das darauffolgende `HIT` auf dem neuen Inhalt war zum Zeitpunkt der
ersten Fassung dieser Zeile NICHT tatsächlich nachgeprüft worden --
per `curl -sD - https://finewineprice.com/robots.txt` später am
selben Tag nachgeholt: drei Folgeabfragen liefern konsistent
`cf-cache-status: HIT`, bestätigt).

**`ai_user` bewusst NICHT geblockt** (abweichend vom ursprünglichen
Nutzerwunsch "Scraper via Agent direkt blockieren"): Cloudflares
`ai_user`-Kategorie unterscheidet nicht zwischen einer einzelnen,
harmlosen Anfrage eines potenziellen Kunden über seinen eigenen
KI-Assistenten und systematischem Scraping über einen Agenten — ein
Pauschal-Block hätte Ticket 5's Ziel (LLM-Sichtbarkeit/Kundenzugang
über KI-Agenten) direkt torpediert. Die eigentliche Holzhammer-
Unterscheidung ("einzelne Anfrage" vs. "systematisches Abgrasen")
braucht Verhaltenserkennung (Rate-Limiting + Anomalie-Erkennung,
Ticket 4), nicht einen An/Aus-Schalter.
