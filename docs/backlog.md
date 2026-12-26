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

✅ **Stufe 3.1/3.2 umgesetzt (2026-12-23)**: `api/ratelimit.py`, neuer
Token-Bucket, hart (429), geprüft in ZWEI unabhängigen Dimensionen vor
jedem `/search`/`/prices`-Call — pro Client-IP (immer) UND pro
eingeloggtem User (dem "Key", D3's "kein öffentliches API-Key-Produkt,
die Login-Session IST der Key") — beide müssen Budget haben, sonst 429,
bevor `db.py` überhaupt angefragt wird. Läuft VOR Stufe 3.5's Teergrube
(`tarpit.py`, die nur verzögert, nie hart ablehnt) in `routes.py`s
Dependency-Reihenfolge, damit ein abgelehnter Request nie zusätzlich
noch die Verzögerung bezahlt. `/search` enger limitiert als `/prices`
(3.2s eigenes AC: Name→ID-Oracle vs. braucht schon eine `wine_id`).
Admin ausgenommen, gleiche Begründung wie beim Teergrube-Exempt.
Zahlen bewusst so kalibriert, dass ein REALISTISCH GETAKTETER Caller
innerhalb der Teergrube's eigener "kostenlos"-Zone (60 Requests/60s
kombiniert, als Dauerrate) nie hart abgelehnt wird — gilt NUR für die
Dauerrate, nicht für die Burst-Kapazität: die ist absichtlich klein
(10/15) und deutlich unter der Teergrube's eigenen 60er-Burst-Grenze,
damit genau ein echter gleichzeitiger Burst (Ticket 6s 20/70er-Repro)
VOR der Teergrube abgefangen wird, statt erst durch sie durch zu
müssen (Review-Fund 2026-12-23, Docstring in `ratelimit.py` entsprechend
präzisiert, nicht nur "kommt nie vor Teergrube" pauschal behauptet).
**Live gegen das echte `Dockerfile.api`-Image mit `docker run
--cpus=2`** (identische Methodik wie Ticket 6) verifiziert: 20
gleichzeitige `/search`-Requests derselben IP → exakt 10 durch
(Kapazität), 10 sofort mit `429`; der ursprüngliche 70-gleichzeitig-
Repro aus Ticket 6 (der dort explizit als "echte CPU-Sättigung,
~14s Gesamtzeit" offen gelassen wurde) läuft jetzt in **~1.35s**
Gesamtzeit durch (10 angenommen, 60 sofort mit `429` abgewiesen);
`/v1/stats` antwortet währenddessen in 0.02s (vorher bei dieser Last
noch gar nicht gemessen, da Ticket 6 nur bis 20 gleichzeitig sauber
war). Kombinierter Worst-Case (gleichzeitig volle `/search`- UND
`/prices`-Kapazität von derselben IP, 25 insgesamt zugelassene
Requests) hält `/v1/stats` bei 0.09s. 415 Backend-Tests grün (16 neu:
10 reine Bucket-Logik in `test_ratelimit.py`, 6 HTTP-Integration in
`test_main.py`, inkl. eines Tests, der beweist, dass ein abgelehnter
Request nie mehr die Teergrube erreicht). **Bewusst nicht Teil dieses
Fixes**: Mehr-IP-Bursts (rotierende Residential-Proxies, s. "Fuzzy-
IP/Subnetz-Tracking" unten), Brute-Force-Rate-Limiting für
`/auth/login`/`register` (andere Identitäts-Granularität — E-Mail
statt eingeloggter User-ID — verdient einen eigenen Review/AC, nicht
in diesen Slice mit hineingezogen), und ein eigener Audit-Log-Eintrag
für einen 429 selbst (Code-Review-Fund, Nit): anders als die
Teergrube (`record_tarpit_hit`, sichtbar im Admin-Dashboard) wird ein
hart abgelehnter Request heute nirgends protokolliert — die Zahlen in
diesem Eintrag stammen aus einem manuellen Lasttest, nicht aus echtem
Produktions-Monitoring. Gehört eher zu Ticket 4 (Monitoring) als zu
diesem Slice, bewusst zurückgestellt statt hier mit hineingezogen.

✅ **Fuzzy-IP/Subnetz-Tracking umgesetzt (2026-12-23)**: `api/
net_identity.py` (neu) liefert `device_key`/`subnet_key` rein über
Stdlib `ipaddress` — bewusst NICHT `auth_db.mask_ip` wiederverwendet
(das ist ein reiner Logging-/Anzeige-Helfer für Stufe 4/`activity_by_
subnet`; eine künftige Logging-Änderung dort soll nie versehentlich
das Enforcement mit-ändern). `ratelimit.py`'s Pro-IP-Dimension (oben,
Stufe 3.1) heisst jetzt "Device"-Dimension und ist für IPv6 auf ein
eigenes `/64` kollabiert (ein einzelnes reales Gerät besitzt
typischerweise sein ganzes `/64` — sonst hätte ein Rotator innerhalb
des eigenen `/64` nie auch nur die Pro-IP-Limite selbst gesehen,
geschweige denn die neue Subnetz-Limite); `tarpit.py` bekam denselben
`/64`-Fix für seinen Schlüssel. ZUSÄTZLICH (nicht ersetzend) spendet
jeder Request aus einer dritten, gröberen SUBNETZ-Bucket (`/24` IPv4,
`/48` IPv6) — das ist, was einen über viele *verschiedene* Device-Keys
verteilten Rotations-Pool innerhalb eines Subnetzes tatsächlich
stoppt, den die Device-Dimension allein nicht sieht.

Kapazität/Refill der Subnetz-Dimension: **1x** die Device-Dimension
(`subnet_capacity_multiplier`, ein einzeln benannter, später
anhebbarer Konstanten-Wert) — bedeutet: ein ganzes Subnetz teilt sich
GENAU EIN Device-Budget, nicht mehr; ein einzelner Caller kann das
gesamte Subnetz-Budget allein aufbrauchen und lässt dann bis zum
nächsten Refill-Tick buchstäblich nichts für andere echte Nutzer:innen
hinter demselben NAT übrig. Nicht geraten: ein zuerst probierter
2x-Multiplikator (SEARCH-Subnetz-Kapazität 20, PRICES 30, kombiniert
50 gleichzeitig angenommen) wurde per echtem `--cpus=2`-Docker-Lasttest
gegen den echten `Dockerfile.api`-Code verworfen — 100 gleichzeitige
Requests von 100 verschiedenen Fake-IPs in einem `/24` (40 `/search` +
60 `/prices`, bewusst über beiden Subnetz-Grenzen) liessen `/v1/stats`
(ein von der Flut völlig unbeteiligter Endpunkt), DURCHGEHEND per
0,5s-Polling während des gesamten Bursts gemessen (nicht nur einmal
davor, was das Problem beim ersten Versuch verdeckt hatte), zweimal
hintereinander auf 4,2–4,5s einbrechen — weit über das von Ticket 6
bereits als unbedenklich erwiesene ~0,3s. Ursache: 20+30=50 gleichzeitig
angenommene synchrone Handler übersteigen anyios Standard-Thread-Pool
(40) — auch `/v1/stats` (`def`, kein `async def`) läuft über denselben
gemeinsamen Pool und muss hinter der Flut auf einen freien Thread
warten. Reduktion auf 1x (10+15=25 kombiniert — exakt die Zahl, die
Stufe 3.1's eigener kombinierter Worst-Case oben bereits als sicher
erwiesen hatte) brachte denselben Test (identischer Code, dasselbe
`/24`, skaliert auf 30 `/search` + 45 `/prices`) über drei Wiederholungen
auf 0,09–0,26s zurück, inkl. der neuen gedrosselten Subnetz-Refusal-
Log-Zeile (unten) sichtbar in `docker logs`. Mit praktisch null
Produktions-Traffic zum Zeitpunkt dieser Entscheidung (33
`search_log`-Zeilen seit Launch insgesamt, per einer echten Such-
Anfrage gegen Produktion verifiziert, dass der Logger selbst nicht
kaputt ist) gab es keine reale Peak-Last zum Kalibrieren — die Zahl ist
ein Server-Kapazitäts-Argument, kein gemessener Legitim-Traffic-Wert,
und als einzelne Konstante gedacht, später anzuheben, SAMT frischem
Lasttest bei der dann neuen kombinierten Obergrenze.

Neue gedrosselte Log-Zeile (`logging.warning`, höchstens eine pro
Subnetz pro 60s) ausschliesslich für eine Subnetz-Ablehnung (nicht für
jeden 429 generell — das bleibt bewusst Ticket 4) gibt in `docker
compose logs api` sichtbar, ob diese Dimension in Produktion überhaupt
feuert. **Bewusst offen gelassen**: `tarpit.py` bekam zwar den
`/64`-Fix für die Device-Dimension, aber KEINE eigene Subnetz-
Dimension — ein über viele verschiedene Device-Keys verteilter
Rotator akkumuliert dort weiterhin keinen gemeinsamen Soft-Delay-Zähler;
nur `ratelimit.py`'s harte Subnetz-Bucket sieht dieses Aggregat
überhaupt, nie als Verzögerung, nur als 429. Kandidat für einen
Folge-Slice, bewusst nicht mit hineingezogen. 464 Backend-Tests grün
(50 neu: 12 in `test_net_identity.py`, 20 in `test_ratelimit.py`
[davon 9 reine Subnetz-Fälle inkl. Red/Green-Beweis bei entfernter
Subnetz-Dimension bzw. entferntem `/64`-Kollaps], 2 in `test_tarpit.py`,
1 HTTP-Integrations-Test in `test_main.py`, der über `TestClient(...,
client=(ip, port))` echte, verschiedene Quell-IPs in einem `/24`
gegen die reale FastAPI-Dependency-Kette schickt, nicht nur gegen
`ratelimit.allow()` direkt).
- **Kurzlebige Single-Request-Tokens für anonymen Traffic**: Stufe 2
  beschreibt "Key" als Identitäts-/Tarif-Konzept (angemeldete
  Nutzer:innen). Der Nutzerwunsch zielt auf etwas davor: ein serverseitig
  ausgestelltes, kurzlebiges Token pro Seitenaufruf/Session (automatisch
  im Hintergrund, nicht sichtbar für normale Nutzer:innen), das JEDEN
  Request validiert — ein Skript, das die API direkt ohne echten
  Seitenaufruf anspricht, hat keins. Ergänzt, ersetzt nicht, Stufe 3.1's
  Pro-IP-Limite.
- **ASN-/Rechenzentrums-IP-Filterung ✅**: siehe die präzisierte,
  umgesetzte Fassung weiter unten in diesem Ticket (2026-12-26).
- **TLS-/Client-Fingerprinting (JA3/JA4)**: **geprüft und zurückgestellt
  (2026-12-23)** — selbst bauen ist gar nicht möglich (Cloudflare
  terminiert TLS, der Origin-Server sieht den Handshake nie), und
  Cloudflares EIGENE JA3/JA4-Felder (`cf.bot_management.ja3_hash`/
  `.ja4`) sind laut deren Doku Enterprise-Plan + Bot-Management-Add-on
  (unsere Zone läuft auf Free, s. Ticket 1's "Super Bot Fight Mode
  nicht verfügbar"). Nur sinnvoll, falls je auf einen höheren Plan
  aufgerüstet wird — bis dahin kein Weg, das umzusetzen.
- **Honeypot-Links ✅ (2026-12-24, api/honeypot.py)**: für Menschen
  unsichtbare Links/Endpunkte (CSS `display:none`, `robots.txt`-
  disallowed Pfade) einstreuen; jeder Treffer ist per Definition ein
  Bot, sofortiges Flag/Sperren. Niedriger Nutzen gegen den eigentlichen
  Angreifer hier (der nie eine HTML-Seite parst, sondern `/v1/*` direkt
  anspricht) — trifft nur Bots, die wahllos crawlen UND `robots.txt`
  ignorieren; die Canary-Weine (Stufe 5.1) sind das Äquivalent, das
  tatsächlich API-Scraper erreicht. Köder: `/v1/wines/export`,
  verlinkt nur über einen für echte Besucher unerreichbaren
  (`display:none`+`tabindex="-1"`, `rel="nofollow"`) Link in
  `index.html`. Registriert für mehrere HTTP-Methoden UND die
  Trailing-Slash-Variante (beide 404en identisch zu einem echten
  unbekannten Pfad, review-gefunden: GET-only hätte für jede andere
  Methode 405 geantwortet, ohne Slash-Registrierung hätte Starlettes
  Default-Redirect die Slash-Form auf die No-Slash-Form umgeleitet —
  beides ein Unterscheidungsmerkmal für einen Bot, der mehr als
  nackte GETs probiert); Admin ist von Flag/Log ausgenommen (gleiche
  `_is_admin`-Ausnahme wie `apply_rate_limit`/`apply_tarpit`, sonst
  würde der Betreiber sich selbst einen "Bot bestätigt"-Log-Eintrag
  schreiben, bloss weil er den unsichtbaren Link aus Neugier/beim
  Testen selbst öffnet). Ein Treffer sperrt das Gerät (`net_identity.device_key`)
  für **4 Stunden**, NICHT permanent — bewusste Entscheidung, um die
  2026-12-22-Begründung für die Teergrube (NAT-/False-Positive-Risiko
  bei einem dauerhaften Hard-Block) nicht zu unterlaufen; "sofortiges
  Flag" bleibt erfüllt (kein Schwellenwert, schon der erste Treffer
  blockt), nur das "Sperren" ist zeitlich begrenzt. Geprüft und bewusst
  verworfen: ein Skip des Blocks bei `Sec-Fetch-Site: cross-site` (sollte
  einen eingebetteten `<img src=".../v1/wines/export">` auf einer
  fremden Seite abfangen, der sonst unschuldige Besucher:innen über
  deren eigenen Browser aussperren würde) — der Header ist aber rein
  Client-seitig, ein Bot könnte ihn einfach immer mitschicken und so
  die Durchsetzung komplett umgehen, UND viele legitime Clients (ältere
  Browser, die meisten Nicht-Browser-HTTP-Clients) senden ihn gar nicht
  erst — hätte also in beide Richtungen versagt (beim Review gefunden).
  Das schmale Cross-Site-Embed-Risiko bleibt dadurch eine bewusste,
  dokumentierte Lücke, begrenzt durch die 4h-Fenster-Entscheidung oben.
  Durchgesetzt NUR dort, wo `apply_rate_limit`/`apply_tarpit` bereits
  greifen (aktuell `/search` + `/prices`) — NICHT auf jedem `/v1/*`-
  Endpunkt (z. B. `/stats`, `/wines/top`, `/analytics/*`, `/wines/{id}/
  vintages|forecast` haben heute keines von beidem, Honeypot hin oder
  her); Erweiterung wäre echtes Rate-Limiting für bisher ungedeckte
  Routen, unabhängig von diesem Feature, bewusst nicht Teil dieses
  Slices. Admin-Log: `GET /v1/admin/honeypot-log`. Bewusst NICHT in
  diesem Slice: ASN-Filter und Turnstile (siehe unten) — beide brauchen
  eine Cloudflare-Dashboard-Aktion, die diese Session nicht
  automatisieren kann.
- **ASN-/Rechenzentrums-IP-Filterung ✅ (2026-12-26, Cloudflare-Dashboard,
  präzisiert 2026-12-23)**: als Rate-Limit-ZÄHLKRITERIUM ist das laut
  Cloudflare-Doku Enterprise-only ("Advanced Rate Limiting") — auf
  unserem Free-Plan aber trotzdem machbar als WAF-Custom-Rule-FILTER
  (`ip.src.asnum`), die bekannte Hosting-ASNs stärker challenged statt
  hart blockt (VPNs/Firmenproxies sitzen ebenfalls in Hosting-ASNs).
  Umgesetzt als Security → WAF → Custom-Rule "Challenge known
  hosting/datacenter ASNs", Action **Managed Challenge** (bewusst kein
  "Block", s. o.), aktuell 19 ASNs: DigitalOcean (14061), OVH (16276),
  Hetzner (24940), Contabo (51167), Linode/Akamai (63949), Vultr
  (20473), Scaleway (12876), M247 (9009), Azure (8075), AWS (16509,
  14618), GCP (396982), Oracle Cloud (31898), Alibaba Cloud (45102,
  37963), Tencent Cloud (132203, 45090), Huawei Cloud (136907, 55990).
  Reine Dashboard-Aktion, kein Code; Liste bei Bedarf über Security →
  Events nachjustieren (False-Positives aus legitimen Firmen-VPNs in
  einer dieser ASNs würden dort als Managed-Challenge-Treffer auftauchen,
  nicht als harter Block).
