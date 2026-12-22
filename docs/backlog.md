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

## Erledigt
(noch keine Einträge)