- **Cloudflare Turnstile vor sensiblen Endpunkten, präzisiert
  (2026-12-23, Nutzerdiskussion)**: `/v1/search` nach N Requests ohne
  Login, statt hartem Cutoff (konkretisiert Stufe 3.4) — explizit NICHT
  vor JEDEM einzelnen `/search`-Call (ein Turnstile-Token ist 5 Min.
  gültig und nur EINMAL verwendbar, `SearchPanel.jsx` feuert aber
  mehrfach automatisch pro Tippvorgang, kein Formular-Submit). Realistisch
  nur als Session-Gate ("einmal lösen → Clearance-Flag → lokal pro
  Request geprüft"), kein Ersatz für Stufe 3.1 (oben ✅) — ein einmal
  erteiltes Clearance-Flag verhindert keinen Burst innerhalb der
  Session, das deckelt weiterhin nur der Token-Bucket. Sinnvolle
  Eskalationsstufe NACH 3.1, nicht davor.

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

✅ **Nutzerentscheidung 2026-12-23: Auswertung über die Hit-Liste
hinaus umgesetzt** (begrenzte, fertig abgeschlossene Scheibe: Admin
wählt zwischen Tickets 4/5/7, "was am schnellsten vollständig fertig
wird" — Alarmierung bleibt bewusst aussen vor, s. u.). Neue
`auth_db.activity_by_subnet(conn, hours, now=None)`: rollt
`search_log` + `tarpit_hits` pro **Subnetz** (`ip_masked` — ein /24
bei IPv4, ein /48 bei IPv6, NIE eine einzelne reale Adresse, s.
`auth_db.mask_ip`) über ein wählbares Zeitfenster (24h/7 Tage/14 Tage)
auf, sortiert nach Teergrube-Treffern zuerst (stärkstes
Verdachtssignal), dann nach Suchvolumen. Neuer Endpoint
`GET /v1/admin/activity-by-subnet` (`hours`/`top_n`-Parameter), neue
Admin-UI-Seite `AdminActivityBySubnet.jsx` + Nav-Link ("Aktivität nach
Subnetz") — bewusst **nicht** "nach IP" genannt, um nicht dieselbe
Pro-IP-als-Identität-Überzeichnung zu wiederholen, die Backlog Ticket
7s eigener Review bereits einmal gefangen hatte.

**Bewusst ausserhalb dieser Scheibe** (nicht vergessen, sondern
abgegrenzt): (1) **Zählt nur zugelassene Anfragen.** Eine Anfrage, die
Stufe 3.1/3.2 (PR #242) mit 429 hart ablehnt, erreicht `search_log`/
`tarpit_hits` nie — ein hart abgewiesener Flood erscheint hier also
als deutlich weniger, als tatsächlich geschickt wurde. Diese Tabellen
beantworten "wie viel zugelassener Traffic", nicht "wie viel Traffic
wurde versucht"; ein zusätzliches Log JEDER abgelehnten Anfrage wurde
geprüft und verworfen (würde `apply_rate_limit`s bewusst
threadpool-freies Design unterlaufen). (2) **Alarmierung bei
Anomalien** bleibt vollständig offen (kein Kill-Switch, keine
Benachrichtigung) — eigenes, deutlich grösseres Vorhaben (braucht
zuerst eine Entscheidung über den Kanal), nicht Teil dieser
"am schnellsten fertig"-Scheibe. (3) Cloudflares eigene Security
Events weiterhin nicht ausgewertet (unverändert gegenüber oben).

**Nebenbei gefunden und gefixt**: `auth_db.prune_old_logs` (90 Tage
Aufbewahrung) deckte `tarpit_hits` noch nie ab, seit die Tabelle unter
Stufe 3.5 eingeführt wurde — gefunden, weil `activity_by_subnet` genau
diese Tabelle abfragt und sonst für immer unbegrenzt gewachsen wäre.
Gefixt (Löschung von Zeilen älter als `LOG_RETENTION_DAYS`, wie bei
den drei anderen Log-Tabellen), eigene Tests ergänzt.

✅ **`/code-review high` auf dem committeten Diff (PR #244) gefunden
und gefixt**: (1) **wichtig, echter, vorbestehender Bug** —
`auth_db.mask_ip` behandelte jede IPv4-mapped-IPv6-Adresse
(`::ffff:a.b.c.d`, was ein Dual-Stack-Socket für einen IPv4-Client
zeigt) fälschlich als generisches IPv6 — der erste `split(":")`-Teil
ist dort leer (die `::`-Elision), die Schleife bricht sofort ab, JEDE
solche Adresse maskiert auf dasselbe `"::"`. Unauffällig, solange
`ip_masked` nur pro Zeile angezeigt wurde (`search-log`/`tarpit-log`),
aber `activity_by_subnet` ist die erste Funktion, die tatsächlich
VIELE echte Clients über diesen Wert aggregiert — hätte beliebig viele
unterschiedliche Subnetze in einer einzigen, falsch dominant oder
falsch unauffällig wirkenden `"::"`-Zeile zusammengeworfen. Gefixt:
IPv4-mapped-Form wird jetzt vor dem generischen IPv6-Pfad erkannt und
wie IPv4 maskiert, Tests ergänzt. (2) **wichtig**: ein fehlgeschlagener
Refetch (z. B. Zeitfenster-Wechsel nach erfolgreichem Erstladen)
löschte `entries` nicht — Fehlerbanner und die alten Zeilen des
VORHERIGEN Fensters erschienen gleichzeitig, während das Dropdown
schon das neue Fenster zeigte. Gefixt: `entries`/`totalSubnets` werden
beim Fehler geleert. (3) **wichtig**: `load()` hatte keine Anfragen-
Reihenfolge-Absicherung — bei schnellem Fenster-Wechsel konnte eine
ältere, langsamere Antwort eine neuere überschreiben. Gefixt: ein
`useRef`-Zähler verwirft jede Antwort, die nicht mehr zur zuletzt
angeforderten Anfrage gehört. (4) **Nit**: `activity_by_subnet`s
Docstring behauptete fälschlich "newest activity first" — die
tatsächliche Sortierung ist Teergrube-Treffer zuerst, dann Suchvolumen,
dann Aktualität (wie `admin.py`s Endpoint-Docstring und dieser Eintrag
es korrekt beschreiben). Gefixt. (5) **Nit**: der ursprüngliche
`top_n`-Test rief `activity_by_subnet` direkt auf (die Funktion kennt
gar kein `top_n` — das Slicing passiert erst in `admin.py`) und
schnitt dann seine eigene, bereits korrekt sortierte Liste selbst zu —
testete also nie die echte Endpoint-Kappung. Umbenannt (testet jetzt
nur noch die Sortierung) + echter Endpoint-Test ergänzt, der
`len(entries) == top_n` bei `total_subnets > top_n` prüft. (6) **Nit,
gefixt**: während eines Ladevorgangs blitzte kurz "keine Aktivität"
auf, bevor echte Daten ankamen — neuer `isLoading`-Zustand unterdrückt
die Leer-Meldung währenddessen, zeigt stattdessen denselben
"Lädt…"-Text wie Backlog Ticket 7s Besucherzähler-Kachel. **Bewusst
nicht gefixt** (vorbestehend, nicht durch diesen Diff eingeführt,
betrifft andere Seiten): `usePaginatedAdminLog` (von
`AdminSearchLog.jsx`/`AdminTarpitLog.jsx`/`AdminAuditLog.jsx` genutzt)
hat dieselbe Stale-Daten-bei-Fehler-Lücke wie Fund (2) oben — diese
neue Seite nutzt den Hook nicht (anderes Datenmodell: Zeitfenster
statt Pagination), kopiert die Lücke also nicht aktiv, behebt sie aber
auch nicht für die anderen Seiten mit — ausserhalb des Scopes dieses
Tickets. 439 Backend- (3 neu) + 183 Frontend-Tests (1 neu) grün,
Lint/tsc/depcruise/Prettier erneut sauber.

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

✅ **Heute-Scheibe 2 umgesetzt (2026-12-23)**, bewusst auf das begrenzt,
was OHNE Routing-Umbau wirklich fertig wird (`advisor()`-Runde vor der
Umsetzung korrigierte drei Annahmen, s. u.):
- **`public/sitemap.xml`**: enthält bewusst NUR `/`, nicht `/search`/
  `/top`. Grund (vom `advisor()` gefunden, nicht selbst bemerkt):
  `index.html`s `<link rel="canonical">` ist auf JEDER Route
  hardcoded auf `/` (`deploy/Caddyfile`s `try_files {path} /index.html`
  liefert für `/search`/`/top` dieselbe `index.html` aus, es gibt noch
  keine eigene Route-HTML) — weitere URLs in die Sitemap aufzunehmen
  hätte einem Crawler "indexiere das" gesagt, während dieselbe Seite
  sich selbst als Duplikat von `/` deklariert. `/top` bezieht seine
  Daten zusätzlich über `/v1/wines/top`, was `robots.txt` für jeden
  Crawler sperrt — ob ein Crawler, der robots.txt auch bei eigenen
  Rendering-Fetches respektiert, diese Daten je sieht, ist unklar.
  `robots.txt` bekam eine `Sitemap:`-Zeile.
- **Schema.org JSON-LD** (`Organization`+`WebSite`) in `index.html` —
  bewusst OHNE `SearchAction`: `/search` liest bis heute keinen `?q=`-
  Query-Parameter (verifiziert, kein Treffer für `useSearchParams|
  searchParams|location.search|\?q=`), ein `SearchAction` wäre also
  eine funktionslose Attrappe gewesen.
- **Echter, substantieller Content** statt nur Marketing-Claim: neue
  "Was FineWinePrice macht"-Sektion auf der Hero-Seite (3 Absätze,
  alle 4 Sprachen) UND dieselbe Beschreibung statisch im `<noscript>`-
  Block von `index.html` (die einzige Stelle, die ein NICHT-JS-
  ausführender Fetcher je sieht — ein JS-ausführender Crawler rendert
  stattdessen `Hero.jsx`s eigene, übersetzte Fassung, beide müssen sich
  deshalb nicht wortgleich entsprechen).

**`/code-review high` auf dem Diff gefunden und gefixt (2 wichtige
Funde, inhaltlich, nicht technisch)**: die erste Textfassung der neuen
"Was FineWinePrice macht"-Sektion überzeichnete tatsächlich zwei
Produkteigenschaften — (1) behauptete "median and quartile price
bands", `api/routes.py`s `_aggregate_prices` liefert aber nur Median
plus `low=min(...)`/`high=max(...)` (Bucket-Minimum/-Maximum, keine
Quartile — `AggregatedPricePoint`s eigener Docstring sagt das
explizit), und behauptete "traceable back to its source", obwohl
Provider/Standort laut demselben Docstring NIE Teil der Antwort sind
(ausser in der Admin-only-Lot-Stufe); (2) beschrieb drei aufsteigende
Stufen ("registered" → "logged-in" → Prognose als Login-Bonus),
tatsächlich kennt `_price_tier()` nur zwei kundenseitige Stufen
(anonym=Quartal, jeder eingeloggte Nicht-Admin=Woche, identisch für
"registriert" und "eingeloggt") plus eine admin-only Lot-Stufe, und der
Forecast-Endpoint (`GET /wines/{id}/forecast`) hat gar keine
Auth-Abhängigkeit — Prognosen sind schon heute für anonyme Besucher
sichtbar, kein Login-Bonus. Beide Funde gegen den Code verifiziert
(nicht nur übernommen), Text in allen 4 Sprachen korrigiert, der
zugehörige Vitest-Assert mitgezogen. Dazu 3 Nits gefixt: ein kaputter/
unklarer Satz in `index.html`s SearchAction-Kommentar, ein inzwischen
falscher "Schema.org/Sitemap nicht hier erledigt"-Kommentar (stand
noch direkt über dem jetzt tatsächlich implementierten JSON-LD-Block),
uneinheitliche Gedankenstrich-Typografie (`--` statt `—`) in der neuen
Kopie gegenüber der direkt darüber liegenden `hero.subline`. 184
Frontend-Tests grün (1 neu), Lint/tsc/depcruise/Prettier sauber,
`npm run build` manuell verifiziert (JSON-LD parst, `sitemap.xml` ist
gültiges XML, `<noscript>`-Inhalt landet im gebauten `dist/index.html`
— kein eigener Vitest-Testpfad für diese statischen Dateien, da keine
Business-Logik). Echter Browser-Durchlauf (Chrome-Erweiterung
verbunden): Hero-Seite auf Deutsch UND Englisch korrekt gerendert,
dazu erstmals visuell die Backlog-Ticket-7-Kachel ("Visitors online
now") auf `/admin/dashboard` geprüft (zeigte `0`, korrekt — bisher nie
in einem echten Browser bestätigt). **Weiterhin offen** (grösseres,
eigenständiges Vorhaben, braucht zuerst echtes Per-Wein-Routing):
strukturierte Daten für einzelne Wein-/Preis-Entitäten (Product/Offer),
eine funktionsfähige `SearchAction`, eine Sitemap mit Wein-Einzelseiten.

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

✅ **Hauptursache gefixt (2026-12-23)**: `ulower()` ersetzt durch
precomputed `wines.canonical_name_ci`/`producer_ci`-Spalten (Unicode-
lowercase, exakt dieselbe Semantik wie `ulower()`, aber einmalig beim
DB-Build statt pro Zeile pro Query berechnet) — `/search` läuft jetzt
komplett in nativem SQL, kein Python-Callback mehr. Verifiziert:
- **1:1 identische Ergebnisse** für 13 repräsentative Queries (Akzente,
  Gross-/Kleinschreibung, Sonderzeichen) gegen einen echten DB-Rebuild
  — keine Verhaltensänderung.
- **4-19x schneller** pro einzelner Query (z. B. "lafite": 1.05s → 0.057s).
- **Realer Lasttest gegen das echte `Dockerfile.api`-Image (Python
  3.12) mit `docker run --cpus=2`** (Produktionsserver hat exakt 2
  Kerne, `nproc` per SSH verifiziert — nicht gegen die 14-Kern-
  Dev-Maschine getestet, das hätte das Bild beschönigt): bei den
  ursprünglich gemeldeten 20 gleichzeitigen Requests blockiert
  `/v1/stats` jetzt nur noch ~0.35s (vorher 15+ Sekunden Totalausfall);
  die 20 Suchanfragen sind nach ~3s komplett durch.
- **Ehrlich eingegrenzt**: bei 70 gleichzeitigen Requests (die andere,
  höhere Laststufe aus dem ursprünglichen Repro) bleibt auf dem
  2-Kern-Server eine spürbare Verzögerung (~14s Gesamtzeit) — das ist
  jetzt aber echte, erwartbare CPU-Sättigung (CPU-Auslastung während
  des Tests ~12 von 14 Kernen auf der Dev-Maschine, also echte
  Multi-Core-Parallelität, keine GIL-Pathologie mehr), keine
  Prozess-weite Blockade mehr wie vorher — `/v1/stats` erholt sich
  nach der ersten Verzögerung wieder normal, statt dauerhaft zu hängen.
  Für diese verbleibende Hochlast-Situation ist eine Zugriffsbegrenzung
  VOR der API (Rate-Limiting/Turnstile, Ticket 2) die passendere
  Verteidigungslinie als ein weiterer Code-Fix hier — ein Angreifer,
  der nie 70 gleichzeitige Requests schicken kann, erreicht dieses
  Limit gar nicht erst.

399 Backend-Tests weiterhin grün (2 neue: `test_search_case_
insensitive_for_producer`, Produzenten-Pendant zum bestehenden
Akzent-Test), Pylint weiterhin 10.00/10, Datenpipeline-Tests (807)
weiterhin grün. **Braucht einen DB-Rebuild** (neue `NOT NULL`-Spalten
in `wines`) — ein echter `data/build_db.py`-Lauf gegen die lokale
Archiv-Kopie wurde durchgeführt und liefert identische Lot-Zahlen
(5.491.466) wie der vorherige Stand; muss vor dem Produktions-Deploy
dieses Fixes auf den Server kopiert werden (gleicher Ablauf wie
`deploy/README.md`s "Updating the price DB").

### 7. Live-Besucherzähler ("wie viele Leute sind gerade auf der Seite")
**Priorität: mittel.**

Nutzerwunsch 2026-12-22: sichtbar machen, wie viele Besucher:innen
aktuell auf der Seite sind — ausdrücklich auch nicht eingeloggte
(anonyme) Besucher:innen, nicht nur angemeldete Nutzer:innen. Aktuell
gibt es dafür keine Lösung: `search_log`/`session_activity` (Phase 3c)
und das neue `tarpit_hits`-Log (Ticket 3/4) sind beide auf konkrete
Requests/Vorfälle ausgelegt, nicht auf eine laufende "wie viele sind
gerade aktiv"-Kennzahl.

Mögliche Ansätze (noch keine Entscheidung, bei Umsetzung zu klären):
- Einfacher In-Memory-Zähler im API-Prozess: pro Request (eingeloggt
  oder anonym) `client_ip()` + Zeitstempel in einem kurzlebigen
  Sliding-Window puffern (ähnliche Mechanik wie `tarpit.py`s
  Token-Bucket), "aktive Besucher" = distincte IPs der letzten N
  Minuten. Einfach, aber lebt nur im Prozessspeicher (geht bei jedem
  Neustart/Deploy auf 0, kein Problem bei einem einzelnen `uvicorn`-
  Prozess, würde aber bei einer künftigen Multi-Worker-Architektur,
  s. Ticket 6, eine gemeinsame Ablage brauchen).
- Alternative: Cloudflare liefert "Unique Visitors"/Traffic-Analytics
  pro Zeitfenster bereits im Dashboard mit (Analytics-Tab) — vor
  eigenem Code prüfen, ob das über die Cloudflare-API abrufbar und für
  eine Admin-Dashboard-Kachel ausreichend ist (kein eigener Tracking-
  Code nötig, kein zusätzliches Datenschutz-Risiko durch eigene
  IP-Speicherung).
- Anzeige: neue Kachel im bestehenden Admin-Dashboard (`AdminDashboard.
  jsx`, Phase 3d) oder, falls gewünscht, eine einfache öffentliche
  Anzeige auf der Seite selbst ("X Besucher gerade online") — letzteres
  wäre eine Produktentscheidung, nicht nur ein Admin-Tool.

✅ **umgesetzt 2026-12-22/23** (Nutzerentscheidung 2026-12-23: nur die
Admin-Dashboard-Kachel, keine öffentliche Anzeige in diesem Slice —
beide offenen Fragen oben damit beantwortet):
- **Cloudflare-Variante geprüft und verworfen**: ein Free-Plan-Zone hat
  laut Cloudflares eigener FAQ (developers.cloudflare.com, geprüft
  2026-12-23) einen dokumentierten 24h-Daten-Lag für die
  Standard-Zone-Analytics — "gerade jetzt" ist darüber gar nicht
  abbildbar. Die separate GraphQL Analytics API wurde nicht
  abschliessend geprüft (kein dokumentierter Freshness-Wert für eine
  Free-Zone gefunden) — bräuchte ohnehin einen neuen, Analytics-
  skopierten API-Token (der bestehende Token aus Ticket 1 hat kein
  Analytics-Read-Scope), daher nicht weiter verfolgt für diesen Slice.
- **In-Memory-Zähler umgesetzt** (`api/visitor_tracker.py`): genau der
  oben skizzierte Ansatz — pro-Request `client_ip()` in ein
  lock-geschütztes, prozessglobales Sliding-Window (5 Minuten,
  `WINDOW_SECONDS`), distincte IPs = "aktiv". Verdrahtet als reines
  ASGI-Middleware (`VisitorTrackingMiddleware`, `main.py`, VOR
  `CORSMiddleware` registriert) über ALLE `/v1/*`-Routen inkl.
  `/v1/admin/*` — die naheliegende "Pfad `/v1/admin` ausschliessen"-
  Idee wurde verworfen, weil das die Admin-eigenen `/v1/stats`-,
  `/v1/search`- etc.-Aufrufe trotzdem mitgezählt hätte; stattdessen
  schliesst `GET /v1/admin/active-visitors` (neuer, bewusst von
  `/dashboard` getrennter Endpoint — letzterer macht echte `COUNT(*)`-
  Queries, soll aber alle paar Sekunden pollbar bleiben) die eigene
  IP des aufrufenden Admins zur Lesezeit aus (`exclude_ip`-Parameter).
- **Metrik-Definition bewusst dokumentiert, nicht stillschweigend
  verschärft**: "distincte IPs mit einem Request in den letzten 5
  Minuten" ist NICHT dasselbe wie "Personen, die gerade eine Seite
  anschauen" — ein stiller Leser zwischen zwei Requests fällt aus dem
  Fenster, eine Bot-Flut zählt genauso mit wie ein echter Besuch. Für
  anonyme Besucher reicht das: `Hero.jsx`/`StatsChips.jsx` ruft `GET
  /v1/stats` beim Seitenaufruf auch für ausgeloggte Besucher ab, und
  diese Route wird nie aus Cloudflares Edge-Cache bedient
  (`cf-cache-status: DYNAMIC`, live verifiziert 2026-12-23) — erreicht
  also garantiert diesen Prozess.
- **Live verifiziert** (nicht nur Unit-Tests): echter `uvicorn`-Prozess,
  ein anonymer Aufruf über die tatsächliche LAN-Adresse der Maschine
  UND Admin-Aufrufe über `127.0.0.1` (zwei GENUINE unterschiedliche
  Quell-IPs, nicht simuliert) → `GET /v1/admin/active-visitors` liefert
  korrekt `count: 1` (LAN-Aufrufer gezählt, der über Loopback
  aufrufende Admin sich selbst ausgeschlossen). Ein Browser-Live-Check
  der neuen Kachel selbst (`npm run dev` + Login) konnte in dieser
  Session nicht durchgeführt werden (keine Chrome-Extension-Verbindung
  verfügbar) — bewusst hier vermerkt, nicht verschwiegen.
- **Bewusst nicht Teil dieses Fixes**: Multi-Worker-/Multi-Prozess-
  Deployment (der Zähler ist pro-Prozess, geht bei jedem Deploy/Restart
  auf 0 — identische, bereits akzeptierte Einschränkung wie bei
  `tarpit.py`/`ratelimit.py`); kein Kill-Switch/Alarm (das ist Ticket 4,
  nicht Ticket 7); keine öffentliche Anzeige (Nutzerentscheidung oben).
- **`/code-review high` auf dem committeten Diff** (2026-12-23) fand
  zwei echte Lücken, beide gefixt bzw. ehrlich dokumentiert statt
  stillschweigend übernommen: (1) `_last_seen` hatte keine Grössen-
  Obergrenze, UND die Doku behauptete fälschlich, ein IP-Flood bliebe
  durch Stufe 3.1/3.2/Teergrube begrenzt — stimmt nicht, die Middleware
  feuert vor jeder Routing-/Dependency-Auflösung, trifft also auch
  `/v1/stats` (unauthentifiziert, ungedrosselt) und abgelehnten
  Traffic. **Gefixt**: `visitor_tracker._MAX_TRACKED_IPS` (50.000),
  verdrängt den am längsten inaktiven Eintrag statt unbegrenzt zu
  wachsen. (2) `exclude_ip` ist pro-IP, nicht pro-Identität — ein
  Admin mit zwei Tabs/Geräten kann sich doppelt zählen, ein echter
  Besucher hinter derselben IP/demselben NAT wird fälschlich
  mitausgeschlossen. **Bewusst nicht per Identitäts-Umbau gefixt**
  (bräuchte `auth.py`s JWT-/Session-Prüfung ein zweites Mal im
  ASGI-Middleware, ausser Verhältnis für diese interne, sicherheits-
  folgenlose Live-Zahl), stattdessen ehrlich als akzeptierte
  Einschränkung dokumentiert (`visitor_tracker.py`s Docstring,
  `docs/data-api-security-plan.md`s STRIDE-Zeile).

### 8. Google/Bing Search Console einrichten + SEO-Feinschliff
**Priorität: mittel, ergänzt Ticket 5.**

Nutzerwunsch 2026-12-22: Google Search Console und Bing Webmaster
Tools für `finewineprice.com` einrichten (Property verifizieren,
Sitemap einreichen) und die Applikation selbst weiter SEO-seitig
optimieren. Ergänzt, dupliziert nicht, Ticket 5's bereits umgesetzte
Heute-Scheibe (robots.txt-Fix, `llms.txt`, OG-/Twitter-Tags) und dessen
bewusst offen gelassenen Rest (strukturierte Daten/Schema.org,
Sitemap, Content-Erweiterung):

- **Search-Console-Verifizierung**: entweder DNS-TXT-Eintrag (Cloudflare
  DNS, kein Code) oder HTML-Meta-Tag/Datei-Upload (`index.html`/
  `public/`) — DNS-Variante vorzuziehen, da sie keinen Deploy braucht
  und nicht an einen bestimmten Build gebunden ist.
- **Sitemap**: `public/sitemap.xml` existiert noch nicht — setzt
  sinnvollerweise voraus, dass es überhaupt indexierbare, stabile URLs
  gibt (aktuell ist die Wein-Detailansicht clientseitig geroutet, keine
  eigene URL pro Wein, siehe Ticket 5's "Content-Erweiterung" Punkt);
  ggf. zusammen mit Ticket 5's Schema.org-Arbeit sinnvoll zu bündeln,
  statt getrennt zu bearbeiten.
- **Bing Webmaster Tools**: kann die Google-Search-Console-Property
  meist direkt importieren (kein komplett separater Verifizierungs-
  schritt nötig) — bei Umsetzung prüfen.
- **Laufende Optimierung**: nach Einrichtung liefern beide Tools reale
  Daten (welche Suchanfragen/Crawling-Fehler/Indexierungsstatus) —
  das ist auch die Grundlage, um Ticket 5's "weitere SEO-Optimierung"
  zielgerichtet statt blind zu priorisieren.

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
