# Bauplan: Schutz der eigenen Daten & API gegen Bots, Scraper und AI-Modelle

## 1. Summary

Wir haben Wochen in Erschliessung, Ingestion, Cleansing und Structuring der
Auktionspreis-Datenbasis investiert (22 Häuser, Millionen Zeilen,
`docs/price-prediction-plan.md`s gesamte Preis-Prognose-Pipeline baut
darauf auf). Dieser Plan sichert dieses Ergebnis gegen Abfluss ab: kein
Bot, Scraper, Konkurrent oder AI-Trainings-Crawler soll die Rohdaten
rekonstruieren können — weder über die API noch über das, was der Browser
cleartext ausliefert.

**"Zero Tolerance" muss definiert werden, um ein Abnahmekriterium zu sein
(D1).** Die wörtliche Lesart — "niemand kann je irgendetwas extrahieren" —
ist technisch unerreichbar: Wir selbst haben in den letzten Wochen 22
Häuser mit camoufox gegen Azure-WAF, einer Residential-IP gegen Sothebys
und gelöstem Turnstile gescraped. Ein ähnlich ausgestatteter Angreifer
rekonstruiert aus genügend Browser-Renderings irgendwann alles, was
gerendert wird. Die **erreichbare** Lesart, die "zero tolerance" ehrlich
einlöst: **die Rohdaten (einzelne Lose, exakte Preise, exakte Daten)
verlassen den Server NIE, an NIEMANDEN — auch nicht an zahlende Kunden.**
Ausgeliefert werden ausschliesslich abgeleitete/aggregierte Produkte
(Indizes, Bänder, die Stufe-5-`price_forecasts`-Ausgabe aus dem
Preis-Prognose-Plan, zeitlich/preislich geglättete Punkte). Alles andere
— Rate-Limits, Bot-Erkennung, Verträge — macht Extraktion teuer und
nachweisbar, verhindert sie aber nicht absolut. Das ist die Grenze, gegen
die dieser Plan baut, nicht gegen die unerreichbare.

**Scope-Trennung (wichtig für die Massnahmen):** "Bots" (Scraper,
Harvester, Account-Farmen) sind ein Transport-/Verhaltens-Problem (Rate,
Enumeration, Fingerprint) — Stufe 1/3. "AI-Modelle" als
Trainings-Crawler sind ein anderes Problem (robots.txt/llms.txt,
Cloudflare-AI-Bot-Regeln, ToS) — Stufe 6. Beide Kategorien brauchen
zusätzlich Stufe 4 (Daten-Shaping), weil die eigentliche Verteidigung
ist, was der Server überhaupt herausgibt — nicht, wer fragt.

**Umsetzung:** Dieser Bauplan wird (wie das Preis-Prognose-Projekt) von
einem anderen Modell (deepseek) implementiert; Review durch Claude
(ggf. ein fortgeschritteneres Modell), nach demselben Verfahren wie
`docs/price-prediction-plan.md`s §7. Dieses Dokument selbst enthält noch
keinen Code — es ist die Review-Stufe vor jeder Umsetzung.

---

## 1a. Fortschritts-Übersicht (Stand 2026-12-17)

| Stufe/Schritt | Status |
|---|---|
| 0.1 Exposure-Inventar | ✅ erledigt 2026-12-15 — Supabase-Live-Status geklärt (Nutzer-Bestätigung): `priceData/supabase/` ist tot/nur lokal, kein paralleler Leseweg |
| 0.2 Angreifer-Modell | 🟡 Baseline dokumentiert (§2), formaler 5-Fälle-Abuse-Case-Katalog weiterhin nicht ausgeschrieben (nicht blockierend für Stufe 2, siehe 0.3) |
| 0.3 STRIDE/Abuse-Case-Matrix | ✅ erledigt 2026-12-15 für den heutigen Endpoint-Stand (siehe §5, Stufe 0) — Stufe 2 vollständig abgedeckt, Stufe 1/3/4/5 bewusst als offenes, akzeptiertes Risiko markiert |
| D1 Zero-Tolerance | ✅ entschieden 2026-11-13, inkl. Nutzer-Zusatz (Prävention + Detektion) |
| D2 Zugriffsstufen | ✅ entschieden 2026-11-13 |
| D3 Öffentliches API? | ✅ entschieden 2026-11-13: nein, nur eigene UI |
| D4 Edge/WAF-Anbieter | 🟡 Tendenz genannt (Supabase Cloud + Cloudflare/netcup), nicht final — unverändert durch 0.1 (0.1 betraf nur die Auth-*Technologie* dieser Phase, nicht die Deployment/Hosting-Frage; kein Supabase für Auth entschieden, Hosting-Tendenz bleibt offen) |
| D5 Rechtliche Durchsetzung | 🟡 Eigentümer geklärt (Nutzer); 6.1.1 (`docs/database-investment-memo.md`) + 6.1.2 (`docs/tos-anti-scraping-clause.md`, v0.2) erledigt, Rechtsberatungs-Review (6.1.4) offen |
| Stufe 2 (Identität) | ✅ Gate G0 erfüllt und umgesetzt 2026-12-15 — Phase 2 "Auth-Fundament" (Registrierung/Login/Logout/Profil, eigene SQLite-Userdatenbank, `api/auth.py`); 2.4 (Admin-Rollen-Durchsetzung) umgesetzt 2026-12-17 — Phase 3a "Admin-Fundament" (`require_admin`, Nutzerverwaltung, Online-Status, `api/admin.py`); 2.5 (MFA/TOTP) umgesetzt 2026-12-17 — Phase 3b (`api/mfa.py`, `api/totp.py`) |
| Stufe 5 (5.3 Audit-Log, Teilscope) | 🟡 Gate G0 für Phase-3c-Scope erfüllt 2026-12-17 (Scope-Abgrenzung + Retention/IP-Entscheidung, siehe 5.3); Search-Log + Aktivitätshistorie + Admin-Aktions-Log umgesetzt (Phase 3c, `search_log`/`session_activity`/`admin_action_log` in `api/auth_db.py`, drei neue `GET /v1/admin/*`-Endpoints, `AdminSearchLog.jsx`/`AdminAuditLog.jsx`/`AdminUsers.jsx`-Verlauf) — damit ist die in 2.4's eigener STRIDE-Zeile versprochene Audit-Log-Lücke für `/v1/admin/users*` geschlossen. Volle 5.3-Vision (jeder Request/Endpoint) bleibt explizit offen |
| Admin-Dashboard + Import-Trigger | ✅ umgesetzt 2026-12-17 — Phase 3d (`GET /v1/admin/dashboard`, `POST /v1/admin/import/trigger`, `api/admin.py`/`AdminDashboard.jsx`); bewusst nach 3b (MFA), siehe diese Phase's eigene STRIDE-Zeile — der Import-Trigger verlangt `totp_enabled`, sonst 403 |
| Stufe 0 (Rest)/3/4.1/4.2/4.4/4.5 | ⬜ eigene, noch nicht begonnene Phasen |
| Stufe 4.3 (Tarif-abhängige Aggregation) | ✅ umgesetzt 2026-12-22 — ausgelöst durch einen externen Bericht, der die Lücke live demonstrierte (siehe Stufe 4.3's eigene Zeile für Details); `/wines/{id}/prices` liefert jetzt Quartals-/Wochen-/Rohdaten je nach anonym/registriert/Admin, nie mehr Rohlose für Anonyme |
| Stufe 1.2 (WAF) + Deployment | 🟡 D4 weiterhin nicht final entschieden, aber Nutzerwunsch 2026-12-22: Top-Priorität, siehe `docs/backlog.md`. `/v1/docs`/`/v1/redoc`/`/v1/openapi.json` (volles Endpoint-Schema, bis 2026-12-22 öffentlich ohne Auth erreichbar) standardmässig deaktiviert (`API_DOCS_ENABLED`-Flag), `robots.txt` härtet bekannte KI-Crawler aus — beides unabhängig von D4 schon umsetzbar gewesen, jetzt erledigt |

---

## 2. Established Facts (live gegen den Code verifiziert, 2026-11-13)

**Heutiger Live-Exposure-Stand — `api/main.py` (FastAPI, 118 Zeilen):**
- **Kein Auth, kein Rate-Limit, keine Autorisierung.** Jeder der 3
  Endpunkte ist ohne Identität, ohne Token, ohne Quote aufrufbar.
- `CORSMiddleware` erlaubt nur `http://localhost:5173` — das ist eine
  reine Browser-Komfort-Einstellung, **keine Sicherheitskontrolle**: ein
  `curl`/`requests`/Agenten-Call ignoriert CORS vollständig (siehe G1 in
  §4).
- `GET /wines/{wine_id}/prices` liefert die **volle, ungekürzte
  Rohpreis-Zeitreihe** einer Serie: Datum, exakter Preis, Währung,
  Haus-Name, Auktionsort — kein Limit, keine Aggregation, keine
  Tarifstufe.
- `wine_id` ist eine fortlaufende Integer-Primärschlüssel-Spalte. Ein
  simples `for i in range(1, N): GET /wines/{i}/prices` deckt die
  **gesamte** Datenbasis ab — keine Enumerations-Hürde, kein Rätselraten
  nötig. `GET /search?q=` ist zusätzlich ein Name→ID-Oracle, falls IDs
  je verschleiert werden.
- `GET /wines/top?n<=50` und `/search?n<=100` begrenzen nur die
  Antwortgrösse EINES Calls, nicht die kumulierte Menge über viele Calls.

**`price-service-ui`** (React/Vite-SPA, `axios`): ruft `/search`,
`/wines/top`, `/wines/{id}/prices` über relative Pfade auf — kein Token,
kein Session-Handling im Client. Reiner Durchreicher der obigen API.

**Noch nicht öffentlich deployed.** Repo-weite Suche nach
`Dockerfile`/`fly.toml`/`vercel.json`/`docker-compose*`/`Procfile`
ergab **keinen Treffer** — die API läuft heute nur lokal (`uvicorn`) und
die UI nur über `vite dev`. **Das ist der entscheidende Hebel dieses
Plans:** Härtung kann VOR dem ersten Live-Gang entstehen, nicht als
Incident-Response auf einen bereits erfolgten Abfluss.

**`priceData/supabase/`** — ein eigenständiges Supabase-Projekt mit
Migrations (`create_wine_tables`, `create_wine_domain_model`,
`simplified_wine_schema`, `add_reference_tables`, …) und einer
`.branches/_current_branch` (`main`). `priceData/supabase_config.py`
liest `SUPABASE_URL`/`SUPABASE_ANON_KEY`/`SUPABASE_SERVICE_ROLE_KEY` aus
Env-Variablen, **Default-URL ist `http://localhost:54321`** (lokaler
Supabase-CLI-Standardport) — kein im Repo sichtbarer Beleg für ein
verlinktes REMOTE-Projekt, aber auch kein Beleg für das Gegenteil (Keys
liegen per Definition nicht im Repo). **Offen, muss in 0.1 vom
Projekt-Owner bestätigt werden:** existiert ein live/remote
Supabase-Projekt mit echten Daten? Falls ja: welche RLS-Policies hat der
`anon`-Key? Ein zu permissiver `anon`-Key würde jede andere Massnahme in
diesem Plan umgehen, weil er einen zweiten, parallelen Lesezugang auf
dieselben Daten darstellen könnte.

**`priceservice`** (Java/Spring, Gradle) — **kein REST-Controller
irgendwo im Code** (`@RestController`/`@GetMapping`/… ergab keinen
Treffer in `priceservice`, `VinoDomain`, `VinoImporter`, `PersiCommons`).
Es ist ein reiner lokaler Excel→DB-Importer
(`WineAuctionImportRunner`/`ExcelWineReader`), verbunden gegen
`jdbc:postgresql://localhost:5432/winefeed` mit den Default-Credentials
`postgres/postgres` (`application.properties`). Kein öffentlicher Server
heute — aber auf der Inventarliste, falls das je geändert wird, und die
Default-Credentials sind unabhängig davon ein Finding (0.1).

**`.github/workflows/ingest.yml`** lädt rohe Haus-JSONs als
`auction-archive`-Artifact hoch (siehe `docs/price-prediction-plan.md`-
Kontext). Exposure-Risiko nur, falls das Repo öffentlich ist/wird —
Status in 0.1 zu klären, nicht Teil dieses Dokuments.

**Eigene Angreifer-Fähigkeiten als realistische Baseline (§3's D1
begründend):** `ingest/fetchers/` enthält 22 Häuser-Scraper, darunter
camoufox gegen eine Azure-WAF-JS-Challenge (`sylvies.py`), eine
Residential-IP gegen Cloudflare Turnstile (`sothebys`, laut
`AGENTS.md` nur lokal lauffähig), und robuste Pagination-Heuristiken
gegen Server, die aktiv versuchen, Bots zu verwirren (z. B.
`bestwineauctions.py`s Clamp-Erkennung gegen endlos wiederholte
Pager-Seiten). Jede Massnahme in diesem Plan muss gegen diese
Fähigkeiten bestehen, nicht gegen einen naiven `requests.get`-Scraper.

---

## 3. Entscheidungen (D-Nummern, blockieren Gate G0)

| # | Entscheidung | Empfehlung | Begründung |
|---|---|---|---|
| D1 | Zero-Tolerance-Definition | **Entschieden (2026-11-13):** Rohdaten verlassen den Server nie, an niemanden — auch nicht an zahlende Kunden; nur abgeleitete/aggregierte Produkte werden ausgeliefert. **Nutzer-Zusatz:** vollständige Enumeration ist technisch nicht zu 100% verhinderbar, muss aber zuverlässig FESTGESTELLT werden (Rate-Limit pro User/IP, Stufe 3) — Prävention UND Detektion, nicht Prävention allein | Siehe §1 — die wörtliche Lesart ist technisch unerreichbar, diese Lesart ist die einzige testbare und erreichbare |
| D2 | Zugriffsstufen | **Entschieden (2026-11-13):** mind. 3 Stufen: anonym / registriert / paid (+ intern für eigene Dienste) | Ohne Stufen ist Daten-Shaping (Stufe 4) nicht entscheidbar — jede Stufe braucht eine eigene Granularitäts-Grenze |
| D3 | Öffentliches API-Produkt? | **Entschieden (2026-11-13): NEIN — nur die eigene UI (`price-service-ui`) ist Konsument, es gibt kein Dritt-Kunden-API-Produkt.** | Vereinfacht Stufe 2 erheblich: Identität ist Login-Session der eigenen Nutzer, kein Self-Service-API-Key-Issuing, keine B2B-Verträge/SLAs nötig |
| D4 | Edge/WAF-Anbieter | **Noch offen, Tendenz genannt (2026-11-13):** DB vermutlich Supabase Cloud, Applikation vermutlich Cloudflare und/oder ein eigener Mini-Server bei netcup — noch nicht final entschieden | Kostenpflichtige/vertragliche Entscheidung, hier nicht vorwegzunehmen. **Wichtig:** falls Supabase Cloud tatsächlich die Produktions-DB wird, macht das 0.1's RLS-Policy-Audit zur Pflicht-Voraussetzung, nicht zur Kann-Prüfung (siehe 0.1) |
| D5 | Rechtliche Durchsetzung | **Eigentümerfrage geklärt: Nutzer selbst.** Inhaltliche Klärung siehe Chat-Antwort 2026-11-13 (ToS-Anti-Scraping-Klausel, DMCA-Takedown bei US-Hosting, UWG + Datenbankschutzrecht sui generis als vermutlich stärkster Hebel für diesen Fall). **Geklärt (2026-11-14):** Claude liefert den ersten ToS-Klausel-Entwurf als Startpunkt — erstellt als `docs/tos-anti-scraping-clause.md` (v0.1), markiert als nicht rechtsverbindlich. **Korrektur (Copilot-Review, 2026-11-15):** das sui-generis-Datenbankschutzrecht existiert nur EU-rechtlich (Richtlinie 96/9/EG), NICHT nach Schweizer Recht — die Schweiz hat die Richtlinie nie übernommen. In der Schweiz trägt stattdessen das Urheberrecht (Art. 4 URG, falls originell) + UWG; das EU-Recht gilt nur, wenn der Betreiber die Art.-11-Berechtigten-Voraussetzung erfüllt (Sitz/Staatsangehörigkeit in der EU/EWR, nicht blosse EU-Nutzer). Details s. `docs/tos-anti-scraping-clause.md` Ziffer 6(2). | Braucht Rechtsberatung für die finale Fassung (6.1.4); der Entwurf selbst ist kein Blocker für Stufe 1–5 |

**D1–D3 sind entschieden, D4/D5 teilweise offen — Gate G0 ist dadurch
NICHT mehr vollständig blockiert:** die vendor-agnostischen Teile
(Stufe 0/2/3/4 — Identität, Rate-Limiting-Logik, Daten-Shaping) können
beginnen, sobald 0.1–0.3 (Inventar, inkl. der jetzt dringlicheren
Supabase-RLS-Prüfung wegen D4) abgeschlossen sind. Nur Schritt 1.2
(WAF-Konfiguration) und alles Deployment-Spezifische warten auf die
finale D4-Entscheidung.

---

## 4. Guardrails (gelten für ALLE Stufen)

**G1 – CORS ist nie eine Kontrolle.** Eine CORS-Konfiguration ist
Browser-Komfort, kein Schutz gegen einen direkten HTTP-Client (curl,
`requests`, einen Agenten). Sie darf in keinem Abnahmekriterium als
erfüllte Massnahme gegen eine in §2/§5.0.3 benannte Bedrohung gezählt
werden. **Ausnahme CSRF:** CSRF ist per Definition ein browser-only-
Angriff (eine fremde Seite nutzt das automatische Mitschicken von
Credentials im Browser des Opfers aus) — ein direkter HTTP-Client
"führt" nie ein CSRF aus, er sendet einfach einen Request mit eigenen,
gültigen Credentials, was kein Angriff ist. Deshalb zählt der
Browser-erzwungene CORS-Preflight hier tatsächlich zusammen mit
`SameSite=Lax` als CSRF-Kontrolle (siehe `/v1/admin/users*`-Zeile in
§5, Stufe 0) — ohne das G1 zu widersprechen, da die hier abgewehrte
Bedrohung selbst browser-spezifisch ist.

**G2 – Keine Security-by-Obscurity als Abnahmekriterium.** "Unser Schema
ist nicht dokumentiert" oder "die ID ist schwer zu erraten" zählt allein
nie als Massnahme — nur in Kombination mit einer echten Kontrolle
(Rate-Limit, Auth, Shaping).

**G3 – Theater ist kein Schutz (D1 wörtlich nehmen).** Canvas-Rendering
von Charts, Anti-Devtools-JavaScript, Chart-als-Bild statt Rohdaten im
DOM: alles, was ein Browser rendert, ist durch denselben Browser
extrahierbar. Die einzige echte Verteidigung ist, dass der **Server**
nie mehr als eine tarifgerecht geformte, begrenzte Sicht pro Request
sendet (Stufe 4) — nicht, was der Client damit anstellt, nachdem er sie
hat.

**G4 – Rohdaten verlassen den Server nie (D1).** Jede neue/bestehende
Response wird gegen D1 geprüft: ein automatisierter Test (Grep/Schema)
stellt sicher, dass `lot_id`, exakter `price_per_bottle_eur`/`price`,
exaktes `lot_date` NIE im Response-Body vorkommen — für KEINE Tarifstufe.

**G5 – Jeder neue/geänderte Endpoint durchläuft vor Merge zwei Reviews:**
die Stufe-4-Shape-Checkliste (Granularität passt zur Tarifstufe, D1
eingehalten) UND den bestehenden Senior-Review-Prozess
(`docs/price-prediction-plan.md` §7 — hier referenziert, nicht neu
erfunden).

**G6 – Defense in Depth, kein Einzelschutz.** Ein Fund "X ist ungeschützt"
wird nicht durch "aber Y schützt doch" entwertet, wenn Y nachweislich
umgehbar ist (z. B. Rate-Limit pro IP umgangen durch Multi-IP). Jede
Stufe steht für sich UND in Kombination.

**G7 – Jede Massnahme braucht einen automatisierten Test.** Kein
"sollte eigentlich reichen" — Property-/Lasttest wie im Preis-Prognose-
Plan (dortiges G5).

**G8 – Rückrollbarkeit.** Jede Änderung an Auth-/Rate-Limit-/WAF-
Konfiguration läuft über Config/Migration, nie ein manueller Hotfix
direkt am Edge/Origin ohne Versionierung.

---

## 5. Micro-Steps

Notation wie im Preis-Prognose-Plan: **Aufwand** S ≤ 2 h, M ≤ ½ Tag,
L ≤ 1,5 Tage. **AC** = Abnahmekriterium. Schritte markiert **(Code)**
gehen an deepseek; **(operativ)** sind Nutzer-/Rechts-Aufgaben ohne Code.

### Stufe 0 – Inventar & Bedrohungsmodell (Voraussetzung, vor jedem Code)

**0.1 Exposure-Inventar vervollständigen** (S, Code+operativ)
- Übernimmt §2 als Startpunkt, schliesst die offene Lücke: ist
  `priceData/supabase` ein live/remote Projekt mit echten Daten? Falls
  ja, welche RLS-Policies hat `anon`? Owner-Bestätigung nötig, kein
  Code kann das aus dem Repo allein beantworten.
- AC: Tabelle Komponente × Status (live/tot/unklar) × Beleg, keine Zeile
  "unklar" ohne benannten Klärungs-Owner und Termin.
- **✅ erledigt 2026-12-15 (Nutzer-Bestätigung):** `priceData/supabase/`
  ist tot/nur lokal — kein live/remote Projekt, kein `anon`-Key mit
  echten Daten dahinter, also kein paralleler Leseweg, der die
  Stufe-2-Massnahmen dieses Plans umgehen könnte. Damit auch ADR-0001
  (`docs/adr-0001-server-client-boundary.md`) korrigiert: Phase 2 nutzt
  kein Supabase (dort fälschlich als Annahme einer früheren Session
  angenommen), sondern ein selbst gebautes FastAPI+JWT-Auth mit einer
  eigenen, von der read-only Preis-DB getrennten SQLite-Datei
  (`api/auth_db.py`) — Nutzer-Entscheid, siehe diese Phase's PR.

**0.2 Angreifer-Modell / Abuse-Cases** (S, Code)
- Mind. 5 Abuse-Cases ausschreiben (anonymer Scraper; registrierter
  Free-Account-Harvester mit "menschlich wirkendem" Tempo; AI-
  Trainings-Crawler; Konkurrent mit Account-Farm; Insider, der einen
  gültigen Paid-Key weiterverkauft/-gibt). Jeder Case referenziert die
  eigene Fetcher-Fähigkeit (§2) als Mindest-Angreifer-Niveau.
- AC: Dokument mit den 5 Cases, je Case: Ziel, Mittel, erwarteter
  Ertrag ohne Gegenmassnahme.

**0.3 STRIDE/Abuse-Case-Matrix** (M, Code)
- Matrix: jeder heutige + geplante Endpoint × jede Bedrohungskategorie
  × welche Stufe (1–6) sie abdeckt.
- AC: keine Zelle ohne Massnahme-Verweis oder explizit begründetes
  "akzeptiertes Risiko".
- **✅ erledigt 2026-12-15**, als Voraussetzung für Phase 2 "Auth-
  Fundament" (Stufe 2 = Identität), minimal für den heutigen Endpoint-
  Stand nachgezogen — keine vollständige Stufe-1/3/4/5-Umsetzung, nur
  die geforderte Zuordnung, damit keine Zelle unbegründet offen bleibt:

  | Endpoint-Gruppe | Spoofing | Tampering | Repudiation | Information Disclosure | DoS | Elevation of Privilege |
  |---|---|---|---|---|---|---|
  | `/v1/search`, `/v1/wines/top`, `/v1/wines/{id}/{vintages,prices,forecast}` (anonym, read-only) | n/a (keine Identität zu faelschen) | n/a (keine Schreiboperation) | `/v1/search` teilweise geschlossen, Phase 3c, 2026-12-17: best-effort `search_log` (`user_id` immer `NULL` heute, `query` auf 200 Zeichen gekappt, IP maskiert); die übrigen Endpoints dieser Gruppe (`top`/`vintages`/`prices`/`forecast`) bleiben **akzeptiertes Risiko, noch offen**, kein Audit-Log | D1/Stufe 4 (Daten-Shaping/Tiering) — **akzeptiertes Risiko, noch offen**, liefert heute die volle Rohserie (siehe `schemas.py`s `PricesResponse`-Docstring) | Stufe 3.1/3.2 ✅ umgesetzt 2026-12-23 für `/search`/`/prices` (`api/ratelimit.py`, hartes Token-Bucket pro IP UND pro eingeloggtem User, Details in Stufe 3.1's eigener Zeile) — `/wines/top`/`/vintages`/`/forecast` bleiben **akzeptiertes Risiko, noch offen** (nicht Teil dieses Fixes); `/v1/search`s eigenes Debounce-Verhalten im Frontend (300 ms) mildert client-seitig zusätzlich, ersetzt aber das serverseitige Limit nicht | n/a (keine Rollenstufen auf anonymen Endpoints) |
  | `POST /v1/auth/register` | Stufe 2: Passwort-Hash (bcrypt), keine Klartext-Speicherung | Stufe 2: Server validiert E-Mail/Passwort/ToS serverseitig (Pydantic), Client-Input nie ungeprüft übernommen | Stufe 2: `tos_version`+`tos_accepted_at` pro Account protokolliert (6.1.3) | Gleiche 409-Antwort verrät, ob eine E-Mail existiert — **akzeptiertes Risiko, noch offen** (Abwägung: Registrierung kann ohnehin nicht anders bestätigen; Login unten vermeidet das bewusst) | Stufe 3 (Rate-Limiting gegen Registrierungs-Spam) — **akzeptiertes Risiko, noch offen** | Bootstrap-Regel (erster User = admin) ist beabsichtigt, nicht ungewollt — dokumentiert in `api/auth_db.py` |
  | `POST /v1/auth/login` | Stufe 2: JWT-Signatur (HS256, Secret serverseitig) verhindert gefälschte Sessions | Stufe 2: Session-Zeile (`auth_db.sessions`) ist die Quelle der Wahrheit, nicht das Cookie allein | Stufe 5 (Login-Audit-Log) — **akzeptiertes Risiko, noch offen** | Einheitliche "invalid email or password" für falsche E-Mail UND falsches Passwort (`api/auth.py::login`) — kein Oracle | Stufe 3 (Brute-Force-Rate-Limit pro E-Mail/IP) — **akzeptiertes Risiko, noch offen** | `is_locked`-Check verhindert Login gesperrter Accounts; Rollen-Elevation nicht möglich (Rolle wird nie aus dem Request übernommen) |
  | `POST /v1/auth/logout`, `GET/PATCH /v1/auth/me` | Stufe 2: JWT-Signatur + Server-seitige `sessions.revoked_at`-Prüfung (nicht nur Client-Cookie); Identität kommt aus der Session-Zeile (`session["user_id"]`), nie aus dem Token-`sub` allein (Advisor-Runde-4-Fix, siehe §7) | Stufe 2: Passwortänderung verlangt aktuelles Passwort | Stufe 5 (Audit-Log für Passwortänderung) — **akzeptiertes Risiko, noch offen** | `UserResponse` gibt nie den Passwort-Hash zurück | Stufe 3 — **akzeptiertes Risiko, noch offen** | `get_current_user` liest Rolle aus der DB-Zeile, nie aus dem Client-Request — ein Nutzer kann sich nicht selbst zu `admin` machen |
  | `GET /v1/auth/tos` | n/a (keine Identität, öffentlich) | n/a (keine Schreiboperation) | n/a (anonymer Lesezugriff auf einen statischen Text, kein Audit-Bedarf) | Serviert bewusst nur die Klausel selbst, nicht den internen "Anhang" (Vollständigkeits-Check/offene Rechtsberatungs-Punkte, 6.1.4) — kein Leck interner Review-Notizen an Endnutzer | Stufe 3 — **akzeptiertes Risiko, noch offen**, derselbe Endpoint wie jeder andere anonyme Lesezugriff | n/a (keine Rollenstufen) |
  | `GET/PATCH/DELETE /v1/admin/users*` (Phase 3a "Admin-Fundament", 2026-12-17) | Stufe 2.4: `require_admin` liest die Rolle ausschliesslich aus der DB-Zeile, nie aus dem JWT-`role`-Claim — ein gefälschter `role=admin`-Claim auf einer echten Nicht-Admin-Session bleibt 403 (rot/grün verifiziert) | `PATCH`/`DELETE` sind immer CORS-preflighted — die bestehende `CORS_ORIGINS`-Allowlist UND `SameSite=Lax` des Session-Cookies greifen hier **zusammen als CSRF-Schutz**, explizit benannt statt stillschweigend "erledigt": kein dedizierter CSRF-Token, bewusste Lücke wie der Rest von Stufe 2 | Stufe 5 (Audit-Log, wer wann welchen Nutzer gesperrt/gelöscht hat) — **geschlossen, Phase 3c, 2026-12-17**: `admin_action_log` (voller `ip`, atomar in derselben Transaktion wie `set_locked`/`soft_delete_user` selbst geschrieben, inkl. Rollback-Test), sichtbar über `GET /v1/admin/audit-log` | `AdminUserResponse` zeigt nie `email_hash_at_deletion`; die Liste zeigt aber jedem Admin alle Nutzer-E-Mails — akzeptiert, "Admin" ist bereits die höchste interne Vertrauensstufe | Stufe 3 — **akzeptiertes Risiko, noch offen**, derselbe wie jeder andere authentifizierte Endpoint | Kategorischer statt zählender Admin-Schutz (`role=="admin"` kann weder gesperrt noch entsperrt noch gelöscht werden, 409); dieselbe 409-Sperre separat auch für bereits gelöschte Zeilen (kein Halb-Reaktivieren über Sperren/Entsperren); `require_admin` als Router-`dependencies=[...]`, nicht pro Route, verhindert einen vergessenen Einzel-Check |
  | `POST /v1/auth/mfa/*`, `POST /v1/auth/mfa/verify` (Phase 3b "MFA/TOTP", 2026-12-17) | `pending_token` ist ein kurzlebiges (5 Min.), zweckgebundenes JWT (`purpose: "mfa_pending"`), kein Ersatz-Session-Token — `/mfa/verify` lädt den User frisch aus der DB (erneuter `is_locked`/`totp_enabled`-Check), vertraut dem Claim nie blind; `/enroll/*`, `/disable`, `/backup-codes/regenerate` liegen hinter `require_admin` (2.4) | Enrollment/Disable verlangen zusätzlich das aktuelle Passwort (defense in depth neben dem TOTP-Code selbst); `totp_pending_secret`/`totp_secret` strukturell getrennt — ein Re-Enrollment-Call kann die aktive Secret nie berühren (409 statt stillem Überschreiben) | Enrollment/Disable/Regenerate sind seltene, eingeloggte Admin-Aktionen — Audit-Log dafür bleibt **akzeptiertes Risiko, noch offen**: `admin_action_log` (Phase 3c) deckt nur `set_locked`/`soft_delete_user` ab, nicht MFA-Verwaltung | Backup-Codes werden dem Admin nur EINMALIG bei Erzeugung zurückgegeben (API hält nur den Hash); `UserResponse.mfa_enabled` verrät den MFA-Status nur dem eingeloggten Account selbst, nie einem Dritten | Gemeinsamer atomarer Lockout (5 Fehlversuche/5 Min.) über `/enroll/verify`, `/disable`, `/backup-codes/regenerate` UND `/mfa/verify` hinweg — ein Endpoint-Wechsel umgeht die Sperre nicht | `require_admin` auf `/enroll/*`/`/disable`/`/backup-codes/regenerate` verhindert, dass ein Nicht-Admin fremde MFA verwaltet; erfolgreiches Enrollment widerruft alle anderen Sessions des Users (verhindert Rechte-Erhalt einer vor der Einrichtung gekaperten Session) |
  | `GET /v1/admin/search-log`, `GET /v1/admin/audit-log`, `GET /v1/admin/users/{id}/sessions` (Phase 3c "Search-Log/Aktivitätshistorie/Admin-Aktions-Log", 2026-12-17) | Stufe 2.4: `require_admin` wie bei `/v1/admin/users*` oben, Rolle ausschliesslich aus der DB-Zeile | n/a (alle drei sind reine `GET`-Lesezugriffe, keine Schreiboperation) | Diese Endpoints SIND das Audit-Log für `/v1/search`, Session-Historie und Admin-Aktionen — kein eigener Rückstand mehr an dieser Stelle | `search-log`/`audit-log` sind paginiert (`limit`≤500) statt alles auf einmal auszuliefern; `.../sessions` deckelt die Aktivitäts-Historie pro Session serverseitig auf die letzten `MAX_ACTIVITY_PER_SESSION=20` Einträge (siehe 5.3-Gate-G0-Notiz zur Skalierungsgrenze) statt potenziell zehntausende Zeitstempel über die API auszuliefern | Stufe 3 — **akzeptiertes Risiko, noch offen**, derselbe wie jeder andere authentifizierte Endpoint; Pagination begrenzt zumindest die Antwortgrösse pro Request | `require_admin` als Router-`dependencies=[...]` verhindert einen vergessenen Einzel-Check, wie bei `/v1/admin/users*` oben |
  | `GET /v1/admin/dashboard`, `POST /v1/admin/import/trigger` (Phase 3d "Admin-Dashboard/Import-Trigger", 2026-12-17) | Stufe 2.4: `require_admin` wie bei allen anderen `/v1/admin/*`-Endpoints, Rolle ausschliesslich aus der DB-Zeile | `dashboard` ist reiner Lesezugriff (eine statische Abfrage mit vier skalaren Sub-Selects — nicht vier separate Round-Trips — + ein Read des letzten Builds, alle in EINER Connection gegen die Preis-DB — `db.with_conn`'s Konvention, nicht zwei separate Connections für einen logisch einzelnen Request —, plus ein Read gegen `auth_db` für den letzten manuellen Trigger); `import/trigger` lässt den Client keinerlei Payload wählen — `ref: "master"` und die Workflow-Datei (`ingest.yml`) sind serverseitig fest verdrahtet, nicht aus dem Request übernommen. **CSRF-Sonderfall:** anders als `PATCH`/`DELETE` bei `/v1/admin/users*` (immer preflighted) wäre ein body-loser `POST` NICHT preflighted — das Frontend sendet deshalb bewusst einen (inhaltlich leeren) `{}`-Body über eine eigene, mit Kommentar versehene Konstante (`_FORCE_PREFLIGHT_BODY`, nicht ein anonymes `{}` an der Call-Site — macht die Absicht gegen ein künftiges "Aufräumen" robuster), einzig damit Axios `Content-Type: application/json` setzt (keine CORS-"simple" Content-Type), was den Browser zum Preflight zwingt; ohne das wäre dieser Endpoint der einzige `/v1/admin/*`-Schreibzugriff, der sich ausschliesslich auf `SameSite=Lax` verlassen würde. **Bekannte Lücke (noch nicht gefixt, 2026-12-21 bei der Phase-4a-Copilot-Review entdeckt):** der Trick wirkt nur auf unseren EIGENEN Code — der Server prüft nie, ob der Request tatsächlich `Content-Type: application/json` trägt, geschweige denn `_FORCE_PREFLIGHT_BODY`s Inhalt. Eine gefälschte Anfrage (eigenes Skript einer fremden, aber SAME-SITE Origin) muss diesen Header gar nicht setzen und bliebe CORS-"simple" — exakt dieselbe Lücke, die `upload-file` hatte und die dort jetzt per server-seitiger Pflicht geschlossen ist (s. Phase-4a-Zeile unten); hier noch offen, bewusst nicht in diesem PR mitgefixt (Scope-Grenze) | `import_triggers(user_id, triggered_at, outcome)` protokolliert jeden RESERVIERTEN Trigger-Versuch, sichtbar im Dashboard selbst ("zuletzt ausgelöst von X am Y") — inkl. seines `outcome`s (`"dispatched"` nur bei bestätigter GitHub-Annahme, sonst `"ambiguous"`/`NULL`, im Dashboard als eigener Hinweis angezeigt, damit ein unbestätigter Versuch nie wie ein bestätigter aussieht). Bei einer DEFINITIVEN GitHub-Ablehnung (4xx — Token ungültig/falsch skopiert — GitHub antwortet, nichts wurde dispatcht) wird die Reservierung wieder freigegeben (`auth_db.release_import_trigger_cooldown`) und der Statuscode geloggt, damit ein kaputtes Token diagnostizierbar bleibt, statt den Admin für nichts die vollen 10 Minuten warten zu lassen; bei einem AMBIGEN Fehler (5xx von GitHub ODER ein Transport-Fehler/Timeout/Verbindungsabbruch — in beiden Fällen unklar, ob GitHub den Dispatch bereits angenommen hat) bleibt die Reservierung bewusst bestehen (`outcome="ambiguous"`), um einen Doppel-Dispatch durch sofortiges Retry auszuschliessen — ein 5xx wird dabei bewusst NICHT wie ein 4xx behandelt, da es die Annahme durch GitHub nicht ausschliesst. Das Freigeben/Markieren selbst läuft best-effort (`_finalize_trigger_best_effort`): scheitert es (z. B. die Auth-DB kurz kontendiert), wird das geloggt, aber NICHT als 503 an den Admin durchgereicht — der eigentlich beabsichtigte 502 (GitHub-Fehler) bleibt die Antwort, statt von einem Buchführungs-Fehler verdeckt zu werden (rot/grün verifiziert). **Bewusst kein eigener `admin_action_log`-Eintrag** wie bei `set_locked`/`soft_delete_user` — anderer Zweck (Ops-Aktion gegen die Ingest-Pipeline, nicht gegen einen Nutzer-Account), `import_triggers` beantwortet "wer, wann, mit welchem Ausgang" bereits vollständig für diesen einen Zweck | Dashboard-Zahlen sind aggregierte `COUNT(*)`-Werte, nie Rohdaten (D1 Zero-Tolerance bleibt gewahrt); `last_build` zeigt nur Build-Metadaten (id/Zeitstempel/Status), nie Dateipfade — die beiden Zeitstempel sind dabei `data/build_db.py`s naive, lokale `datetime.now().isoformat()`-Werte (keine UTC-Normalisierung, anders als jeder sonstige Zeitstempel in diesem Dokument), das Frontend zeigt sie deshalb als reinen Text statt sie fälschlich als UTC umzuformatieren; `INGEST_TRIGGER_TOKEN` wird nie an den Client zurückgegeben, auch nicht im Fehlerfall (500 nennt nur den fehlenden Env-Var-NAMEN) | 10-Minuten-Cooldown (`IMPORT_TRIGGER_COOLDOWN_SECONDS`, atomar via `BEGIN IMMEDIATE`) verhindert Doppelklick-/Wiederholungs-Spam gegen die GitHub-Actions-API und damit gegen CI-Minuten UND die Scraping-Ziele selbst; Stufe 3 (allgemeines Rate-Limiting) bleibt sonst **akzeptiertes Risiko, noch offen**, wie bei jedem anderen authentifizierten Endpoint | **Der eigentliche Grund, warum diese Phase bewusst NACH 3b (MFA) kommt**: `import/trigger` prüft zusätzlich zu `require_admin` explizit `current_user["totp_enabled"]` (403 sonst) — MFA ist in 3b opt-in, nicht automatisch für jeden Admin aktiv, dieser Check macht die ursprüngliche Sequenzierungs-Begründung ("ein echter GitHub-Token mit `Actions: write`-Scope sitzt hinter diesem Endpoint") tatsächlich wahr, nicht nur dokumentiert |
  | `POST /v1/admin/catalog-scans/{fetch,upload-file,upload}`, `GET /`, `GET/DELETE/PATCH /{scan_id}*` (Phase 4a "Katalog-Scanner", 2026-12-21) | Stufe 2.4: `require_admin` wie bei allen anderen `/v1/admin/*`-Endpoints, Rolle ausschliesslich aus der DB-Zeile | Isolation (`WHERE id=? AND user_id=?` bzw. ein Join gegen `catalog_scans.user_id` für `catalog_scan_lots`, da diese Tabelle selbst keine `user_id`-Spalte trägt) ist die zentrale Gegenmassnahme — fremder `scan_id`/`lot_id` → 404, nie 403 (kein Oracle); rot/grün verifiziert für ZWEI unabhängige Code-Pfade (`get_catalog_scan`s eigene Klausel UND `get_catalog_scan_lot`s eigener Join, nicht nur einer der beiden, s. `test_catalog_scan.py::test_other_users_scan_is_404_not_403`); PATCH `confirm`/`rematch` verifiziert einen clientseitig genannten `stable_key` LIVE gegen die aktuelle `wines`-Tabelle (`wine_match.resolve_stable_key`), akzeptiert nie einen `wine_id` (Elevation-of-Privilege-Spalte); **CSRF, gefixt (2026-12-21, Copilot-Review auf PR #211-213; erster Fix-Versuch nur clientseitig war wirkungslos, per `/code-review high` auf DIESEM Fix-PR selbst erkannt und korrigiert — ein Header, den nur `api.js` setzt, schützt nichts, eine gefälschte Anfrage läuft nie durch unseren eigenen Code):** `upload-file` bleibt `multipart/form-data` (einer der drei CORS-"simple" Content-Types, ändern nicht möglich wegen `UploadFile`). `catalog_scan.py`s `upload_catalog_file` verlangt jetzt SERVERSEITIG den `X-Requested-With`-Header, 400 bei Fehlen/falschem Wert — das macht die Anfrage zugleich CORS non-simple, erzwingt also einen Browser-Preflight; ein cross-site `<form>` kann gar keinen eigenen Header setzen (also schon durch die serverseitige Pflicht blockiert), ein cross-origin `fetch()`, das den Header absichtlich mitschickt, löst den Preflight aus, den die CORS-Allowlist (`main.py`) für eine fremde Origin verweigert — inklusive einer SAME-SITE-aber-fremden Origin, gegen die `SameSite=Lax` allein nicht schützt. (`triggerImport()`s `_FORCE_PREFLIGHT_BODY`-Trick, Phase-3d-Zeile oben, verfolgt dieselbe Idee, ist aber NICHT serverseitig durchgesetzt — bekannte offene Lücke, dort markiert, bewusst nicht Teil dieses Fixes.) `upload` (CSV) erzwingt jetzt serverseitig `Content-Type: text/csv` (`csv_upload.read_csv_rows`, 415 sonst) — vorher war das nur eine Dokumentations-Annahme, ein `<form enctype="text/plain">` (CORS-simple, kein Preflight) hätte sie umgangen, ohne dass der Server das bemerkt hätte. Ausserhalb beider Pfade: `main.py` registriert jetzt Starlettes eigene `RequestBodyLimitMiddleware` (30 MiB, registriert VOR `CORSMiddleware`, landet also innerhalb von dessen Wrapper, aber ausserhalb von Routing/Dependency-Resolution) — verhindert, dass ein UNAUTHENTIFIZIERTER Client FastAPIs Multipart-Parsing (läuft vor `require_admin`, rot/grün in `test_main_middleware.py` verifiziert: ohne die Middleware liefert ein übergrosser `upload-file`-POST ohne Cookie einen 400 vom Multipart-Parser, nie den erwarteten 401) mit einem übergrossen Body belastet | `catalog_scans`/`catalog_scan_lots` sind selbst kein Audit-Log-Ziel (Admin bearbeitet nur seine eigenen Scans, kein fremder Nutzer-Account betroffen) — **akzeptiertes Risiko, bewusst kein eigener `admin_action_log`-Eintrag**, anderer Zweck als `set_locked`/`soft_delete_user` | Scoring (`api/catalog_scoring.py`) ist ein reines Lesefeature gegen die Preis-DB (`db.py` bleibt `mode=ro`), schreibt nie dorthin; Fuzzy-Match-Risiko (`wine_match.suggest_wines`) als **explizit dokumentiertes, akzeptiertes Restrisiko** — Gegenmassnahme ist, dass NICHTS automatisch `matched` wird, jede Zeile im Ranking ist menschlich bestätigt (auch ein Score von 100 bleibt nur Vorschlag); ein falsch eingetragener `premium_rate` ist ein dokumentiertes Dateneingabe-Risiko (kein Sicherheitsproblem, verzerrt aber das ganze Ranking einer Session); **gefixt (2026-12-21, Copilot-Review):** ein Mischlos (`mixed_lot`, mehrere Weine unter einer Lot-Nummer) konnte per manueller Suche gegen einen beliebigen `stable_key` bestätigt werden und wurde dann trotzdem normal bewertet, obwohl Menge/Schätzung mehrere Weine bündeln — `catalog_scoring.score_lot` prüft `mixed_lot` jetzt unabhängig von JEDEM anderen Flag und verweigert den Score (`FLAG_MIXED_LOT`); ein `estimate_high <= 0`/nicht-endlicher Wert (erreichbar über den CSV-Pfads `float()`) hätte sich sonst zu einem falschen 100%-"Schnäppchen"-Score verrechnet — jetzt ebenfalls als `ESTIMATE_UNAVAILABLE` geflaggt, zusätzlich zur schon bestehenden `estimate_high is None`-Prüfung; der CSV-Pfad validiert `estimate_low`/`estimate_high` ausserdem auf endlich/nicht-negativ/aufsteigend sortiert, BEVOR die Zeile überhaupt gespeichert wird | CSV-Pfad: `csv_upload.py`s bestehender `MAX_BODY_BYTES`(5 MiB)/`MAX_ROWS`(5000)-Cap; Datei-Upload-Pfad: eigener `MAX_FILE_BYTES`-Cap (25 MiB, `catalog_scan.py`), vor dem teuren PDF-Parsing geprüft; Live-Fetch-Pfad (`fetch_open_lots`) hat einen `_MAX_PAGES`-Deckel (502 statt stiller Teil-Katalog bei Überschreitung); alle drei Ingestion-Endpunkte laufen über `run_in_threadpool` (ein echter Katalog-Scan kann >60s dauern, siehe `catalog_scan.py`s eigenes Modul-Docstring) — Stufe 3 (allgemeines Rate-Limiting) bleibt sonst **akzeptiertes Risiko, noch offen**, wie bei jedem anderen authentifizierten Endpoint | `require_admin` als Router-`dependencies=[...]` wie bei allen anderen `/v1/admin/*`-Gruppen, verhindert einen vergessenen Einzel-Check; die Preis-DB selbst bleibt unverändert `mode=ro` — dieses Feature kann strukturell nichts in `wine_auction_prices.sqlite` schreiben, egal welche Rolle anfragt |

  Zusammenfassung: Stufe 2 (Identität) ist mit dieser Phase vollständig
  durch eine Massnahme abgedeckt, keine Zelle offen gelassen. Stufe
  3/4/5 bleiben wie schon vor dieser Phase explizit **akzeptiertes
  Risiko, nicht vergessen** — eigene, spätere Phasen (siehe Fortschritts-
  Tabelle oben), kein Blocker für Stufe 2 selbst.

**Gate G0:** D1–D5 vom Nutzer entschieden, 0.1–0.3 abgeschlossen. **Kein
Code vor Gate G0** (anders als im Preis-Prognose-Plan ist hier die
Entscheidungslage selbst der Blocker, nicht die Datenqualität).
**Für Stufe 2 (Identität) ist Gate G0 damit erfüllt (2026-12-15): 0.1 und
0.3 oben abgeschlossen, D1–D3 bereits seit 2026-11-13 entschieden.**
Stufe 1.2 (WAF) und alles Deployment-Spezifische bleiben weiterhin auf
D4 blockiert; Stufe 3/4/5 sind eigene, noch nicht begonnene Phasen.

### Stufe 1 – Netzwerk/Edge (vor jeder Auth)

**1.1 TLS-only + Origin-Isolation** (S, Code+operativ)
- HTTPS erzwingen (HSTS), Origin (FastAPI-Prozess/DB) nicht direkt aus
  dem Internet erreichbar — nur über Edge/CDN/Reverse-Proxy.
- AC: `curl` direkt gegen Origin-IP/Port von aussen schlägt fehl
  (Firewall/Security-Group), nur die Edge-Domain ist erreichbar.

**1.2 WAF/Bot-Management vor dem Origin** (M, Code+operativ, Vendor
laut D4)
- Managed Bot-Erkennung vor jedem Request an die API.
- AC: ein bekannter Headless-Browser-Fingerprint (Playwright-Default)
  wird im Test-Setup erkannt/geloggt (Nachweis im WAF-Log) — Blocken
  selbst ist Stufe 3's Aufgabe, hier nur Sichtbarkeit.

**1.3 Secrets-Hygiene** (S, Code)
- `priceservice`s `postgres/postgres`-Default entfernen (falls der
  Dienst je ans Netz geht), DB-Credentials nie im Repo, Secret-Scanner
  (z. B. gitleaks) als CI-Schritt.
- AC: CI-Secret-Scan grün; `git log -p` zeigt keine Klartext-
  Credentials in der Historie (vorhandene Historie prüfen, nicht nur
  künftige Commits).

### Stufe 2 – Identität & Tarife

**Terminologie-Hinweis (gilt für Stufe 2–5 unten):** "Key" steht ab hier
durchgängig für die INTERNE Identität — Nutzerkonto-/Session-ID für
registriert/paid, eine anonymisierte Session- oder Device-Kennung für
anonym. Es gibt laut D3 KEINE extern an Dritte ausgegebenen API-Keys;
wer das implementiert, baut Infrastruktur für ein Produkt, das es laut
D3 nicht gibt.

**2.1 Identitäts-Modell** (M, Code, laut D2/D3)
- **D3 entschieden (kein öffentliches API-Produkt):** Identität ist die
  Login-Session der eigenen Nutzer im eigenen Frontend, nicht ein an
  Dritte ausgegebener API-Key — **JWT/Session-Cookie statt opaker
  API-Keys** (die Alternative aus der ursprünglichen Fassung dieses
  Schritts entfällt damit). anonym / registriert / paid (+ intern)
  bleiben die drei(+1) Stufen, nur die Trägerform ändert sich.
- AC: jeder Request ohne gültige Session bekommt die anonyme Stufe —
  nie implizit eine höhere.

**2.2 Session-Rotation/-Revocation** (M, Code)
- Logout invalidiert die Session serverseitig (nicht nur Client-Cookie
  löschen); Pflicht-Ablaufdatum/Refresh-Flow. Kein Self-Service-
  API-Key-Issuing nötig (D3) — Registrierung/Login genügt als
  Identitäts-Grundlage.
- AC: eine invalidierte Session wird binnen der Cache-TTL (konkreter
  Wert im Review festzulegen, nicht "schnell") abgelehnt — Test mit
  Zeitsprung/Mock, nicht Warten in Echtzeit.

**2.3 Tarif-Quoten konfigurierbar** (S, Code)
- Datenmodell für Quoten (Requests/Tag, Unique-Wines/Tag — siehe 4.5),
  nicht hartkodiert im Code.
- AC: Quote änderbar ohne Deploy; Test deckt den Grenzfall (exakt am
  Limit, 1 drüber).

**2.4 Admin-Rollen-Durchsetzung** (M, Code, Phase 3a "Admin-Fundament",
umgesetzt 2026-12-17)
- `require_admin` (api/auth.py) liest die Rolle ausschliesslich aus der
  DB-Zeile, die `get_current_user` ohnehin schon auflöst — nie aus dem
  `role`-Claim des JWT selbst (der ist signiert, aber attacker-visible
  Payload, keine zweite unabhängige Prüfung). Ein gefälschter
  `role=admin`-Claim auf einer echten, nicht-admin Session bleibt 403
  (Regressionstest + Rot/Grün-Check, siehe §7).
- **Admin-Schutz kategorisch, nicht zählend:** `role == "admin"` kann
  über `/v1/admin/*` grundsätzlich weder gesperrt noch gelöscht werden
  (409), unabhängig von einer "letzter Admin"-Zählung. Heute gibt es nur
  einen Weg, Admin zu werden (der erste registrierte Nutzer,
  `auth_db.create_user`) und keinen Promotion-Endpoint — eine
  "nicht der letzte Admin"-Zählung würde also immer auf genau 1 landen,
  die Verzweigung dafür wäre nie erreichbarer Code. Diese einfachere
  Regel ist eine bewusste Konsequenz aus dem fehlenden
  Promotion-Endpoint, kein Versehen — ein künftiges Promotion-Feature
  muss diese Stelle bewusst überarbeiten, statt sich auf eine nie
  getestete Zähl-Logik zu verlassen.
- **Soft-Delete ist keine Anonymisierung, keine Anti-Abuse-Massnahme:**
  `auth_db.soft_delete_user` überschreibt die E-Mail mit einem
  nicht-registrierbaren Platzhalter (`deleted-user-{id}@invalid`) und
  speichert zusätzlich einen SHA-256-Hash der Original-E-Mail
  (`email_hash_at_deletion`, nie über `AdminUserResponse` exponiert) —
  **unsalted**, also für jeden mit DB-Zugriff per Brute-Force umkehrbar
  (E-Mail-Adressen haben wenig Entropie). Bewusst "pseudonymisiert"
  genannt, nicht "anonymisiert". Zweck: ein hypothetischer künftiger
  Rechtsnachweis ("welche E-Mail hat ToS-Version X akzeptiert"), keine
  Datenschutz-Garantie. Die freigewordene Original-E-Mail ist sofort
  wieder registrierbar — Soft-Delete ist "Nutzer möchte sein Konto
  loswerden", nicht Sperren (`set_locked` bleibt das Anti-Abuse-Werkzeug).
- **Eingeloggt vs. online, bewusst getrennt:** `has_active_session`
  (nicht-widerrufene, nicht-abgelaufene Session, bis zu 7 Tage wahr) und
  `is_online` (`last_seen_at` innerhalb der letzten 5 Minuten,
  `ONLINE_WINDOW_SECONDS`) sind zwei unabhängige Signale in
  `AdminUserResponse`, kein einzelnes "online"-Flag. Online-Status ist
  **kein** Stufe-5-Audit-Log (keine Historie mehrerer Zeitpunkte, nur der
  aktuelle Status) — reines Admin-Komfortfeature. Eine echte
  Aktivitäts-Historie ("wer **wann** online war") gehört auf die
  Roadmap von Phase 3c, zusammen mit dem Search-Log (beides faktisch ein
  Audit-/Aktivitäts-Log, Stufe 5).
- AC: `require_admin` ohne Cookie → 401; mit gültiger Nicht-Admin-Session
  → 403; mit gefälschtem Admin-Claim auf echter Nicht-Admin-Session → 403
  (rot/grün verifiziert). Zwei unabhängig getestete 409-Fälle:
  (a) Ziel ist `role=="admin"` — kategorischer Schutz, getestet für
  Sperren, Entsperren UND Löschen, je einzeln (nicht nur "in beide
  Richtungen", da ein Löschversuch auf einem Admin-Account ohnehin nur
  einmal möglich wäre); (b) Ziel ist bereits `is_deleted=1` — getestet
  für Sperren, Entsperren UND einen zweiten Löschversuch: ein Sperren/
  Entsperren-Versuch auf einer bereits gelöschten Zeile darf sie nicht
  halb reaktivieren (es gibt keine "Wiederherstellen"-Funktion; eine
  gelöschte Zeile bleibt dauerhaft gelöscht). `PRAGMA table_info`-basierte
  Schema-Migration für
  ein bestehendes Phase-2-`app_auth.sqlite` (ohne die drei neuen Spalten)
  ist Thread-race-safe (Doppel-Check-Locking, rot/grün verifiziert).
  `touch_last_seen` ist tatsächlich in `get_current_user` verdrahtet, nicht
  nur isoliert getestet (rot/grün verifiziert: Aufruf entfernt → Test
  schlägt fehl). `set_locked` und `soft_delete_user` sind atomar: schlägt
  der Session-Revoke fehl, wird auch das vorangegangene `is_locked`/
  `is_deleted`-Update zurückgerollt, nicht halb angewendet (für beide
  Funktionen rot/grün verifiziert, indem das `BEGIN IMMEDIATE`/`COMMIT`/
  `ROLLBACK` testweise entfernt wurde).

**2.5 MFA/TOTP für Admin-Accounts** (M, Code, Phase 3b "MFA/TOTP",
umgesetzt 2026-12-17)
- Opt-in (nicht automatisch für jeden Admin-Account aktiv), pro Nutzer
  über `POST /v1/auth/mfa/enroll/start` (verlangt aktuelles Passwort,
  409 falls bereits aktiv) + `/enroll/verify` (TOTP-Code gegen eine
  separate `totp_pending_secret`-Spalte, nie die aktive `totp_secret`
  selbst) eingerichtet — ein Re-Enrollment-Versuch bei bereits aktivem
  MFA kann die aktive Secret deshalb strukturell nie überschreiben, nur
  über `/disable` zuvor deaktivieren. Erfolgreiches Enrollment widerruft
  alle anderen Sessions des Nutzers (`revoke_other_sessions`) — eine vor
  der Einrichtung bereits gekaperte Session behält sonst bis zu 7 Tage
  (`SESSION_TTL_SECONDS`) volle Admin-Rechte, auch nachdem MFA aktiviert
  wurde.
- **`pending_token`-Ausnahme von "Session-Zeile ist Quelle der
  Wahrheit"** (2.2 oben): `login()` erzeugt für einen MFA-Account statt
  einer Session ein kurzlebiges (5 Minuten), zweckgebundenes JWT
  (`purpose: "mfa_pending"`), das `POST /v1/auth/mfa/verify` gegen den
  zweiten Faktor einlöst, bevor überhaupt eine Session entsteht. Bewusst
  eng gefasst: trägt keine Rolle/Rechte, nur "Login für diese `user_id`
  fortsetzen, wenn der TOTP-Code auch stimmt" — kein Bruch des
  Grundsatzes, da vor erfolgreicher MFA-Prüfung strukturell noch keine
  Session existiert, die sie umgehen könnte.
- **Login-Verify lebt bewusst in `api/auth.py`, nicht im
  `api/mfa.py`-Router:** Letzterer trägt
  `dependencies=[Depends(require_admin)]` auf Router-Ebene (verwaltet
  die EIGENE MFA eines bereits eingeloggten Admins) — `/mfa/verify` muss
  dagegen öffentlich erreichbar sein wie `login()` selbst, sonst würde
  `require_admin` jeden zweiten Login-Schritt mit 403 abweisen, bevor er
  geprüft wird.
- **Gemeinsamer, atomarer Lockout** (`attempt_totp_verification`, EINE
  `BEGIN IMMEDIATE`-Transaktion um Lockout-Check, Code-Prüfung UND
  Zähler-Update herum): 5 Fehlversuche sperren 5 Minuten, geteilt über
  ALLE codeprüfenden Endpoints (`/enroll/verify`, `/disable`,
  `/backup-codes/regenerate`, `/mfa/verify`) — ein Fehlversuch auf einem
  Endpoint sperrt auch die anderen, ein Wechsel des Endpoints umgeht die
  Sperre nicht. **Advisor-Fund, behoben:** eine frühere Fassung prüfte
  den Lockout-Status NUR, bevor die Prüfung begann, und schrieb das
  Ergebnis erst danach, in zwei getrennten Transaktionen — ein Schwall
  paralleler Anfragen konnte dadurch alle den (noch nicht aktualisierten)
  Lockout-Check passieren, bevor auch nur eine von ihnen einen
  Fehlversuch verbuchte, was effektiv deutlich mehr als 5 Versuche pro
  Sperrfenster erlaubte (rot/grün verifiziert über parallele Threads,
  siehe §7). Eine abgelaufene Sperre setzt den Zähler zusätzlich zurück,
  statt sofort wieder bei Schwelle zu sperren. Unterschiedliche
  HTTP-Status je Ausgang (wichtig für die UI, siehe STRIDE-Zeile unten):
  422 für einen falschen Code, 429 für "gesperrt" — beide getrennt von
  401/403 (tote Session), damit das Frontend "falscher Code"/"gesperrt"/
  "ausgeloggt" auseinanderhalten kann. `/mfa/verify` (Login, noch keine
  Session) bleibt bewusst bei einem einzigen undifferenzierten 401 für
  "falscher Code" UND "gesperrt" — ein unauthentifizierter Aufrufer soll
  aus der Antwort nicht lernen, ob das Konto gerade gesperrt ist.
- **Anti-Replay** (`record_totp_step_if_new`, aufgerufen innerhalb der
  gleichen Transaktion wie oben): `pyotp`s eigenes `valid_window=1`
  akzeptiert einen Code über sein 30-Sekunden-Fenster hinweg mehrfach —
  zusätzlich wird der tatsächliche Zeitschritt gegen `totp_last_used_step`
  geprüft, ein bereits verwendeter oder älterer Schritt wird abgelehnt,
  unabhängig vom `valid_window`. **Advisor-Fund, behoben:** eine frühere
  Fassung verglich den Code zwar über alle drei Offsets (-1/0/+1), schrieb
  beim Akzeptieren aber immer den aktuellen Zeitschritt fest statt des
  TATSÄCHLICH GETROFFENEN — ein an Offset -1 akzeptierter Code liess sich
  dadurch einen Schritt später erneut einreichen (rot/grün verifiziert).
  `complete_totp_enrollment` setzt `totp_last_used_step` aus demselben
  Grund bewusst NICHT mehr zurück: die Pending-Secret wird zur aktiven
  Secret, der zum Verifizieren der Einrichtung benutzte Schritt muss
  deshalb auch für die aktive Secret gesperrt bleiben, sonst liesse sich
  derselbe (noch innerhalb von `pyotp`s Toleranzfenster gültige) Code
  unmittelbar danach beim Login erneut einlösen.
- **Backup-Codes** (`mfa_backup_codes`, SHA-256-Hash wie
  `email_hash_at_deletion` — kein Passwort, kein Grund für den teuren
  bcrypt-Faktor): 10 einmalige Codes bei Enrollment/Regenerierung,
  atomar verbraucht (`UPDATE ... WHERE used_at IS NULL` +
  `rowcount == 1`-Check) — verhindert ein TOCTOU-Double-Spend, falls
  zwei Requests denselben Code gleichzeitig einlösen.
- **Bekannte, akzeptierte Lücken** (Advisor-Hinweise, bewusst nicht
  behoben):
  - Verlust von Gerät UND Backup-Codes hat keine Selbstbedienungs-
    Wiederherstellung (keine E-Mail-Infrastruktur vorhanden) —
    akzeptiert, da heute genau 1 Admin-Account existiert; eine künftige
    Mehr-Admin-Situation muss diese Lücke vor Rollout erneut bewerten.
  - Der gemeinsame Lockout (5 Fehlversuche/5 Min.) wertet absichtlich
    jeden falschen Code, auch von einer legitimen Person mit korrektem
    Passwort, als Fehlversuch — wer das Passwort kennt, kann den Admin
    damit für 5 Minuten aus dem Login aussperren (DoS gegen den
    eigentlichen Nutzer, nicht gegen die Codes selbst). Akzeptiert: die
    Alternative (Lockout nur bei falschem Code, nie bei falschem
    Passwort) würde die Brute-Force-Bremse selbst aufweichen; bei
    heute 1 Admin-Account ist das Risiko eines Mitwissers des Passworts
    ohnehin gleichbedeutend mit vollständiger Kompromittierung.
  - `totp_secret`/`totp_pending_secret` liegen als Klartext in der
    Auth-DB (nicht gehasht, da ein TOTP-Secret anders als ein Passwort
    oder ein Backup-Code bei JEDER Verifikation erneut gebraucht wird,
    nicht nur verglichen werden kann) — wer Lesezugriff auf die
    Datenbankdatei hat, kann jeden zukünftigen Code generieren. Gleiches
    Vertrauensniveau wie der Rest der Auth-DB (Session-Secrets,
    `JWT_SECRET`); eine Verschlüsselung at-rest ist eine eigene,
    deployment-weite Massnahme (Stufe 1/Hosting), kein MFA-spezifischer
    Nachholbedarf.
- AC: Login mit aktivem TOTP liefert nie eine Session ohne zweiten
  Faktor (rot/grün verifiziert); Lockout nach 5 Fehlversuchen, geteilt
  über alle vier Endpoints; derselbe TOTP-Code kann nicht zweimal
  eingelöst werden; ein Backup-Code funktioniert nur einmal;
  Re-Enrollment bei bereits aktivem MFA liefert 409, die aktive
  `totp_secret` bleibt unverändert; nach erfolgreichem Enrollment sind
  alle anderen Sessions des Users revoked; Accounts ohne MFA
  unverändert funktionsfähig (bestehende `test_auth.py`-Fälle bleiben
  grün).

### Stufe 3 – Rate-Limiting & Abuse-Erkennung

**3.1 Token-Bucket pro Key UND pro IP** ✅ umgesetzt 2026-12-23 (M, Code)
- Doppelte Begrenzung: ein Key hinter wechselnden IPs UND eine IP mit
  mehreren Keys müssen beide greifen.
- AC (erfüllt): Property-Test — der (N+1)-te Request im Fenster ist
  `429`, der N-te nicht, für beide Dimensionen unabhängig geprüft
  (`api/test_ratelimit.py::test_key_dimension_blocks_after_capacity_
  even_with_rotating_ips`/`test_ip_dimension_blocks_even_with_
  rotating_keys`, inkl. eines Tests, dass eine Ablehnung auf EINER
  Dimension die andere nicht mit-drained).
- `api/ratelimit.py`: ein In-Process-Token-Bucket-Dict pro (Gruppe,
  `ip:<ip>`)/(Gruppe, `user:<id>`) — beide müssen Budget haben, sonst
  wird gar nichts konsumiert (kein Request, der ohnehin abgelehnt wird,
  darf die andere Dimension anrühren). `api/routes.py:apply_rate_limit`
  verdrahtet das als eigene FastAPI-Dependency, VOR `apply_tarpit`
  deklariert (Stufe 3.5 bleibt die weiche Vorstufe, dieser Hard-Cutoff
  die harte) — Admin ausgenommen, gleiche Begründung wie beim
  Teergrube-Exempt.
- `client_ip()` ist in diesem Deployment NICHT vom Client fälschbar,
  gegen `deploy/Caddyfile`+`deploy/Dockerfile.api` verifiziert (nicht
  angenommen): Caddy vertraut `CF-Connecting-IP` nur von cloudflared's
  gepinnter Compose-Adresse und überschreibt `X-Forwarded-For` komplett
  mit diesem Wert, bevor es an `api` weitergeht; Uvicorns
  `--forwarded-allow-ips` vertraut wiederum nur Caddys Adresse — ein
  client-gesetzter `X-Forwarded-For` erreicht diesen Code nie.
- Kalibrierung (bewusst NICHT geraten), präzisiert nach Review-Fund
  2026-12-23 (vorher pauschal "kommt nie vor der Teergrube" behauptet,
  was nur für die Dauerrate stimmt): Refill-Raten so gewählt, dass ein
  REALISTISCH GETAKTETER Caller innerhalb der Teergrube's eigenen
  "kostenlos"-Dauerrate (60 Requests/60s kombiniert, `tarpit.py`) nie
  hart abgelehnt wird. Die Burst-Kapazitäten (`SEARCH`=10/`PRICES`=15)
  sind dagegen ABSICHTLICH weit UNTER der Teergrube's eigener
  60er-Burst-Grenze — ein echter gleichzeitiger Burst
  (Ticket 6s 20/70er-Repro) soll genau HIER, vor der Teergrube, hart
  abgefangen werden, nicht erst durch sie durchlaufen. Kombinierte
  Burst-Kapazität beider Gruppen (worst case: eine IP flutet beide
  gleichzeitig) bleibt im bereits als unproblematisch gemessenen
  Bereich (Ticket 6: 20 gleichzeitig → `/v1/stats` 0.35s). **Live gegen das echte `Dockerfile.api`-Image mit
  `docker run --cpus=2`** (identische Methodik wie Ticket 6, nicht die
  14-Kern-Dev-Maschine) verifiziert: 20 gleichzeitige `/search`-Requests
  derselben IP → exakt 10 durch, 10 sofort `429`; Ticket 6's eigener
  70-gleichzeitig-Repro (dort als "echte CPU-Sättigung, ~14s
  Gesamtzeit" offen gelassen) läuft jetzt in ~1.35s Gesamtzeit durch
  (10 angenommen, 60 sofort `429`); `/v1/stats` bleibt währenddessen bei
  0.02s. Kombinierter Worst-Case (volle `/search`+`/prices`-Kapazität
  gleichzeitig, 25 zugelassene Requests) hält `/v1/stats` bei 0.09s.

**3.2 Endpoint-spezifische Limits** ✅ umgesetzt 2026-12-23 (S, Code)
- `/search` (Name→ID-Oracle, §2) enger limitiert als
  `/wines/{id}/prices`.
- AC (erfüllt): Lasttest zeigt, dass `/search` bei niedrigerer Rate
  blockt als `/prices` (`ratelimit.SEARCH.capacity=10` vs.
  `ratelimit.PRICES.capacity=15`, s. 3.1's Live-Lasttest oben, plus
  `api/test_main.py::test_search_blocks_at_a_lower_count_than_prices`
  als Regressions-Guard).
- **Bewusst nicht Teil dieses Fixes**: Mehr-IP-Bursts (rotierende
  Residential-Proxies — eigenes Backlog-Ticket "Fuzzy-IP/Subnetz-
  Tracking") und Brute-Force-Rate-Limiting für `/auth/login`/
  `register` (andere Identitäts-Granularität — E-Mail statt
  eingeloggter User-ID — verdient einen eigenen Review/AC).

**3.3 Sequentieller-Zugriffs-Detektor** (M, Code)
- Erkennt "ID n, n+1, n+2…"-Muster bzw. systematisches Durchlaufen des
  ID-Raums — die eigene Fetcher-Pagination-Logik (§2) ist hier das
  Vorbild für das, wogegen verteidigt wird.
- AC: synthetischer Walk über 50 aufsteigende IDs in < 5 Min. triggert
  ein Flag; dieselbe Anzahl Requests in zufälliger ID-Reihenfolge
  triggert es nicht.

**3.4 Progressive Challenge** (M, Code)
- PoW → CAPTCHA → Block, gestaffelt nach Verdachts-Score statt hartem
  Cutoff.
- AC: definierter Score-Schwellenwert pro Stufe (Review legt die Werte
  fest, nicht geraten); Test deckt alle drei Übergänge.

**3.5 Response-Delay-Throttling** (S, Code)
- Antwortzeit künstlich erhöhen statt hart blocken bei
  Quoten-Überschreitung unterhalb der Challenge-Schwelle (verlangsamt
  Harvesting ohne legitime Gelegenheitsnutzer zu sperren).
- AC: gemessene Latenz steigt nach Quoten-Überschreitung messbar; Test
  mit Zeit-Mock, nicht Echtzeit-Warten.

### Stufe 4 – Daten-Shaping (Kernstück, D1 wird hier technisch wahr)

**4.1 Opake IDs** (S, Code)
- Sequentielle Integer-`wine_id` durch opakes Token/UUID ersetzen —
  **nicht als alleinige Massnahme** (G2): zusätzlich zu, nicht statt
  Rate-Limiting/Shaping.
- AC: Test über 1000 angefragte IDs — keine fortlaufende/ableitbare
  Struktur nachweisbar.

**4.2 Harte Pagination-Caps, tages-kumuliert** (S, Code)
- Cap nicht nur pro Call (`n<=100`), sondern pro Key/Tag über ALLE
  Calls summiert.
- AC: Test, dass das Tages-Cap durch viele kleine Requests nicht
  umgangen werden kann (Summe wird serverseitig gezählt, nicht pro
  Request neu betrachtet).

**4.3 Tarif-abhängige Aggregation** ✅ umgesetzt 2026-12-22 (L, Code,
zentral — hängt an D1/D2)
- **Auslöser:** ein konkreter, namentlich nicht genannter externer
  Bericht (2026-12-22) demonstrierte die Lücke live und exakt: ohne
  Login lieferte `/v1/wines/{id}/prices` 1'573 rohe Einzellos-Punkte
  für EINEN Jahrgang (Lafite Rothschild 1982), `/v1/search`s
  `lot_count` verriet zusätzlich die volle Seriengrösse (51'216 Lose
  für den ganzen Wein) — zusammen liess sich die komplette Historie in
  ~150 gezielten Abfragen abziehen, ganz ohne Account. Kein
  Rate-Limiting griff zum Testzeitpunkt (20 identische Requests in
  Folge, alle 200).
- **Umgesetzt, abweichend vom ursprünglichen Vorschlag oben** (Grund:
  der Bericht mass die reale Lücke, der alte Vorschlag war nur eine
  Schätzung vor jeder Messung): anonym = **Quartals**-Median (nicht
  Monat — gröber, dem Bericht folgend), registriert (jede
  nicht-Admin-Rolle) = Wochen-Median, Admin = roh (Einzellos). Eine
  echte "paid"-Stufe existiert nicht (Billing bewusst zurückgestellt,
  siehe AGENTS.md) — "Admin" steht hier faktisch für "vertrauenswürdig,
  nicht Endkunde" (heute: nur der Betreiber selbst), nicht für
  "zahlender Kunde"; das ist eine bewusste, dokumentierte Abweichung
  vom "paid = tagesgranuliert mit Jitter"-Gedanken oben, keine stille
  Aufweichung von D1 — kein Endkunde bekommt je Einzellose, ohne dass
  das hier erneut entschieden würde.
- Jeder aggregierte Punkt (`AggregatedPricePoint`, `api/schemas.py`)
  trägt nur `period_start`/`period_label`/`median_price`/`low`/`high`/
  `n_obs` — nie ein `lot_date`, nie `provider`/`location`. Live gegen
  die Produktions-DB verifiziert: 1'573 Rohpunkte (Lafite 1982)
  kollabieren für anonyme Anfragen auf 113 Quartalspunkte; alle drei
  Stufen zusätzlich im echten Browser gegen `uvicorn`+`vite` durchgeklickt
  (anonym/registriert/Admin, je eigener Test-Account).
- `api/routes.py:_price_tier`/`_aggregate_prices`, `api/auth.py:
  get_current_user_optional` (anonym = `None`, nie ein 401 — eigene,
  bewusst von `get_current_user` getrennte Dependency, damit ein
  endpoint, der Anonyme absichtlich tiefer bedient, nicht versehentlich
  mit einem Endpoint verwechselt wird, der Login schlicht optional
  behandelt).
- AC (erfüllt): Schema-/Endpoint-Tests pro Tarifstufe
  (`test_prices_tier_*` in `api/test_main.py`) verifizieren je, dass
  `prices`/`aggregated_prices` korrekt exklusiv befüllt sind und kein
  `lot_date`/Provider-Name im Response-Body einer anonymen Anfrage
  vorkommt.
- **Noch offen (nicht Teil dieses Fixes):** 4.1/4.2/4.4 (opake IDs,
  tages-kumulierte Caps, Feld-Redaktion für `/search`/`/wines/top`s
  `lot_count`) und 4.5 bleiben eigene, unbegonnene Schritte — dieser
  Fix schliesst konkret nur die live gemessene `/prices`-Lücke, nicht
  die ganze Stufe 4.

**4.4 Feld-Redaktion** (S, Code)
- `provider`-Name/`location`/exaktes Lot-Datum nicht 1:1 durchreichen —
  ersetzen durch Kategorie/Region/Monat (Granularität wie 4.3).
- AC: Schema-Test wie 4.3, für diese Felder.

**4.5 Unique-Wine-Tagesbudget** (M, Code)
- Zusätzlich zur Request-Rate: Anzahl UNTERSCHIEDLICHER abgefragter
  Weine/Tag pro Key begrenzen — verhindert langsames, Rate-konformes
  Komplett-Harvesting über viele Tage.
- AC: Test mit 1 Request/Minute über 24 h gegen 10 000 verschiedene IDs
  wird trotzdem gestoppt (Zeit-Mock, nicht Echtzeit).

### Stufe 5 – Erkennung & Forensik

**5.1 Canary-Weine** (M, Code+operativ)
- Fiktive, plausible Weine pro Tarif/Key eingestreut; Auftauchen in
  einem fremden Produkt/Dump ist Beweis für ein Leck.
- AC: mind. 1 Canary-Eintrag pro aktivem Key abrufbar, von echten
  Einträgen nicht unterscheidbar (Blind-Test durch einen zweiten
  Reviewer).

**5.2 Statistisches Wasserzeichen** (M, Code)
- Für sich genommen unauffälliges, key-spezifisches Jitter-/
  Rundungsmuster, menschlich nicht erkennbar, aber re-identifizierbar.
- AC: Re-Identifikationstest — aus einem synthetischen "Leck"-Sample
  wird der Quell-Key mit hoher Konfidenz zurückgerechnet.

**5.3 Audit-Log** (S, Code)
- Jeder Request mit Key/IP/Endpoint/Resultgrösse; Aufbewahrungsdauer
  laut Stufe 6.
- AC: ein synthetischer Abuse-Lauf ist im Log nachträglich eindeutig
  rekonstruierbar.

**Gate G0 für Stufe 5 (Phase 3c-Scope) — Scope-Abgrenzung, vor jedem
Code dieser Phase:** Phase 3c ("Search-Log + echte Aktivitätshistorie +
Admin-Aktions-Log") deckt eine bewusst SCHMALERE Teilmenge dieser
Stufe ab, nicht die volle 5.3-Vision oben ("jeder Request mit Key/IP/
Endpoint/Resultgrösse"):
- `search_log`: nur der anonyme `/v1/search`-Endpoint, nicht jeder
  Request jedes Endpoints. `user_id` ist dabei HEUTE immer `NULL`, nicht
  bloss "meist" — `/v1/search` hat keine `require_user`/`get_current_user`-
  Abhängigkeit und kennt deshalb grundsätzlich keine Identität; die
  Spalte existiert, falls der Endpoint künftig optional authentifiziert
  würde, ist aber kein bereits halb genutzter Pfad. Ausserdem: das
  Frontend (`SearchPanel.jsx`) debounced Tastatureingaben (300 ms,
  ab 2 Zeichen) und schickt dabei JEDEN Zwischenstand als eigenen
  Request — `search_log` enthält deshalb auch Präfixe ("Mo", "Mont",
  "Montrose") als separate Zeilen, nicht nur final abgeschickte Suchen.
  Das ist die tatsächliche Form des Traffics, den der Endpoint sieht,
  keine Fehlfunktion des Loggings — aber relevant für die Einschätzung
  "hoher Traffic/geringer Einzelwert pro Zeile", die die maskierte IP
  oben begründet.
- `session_activity`: Mehrpunkt-Historie für "wer war wann online"
  (ergänzt die reinen Session-Zeilen aus Stufe 2.4, die das bei
  7-Tage-Sessions NICHT leisten — eine einzelne Zeile sagt nichts über
  die Tage zwischen Login und letztem Request).
- `admin_action_log`: wer wann welchen Nutzer gesperrt/entsperrt/
  gelöscht hat (die in 2.4's eigener STRIDE-Zeile bereits versprochene,
  bis dahin fehlende Lücke).

Die volle 5.3-Vision (jeder Request, jeder Endpoint, inkl. der
anonymen Preis-Endpoints) bleibt EXPLIZIT künftigen Phasen vorbehalten
— nicht stillschweigend mit erledigt, nur weil "Audit-Log" jetzt
teilweise existiert.

**Retention/IP-Entscheidung** (gilt für alle drei neuen Tabellen
dieser Phase): 90 Tage automatischer Prune (einmal beim API-Start,
kein Cron nötig bei heutigem Traffic). IP-Speicherung unterschiedlich
je Zweck: `search_log` maskiert IMMER das letzte Oktett (IPv4) bzw.
die letzten 80 Bit (IPv6) — der Such-Endpoint ist anonym/massenhaft,
eine volle IP wäre hier unverhältnismässig. `admin_action_log`
speichert dagegen die VOLLE IP — eine eingeloggte, seltene,
bewusste Admin-Aktion, wo Nachvollziehbarkeit (wer hat das wirklich
gemacht) Vorrang vor Minimierung hat. Beides wird hier als
"berechtigtes Interesse" (Art. 6 Abs. 1 lit. f DSGVO-Logik, auch wenn
dieses Projekt nicht EU-ansässig sein muss) für Sicherheits-/
Abuse-Zwecke dokumentiert, ohne eigene ToS-Versionsänderung: keine
neue Datenkategorie wird einem Nutzer gegenüber sichtbar zugeordnet
(IP bei `search_log` ist maskiert UND der Endpoint bleibt anonym;
`admin_action_log` betrifft ausschliesslich das Handeln des Admins
selbst, nicht neue Daten ÜBER einen Nutzer).

**Bewusste Konsequenz aus dem `/code-review high`-Fund vom 2026-12-17
(§7):** `admin_action_log.target_email`/`actor_email` speichern die
E-Mail als Snapshot ZUM ZEITPUNKT DER AKTION, nicht als Live-Referenz —
siehe §7 für die Begründung (ein `LEFT JOIN` gegen die aktuelle
`users`-Tabelle hätte nach einer Löschung rückwirkend jede historische
Zeile zu diesem Nutzer verfälscht). Das bedeutet: löscht ein Admin
einen Nutzer (`soft_delete_user` überschreibt `users.email` mit der
Anonymisierungs-Platzhalteradresse), überlebt die echte, ursprüngliche
E-Mail-Adresse trotzdem im Klartext in `admin_action_log` — für bis zu
den vollen 90 Tagen Retention (s.o.), nicht sofort mitgelöscht. Dies
ist eine bewusste, nicht versehentliche Konsequenz der Nutzer-
Entscheidung "Nachvollziehbarkeit hat Vorrang" (s.o.): wer wann welchen
Account gelöscht hat, muss nachvollziehbar bleiben, auch nachdem die
Anonymisierung selbst gegriffen hat — sonst würde die Löschfunktion
ihr eigenes Audit-Log unterlaufen.

**Bekannte Skalierungsgrenze:** eine durchgehend aktive Session kann
bei `TOUCH_LAST_SEEN_THROTTLE_SECONDS=60` bis zu 1440 `session_activity`-
Zeilen/Tag ansammeln, über 90 Tage also bis zu ~130.000 pro Session.
`GET /v1/admin/users/{id}/sessions` deckelt die zurückgegebene Historie
deshalb serverseitig auf die jeweils letzten 20 Einträge pro Session
(`auth_db.MAX_ACTIVITY_PER_SESSION`) statt alles ungekürzt auszuliefern
— die Admin-UI zeigt dafür nur Anzahl + ersten/letzten Zeitpunkt statt
einer womöglich seitenlangen Liste. Alle drei neuen Tabellen schreiben
in dieselbe SQLite-Datei wie Login/Session (`auth_db.py` ist die
einzige beschreibbare DB der API, siehe Architektur-Hinweis oben) —
bei heutigem Traffic (kein Live-Deployment, siehe §2) vernachlässigbar,
aber eine bewusst akzeptierte, nicht gelöste Skalierungsgrenze, falls
das je nicht mehr gilt.

**Gate G0 für Stufe 5 (Phase-3c-Scope) ist damit erfüllt** (analog zum
Stufe-2-Vorbild vor Phase 2): Scope-Abgrenzung + Retention/IP-
Entscheidung dokumentiert, bevor der erste Zeilen-Code dieser Phase
entsteht.

**5.4 Anomalie-Alerting** (S, Code+operativ)
- Schwellenwert-Alarme (Volumen, Unique-Wine-Rate, Canary-Zugriff) an
  einen benannten Kanal/Owner.
- AC: Test-Alarm löst aus, Owner bestätigt Empfang.

**5.5 Takedown-Runbook** (S, **operativ**, kein Code)
- Schritt-für-Schritt-Dokument: Key sperren, Forensik sichern
  (Audit-Log, Canary-Treffer), rechtliche Eskalation (Stufe 6).
- AC: Dokument vorhanden UND einmal tabletop-durchgespielt (simulierter
  Vorfall, kein echter nötig).

### Stufe 6 – Rechtlicher Rahmen (operativ, kein Code)

**6.1 ToS mit Anti-Scraping-/Anti-Training-Klausel** (operativ) — der
Kern-Baustein, auch ohne öffentliches API-Produkt relevant, weil die
eigene Web-UI das Angriffsziel ist. Wirkt nicht präventiv, sondern erst
NACH einer Detektion (Stufe 3) als rechtliche Grundlage für Sperre/
Abmahnung/Klage — Zustimmung muss Clickwrap sein (aktive Checkbox bei
Registrierung), nicht Browsewrap (reine Nutzung), da nur Clickwrap
beweisbare Zustimmung liefert. Zerlegt in:

- **6.1.1 Investitions-Dokumentation** (S, operativ) — internes Memo mit
  konkreten Zahlen (Stunden, Anzahl Häuser/Lots, Pipeline-Komplexität)
  als Beleg für die "wesentliche Investition", die das EU-sui-generis-
  Datenbankschutzrecht voraussetzt (für die Schweiz selbst: Urheberrecht/
  UWG, s. 6.1.2-Korrektur). AC: Memo vorhanden, referenzierbar für eine
  spätere Rechtsberatung. **✅ erledigt 2026-11-14, korrigiert 2026-11-15
  (Copilot-Review)** — `docs/database-investment-memo.md`: alle Umfangs-/
  Komplexitätszahlen live gegen die Produktions-DB und das Repo
  verifiziert (24 Provider, 9'078 Auktionen, 4'297'347 Lose, 3'232'827
  aufgelöste Einzelwein-Lose — davon 970'984 tatsächlich prognosefähig
  nach `forecast_input`s zusätzlichen Eligibility-Filtern, nicht alle
  3'232'827 — 51 Tage/105 Commits Entwicklung); Fetcher-Modulzahl
  (22 Module/23 Provider, idealwine+christies bereits darin enthalten)
  und die CH/EU-Rechtslage korrigiert. Stundenaufwand/direkte Kosten als
  offene Punkte markiert (nur vom Nutzer selbst zu beziffern).
- **6.1.2 Klausel-Entwurf** (M, operativ, Autor: Claude als Startpunkt)
  — Pflichtbestandteile: Definition "automatisierter Zugriff"/
  "Scraping"; separates, explizites Trainings-Nutzungsverbot (inkl.
  abgeleiteter/aggregierter Daten); Anti-Umgehungs-Klausel (Verbot, die
  technischen Schutzmassnahmen aus Stufe 1–5 zu umgehen); expliziter
  Vorbehalt des Datenbankschutzrechts; Rechtsfolgen bei Verstoss
  (Sperre, Schadensersatzvorbehalt); anwendbares Recht/Gerichtsstand.
  AC: Entwurf vorhanden, alle genannten Elemente enthalten, ausdrücklich
  als "nicht rechtsverbindlich, Entwurf für Rechtsberatung" markiert.
  **✅ erledigt 2026-11-14, v0.2 nach Copilot-Review 2026-11-15** — Entwurf
  in `docs/tos-anti-scraping-clause.md` (inkl. Vollständigkeits-Check
  gegen dieses AC als Anhang). v0.2 behebt 3 Findings: (a) die Klausel
  band wörtlich auch gewöhnliche UI-Requests als "automatisierten
  Zugriff" ein, jetzt explizit ausgenommen (Ziffer 1(2)); (b) sie
  beanspruchte Vertragswirkung auch gegenüber der Zugriffsstufe "anonym",
  obwohl dort keine Zustimmungshandlung existiert — jetzt auf
  registrierte/paid-Nutzer begrenzt, anonym bleibt via Datenbankrecht/UWG
  abgedeckt (Ziffer 1(4)); (c) der Datenbankschutzrechts-Vorbehalt
  behauptete fälschlich ein Schweizer sui-generis-Recht, jetzt auf
  Urheberrecht/UWG (CH) bzw. EU-Recht mit Art.-11-Vorbehalt korrigiert
  (Ziffer 6(2)). Nächster Schritt 6.1.4 (Rechtsberatung, Owner: Nutzer).
- **6.1.3 Clickwrap-Integration** (S, Code, an Stufe 2/Login gekoppelt)
  — Pflicht-Checkbox bei Registrierung, kein Vorab-Haken. AC: ohne
  aktive Zustimmung keine Account-Erstellung möglich, UND (Copilot-
  Review-Finding, 2026-11-15) serverseitige, dauerhafte Aufzeichnung der
  Zustimmung je Account — Account-ID, akzeptierte Klausel-Version,
  Zeitstempel — mit dem akzeptierten Versionstext weiterhin abrufbar
  (hängt an 6.1.5s Versionierung), nicht nur eine Checkbox + eine
  separat versionierte ToS-Seite ohne Verknüpfung dazwischen.
- **6.1.4 Rechtsberatungs-Review** (Aufwand offen, operativ, Owner laut
  D5: Nutzer) — AC: Anwalt/Rechtsberatung (Jurisdiktion CH, ggf.
  zusätzlich EU bei EU-Nutzern) hat 6.1.2 freigegeben.
- **6.1.5 Publikation + Versionierung** (S, Code) — eigene Route,
  sichtbares Datum/Versionsnummer, Änderungsprotokoll. AC: live,
  versioniert — für spätere Beweisführung "galt zum Zeitpunkt X".

**6.2 API-Nutzungsvertrag für Dritt-Kunden** — **entfällt (D3: kein
öffentliches API-Produkt, nur eigene UI).**
**6.3 `robots.txt` + `llms.txt`** (S, Code) — **Fact, nicht Annahme:**
beides ist rein advisory (kein technischer Schutz, folgt freiwillig),
aber Teil der rechtlichen Durchsetzbarkeit und Teil von G2's
Nicht-als-alleinige-Massnahme-Logik — hier als Ergänzung zu Stufe 1–5,
nie als Ersatz.
**6.4 DMCA-/UWG-Durchsetzungsprozess** (operativ, Owner laut D5)

AC je Schritt: Dokument vom Nutzer/Rechtsberatung abgezeichnet (6.3
zusätzlich: Datei im Repo, von einem Crawler-Test als vorhanden
bestätigt).

### Stufe 7 – Verifikation (Red-Team, Gate G7)

**7.1 Eigener Fetcher-Stack gegen die gehärtete API** (M/L, Code)
- Derselbe Werkzeugkasten wie gegen die 22 Häuser (Playwright, ggf.
  camoufox, Residential-IP-Pool aus §2) — jetzt gegen die EIGENE API,
  für jede Tarifstufe einzeln.
- AC: dokumentierte Ausbeute (Zeilen/Datenpunkte pro Stunde) je
  Tarifstufe. **Ziel laut D1: 0 Rohdaten-Zeilen extrahierbar, auf
  KEINER Tarifstufe.** Eine gewisse Menge aggregierter Datenpunkte/
  Stunde ist akzeptiert und zu dokumentieren — das ist keine
  AC-Verletzung, sondern das erwartete, bewusst zugelassene Ergebnis
  von D1's "abgeleitete Produkte werden ausgeliefert".

**Gate G7:** Red-Team-Bericht vom Autor (deepseek) **plus unabhängige
Nachprüfung** — ein zweiter Reviewer wiederholt den Angriff selbst,
statt den Bericht zu glauben (dieselbe Adversarial-Check-Logik wie im
Preis-Prognose-Plan §7, Punkt 4). **Kein Go-Live vor Gate G7.**

---

## 6. Senior-Review-Verfahren

Folgt `docs/price-prediction-plan.md` §7 unverändert (Selbst-Check →
mechanischer Review `/code-review high` → Fach-Review → optionaler
Adversarial-Check → Review-Log hier in §7). Ergänzend für diesen Plan:

- **Jeder Endpoint-Review prüft zusätzlich die Stufe-4-Checkliste** (G4:
  D1 eingehalten, Granularität passt zur Tarifstufe) — kein Merge ohne
  diesen Punkt abgehakt, auch wenn der mechanische Review sonst clean
  ist.
- **Gate G7 ersetzt kein normales Review** — der Red-Team-Lauf ist
  zusätzlich zum, nicht statt des Code-Reviews.

---

## 7. Review-Log

| Datum | Gate | Reviewer | Befunde | Entscheid |
|---|---|---|---|---|
| 2026-11-13 | Plan-Erstellung | Claude (Code-Inventur: `api/main.py`, `price-service-ui`, `priceservice`, `priceData/supabase`, `.github/workflows`; Architektur-Gegenprüfung via `advisor`) | Live-Exposure vollständig ungeschützt (kein Auth/Rate-Limit, sequentielle IDs, volle Rohdaten-Ausgabe), aber **noch nicht öffentlich deployed** — kein Dockerfile/fly.toml/vercel.json/docker-compose gefunden. `priceData/supabase`-Live-Status (echtes Remote-Projekt mit Daten? RLS-Policy des `anon`-Keys?) aus dem Repo allein nicht klärbar — als offener Punkt in 0.1 markiert statt geraten. `priceservice` ist ein reiner lokaler Importer, kein öffentlicher Server. | Plan erstellt, D1–D5 dem Nutzer zur Entscheidung vorgelegt (§3), Gate G0 blockiert jeden Code bis zur Klärung. Noch keine Umsetzung. |
| 2026-11-13 | D1–D5 Nutzer-Entscheid | Nutzer (per Chat) | D1 bestätigt, mit Zusatz: vollständige Enumeration ist technisch nicht zu 100% verhinderbar, muss aber zuverlässig per Rate-Limit/User/IP FESTGESTELLT werden (Prävention + Detektion, nicht Prävention allein) — in D1-Zeile (§3) und Stufe 3 reflektiert. D2 bestätigt unverändert. **D3 entschieden: kein öffentliches API-Produkt, nur die eigene UI** — vereinfacht Stufe 2 grundlegend (Login-Session statt extern ausgegebener API-Keys; 2.1/2.2 umgeschrieben, Terminologie-Hinweis "Key = interne Identität" vor Stufe 2 ergänzt, 6.2 als entfallend markiert). D4 noch offen, Tendenz genannt (Supabase Cloud als DB, Cloudflare und/oder netcup-Mini-Server als Applikation) — macht 0.1's Supabase-RLS-Audit dringlicher, nicht mehr nur hypothetisch. D5: Eigentümerfrage geklärt (Nutzer selbst), ToS/DMCA/UWG-Begriffe im Chat erläutert (Datenbankschutzrecht sui generis als vermutlich stärkster Hebel für diesen Fall); offen, ob ein erster ToS-Klausel-Entwurf gewünscht ist. | D1–D3 als entschieden markiert (§3, §1a). Gate G0 nicht mehr vollständig blockiert: vendor-agnostische Teile (Stufe 0/2/3/4) können nach Abschluss von 0.1/0.3 beginnen; nur Stufe 1.2 (WAF) und Deployment-Spezifisches warten weiter auf die finale D4-Entscheidung. Plan-Dokument entsprechend aktualisiert, noch keine Code-Umsetzung. |
| 2026-11-13 | 6.1 Zerlegung | Claude (per Chat: Erklärung ToS/Anti-Scraping/Anti-Training-Klausel, Zusammenspiel mit DMCA/UWG/sui-generis-Datenbankschutzrecht) | 6.1 war ein Einzeiler ohne Umsetzungs-Struktur. Zerlegt in 6.1.1 Investitions-Dokumentation (Beleg für sui-generis-Schutz), 6.1.2 Klausel-Entwurf (Claude als Startpunkt, kein Rechtsrat), 6.1.3 Clickwrap-Integration (Code, an Stufe 2 gekoppelt), 6.1.4 Rechtsberatungs-Review (Owner: Nutzer), 6.1.5 Publikation+Versionierung (Code). | 6.1.1–6.1.5 im Plan ergänzt. 6.1.2 (der eigentliche Klausel-Entwurf) noch nicht geschrieben — nächster Schritt auf Nutzer-Anfrage. |
| 2026-11-14 | 6.1.2 Klausel-Entwurf | Claude (Autor gemäss Plan; auf Nutzer-Anfrage "Bauplan implementieren") | Erster Entwurf der ToS-Klausel erstellt: alle Pflichtbestandteile des 6.1.2-AC enthalten (Scraping-Definition, separates Trainingsnutzungsverbot inkl. abgeleiteter Daten, Anti-Umgehungs-Klausel, Datenbankschutzrechts-Vorbehalt, Rechtsfolgen, Recht/Gerichtsstand), als nicht rechtsverbindlich markiert, mit Vollständigkeits-Check als Anhang. Keine Rechtsberatung — bewusst als Arbeitsgrundlage für 6.1.4 angelegt. | Entwurf in `docs/tos-anti-scraping-clause.md` (v0.1) abgelegt; Fortschritts-Übersicht (§1a D5) und D5-Zeile (§3) aktualisiert. Nächster Schritt: 6.1.4 Rechtsberatungs-Review (Owner: Nutzer); 6.1.3 (Clickwrap) + 6.1.5 (Versionierung) sind Code und gehen an deepseek, gekoppelt an Stufe 2. |
| 2026-11-14 | 6.1.1 Investitions-Dokumentation | Claude (Zahlen live gegen Produktions-DB `/Volumes/samsung/winefeed-data/wine_auction_prices.sqlite` und Repo verifiziert, nicht geraten) | Umfangs-/Komplexitätszahlen ermittelt (24 Provider, 9'078 Auktionen, 4'297'347 Lose, 3'232'827 bereinigte Preisbeobachtungen, 269'884 Wein-Referenzen, 1998–2026 Abdeckung, 3.47 GB; 22 Fetcher-Module/3'848 Zeilen + 5'473 Zeilen Build-Pipeline, 51 Tage/105 Commits Entwicklung; Sothebys camoufox/Residential-IP/Turnstile als Beleg für Nicht-Trivialität). Stundenaufwand/direkte Kosten NICHT aus dem Repo ableitbar — als offene Punkte markiert statt geraten. | Memo in `docs/database-investment-memo.md` abgelegt, 6.1.1 als erledigt markiert (§1a, §5). Offene Punkte (Stunden/Kosten) warten auf Nutzer-Angabe, sind aber kein Blocker für 6.1.4. |
| 2026-11-15 | GitHub-Copilot-PR-Review (PR #112, 6.1-Dokumente) | GitHub Copilot (automatisiert, 6 Findings, alle Low bis auf 1 Medium); Claude verifizierte jedes Finding empirisch (Live-DB-Query, Code-Lektüre, Websuche zur CH/EU-Rechtslage) statt die Einstufung blind zu übernehmen | **Alle 6 Findings verifiziert ECHT:** (1) Die ToS-Klausel beanspruchte Vertragswirkung auch gegenüber der Zugriffsstufe "anonym" (D2), obwohl dort nie eine Zustimmungshandlung stattfindet (2.1 erlaubt anonymen Zugriff ohne Registrierung). (2) 6.1.3s AC verlangte nur eine Checkbox + eine separat versionierte ToS-Seite, ohne serverseitige Verknüpfung welcher Account welche Version wann akzeptierte — nach einem ToS-Update nicht beweisbar. (3) `single_wine_prices` (`data/build_db.py` Zeilen 325–330) filtert nur `lot_kind='SINGLE'`/aufgelöste Referenz/sauberen Jahrgang, NICHT `sold=1`/Preis/Datum — Live-Messung: 3'232'827 Zeilen dort gegen nur 970'984 in `forecast_input` (den tatsächlich eligiblen Zeilen), das Memo nannte die grössere Zahl fälschlich "prognosefähig". (4) Die 22 Fetcher-Module (`ingest/fetchers/__init__.py`) enthalten idealwine UND christies bereits (Live-Code-Lektüre) — das Memo zählte sie fälschlich als zusätzlich zu den 22; zudem bedient `WeinauktionFetcher` zwei Provider (steinfels, weinboerse) gemeinsam, "ein Modul pro Haus" war ungenau (23 Provider/22 Module, live per DB-Query bestätigt; 2 der 24 DB-Provider (`wermuth-sa`, `zacky`) haben gar kein aktives Fetcher-Modul). (5) Die Scraping-Definition (Ziffer 1(2)) erfasste wörtlich auch gewöhnliche React-UI-Requests (`price-service-ui/src/lib/api.js`, axios.get) als "automatisierten Zugriff" — Widerspruch zur erlaubten Plattform-Nutzung (Ziffer 2(1)). (6) **Websuche bestätigt (mehrere unabhängige Quellen, u.a. IGE):** die Schweiz hat die Richtlinie 96/9/EG nie übernommen und kennt KEIN eigenständiges sui-generis-Datenbankherstellerrecht — frühere Fassungen aller drei 6.1-Dokumente behaupteten das fälschlich ("EU/CH"-Recht); zusätzlich bezieht sich die EU-Berechtigten-Voraussetzung (Art. 11 der Richtlinie) auf Sitz/Staatsangehörigkeit des Betreibers, nicht auf die Existenz von EU-Nutzern. | Alle 6 Findings gefixt: `tos-anti-scraping-clause.md` → v0.2 (neue Ziffer 1(4) Vertragsreichweite nach Zugriffsstufe, UI-Ausnahme in Ziffer 1(2), CH/EU-Korrektur in Ziffer 6(2), "Offene Punkte" um Art.-11-Prüfung ergänzt); `database-investment-memo.md` (Header-Korrektur, `single_wine_prices`-Zeile umbenannt + neue `forecast_input`-Zeile mit echter Zahl, Fetcher-Modul-Zeile korrigiert); `data-api-security-plan.md` (D5-Zeile, 6.1.1/6.1.2/6.1.3-ACs). Keine Code-Änderung, reine Dokument-Korrektur. |
| 2026-11-15 | GitHub-Copilot-PR-Review, Runde 2 (PR #113, Folge-Review auf die Fixes der Runde 1) | GitHub Copilot (automatisiert, 2 Findings, beide Low); Claude verifizierte beide empirisch, korrigierte dabei einen eigenen Fehler aus Runde 1 statt ihn stehen zu lassen | **Beide Findings verifiziert ECHT:** (1) Die `forecast_input`-Eligibility-Beschreibung (6.1.1-Korrektur, Runde 1) liess `price_kind IS NULL` (`data/build_db.py` Zeile 404 -- schliesst idealwines COTE-Bewertungen aus, auch bei vorhandenem Preis/Datum) aus und liess die 36-Monats-Regel ("Serie aktiv") unspezifiziert; zudem beruht `series_last_obs >= date('now','-36 months')` auf dem AKTUELLEN Kalenderdatum -- die Zahl 970'984 ist eine Momentaufnahme, keine stabile DB-Eigenschaft, und driftet bei jeder Neuberechnung. (2) **Eigener Fehler aus Runde 1 gefunden:** die Behauptung, `wermuth-sa` habe kein aktives Fetcher-Modul, war falsch -- Live-Code-Lektüre (`data/orchestrate.py` Zeilen 40-45) zeigt, dass der Fetcher-Modul-REGISTRY-Key `denzauktionen` in den DB-Provider `wermuth-sa` schreibt (Nachfolger des historischen Wermuth/Denz-PDF-Archivs) -- Registry-Key und DB-Provider-Name sind hier verschiedene Strings, was Runde 1 übersehen hatte. Nur `zacky` ist tatsächlich unversorgt (`load_zacky`, ein statischer Loader ohne `ingest/fetchers/`-Eintrag). Zusätzlich war "Delta-/Backfill-Mechanismus innerhalb des Fetcher-Moduls" falsch lokalisiert: beide Mechanismen sitzen in eigenen Orchestrierungs-Skripten (`data/run_idealwine_delta.py`, `data/run_christies_backfill.py`), nicht im Fetcher-Modul selbst. | Beide Findings gefixt in `database-investment-memo.md`: `forecast_input`-Zeile um `price_kind IS NULL` ergänzt und explizit als "Momentaufnahme 2026-11-15" markiert; Fetcher-Modul-Zeile korrigiert (wermuth-sa aus der "unversorgt"-Liste entfernt, Registry-Key-vs-Provider-Name-Unterschied erklärt, Delta/Backfill-Skripte korrekt verortet). Keine Code-Änderung. |
| 2026-12-15 | Gate G0 für Stufe 2 (Identität), vor Phase 2 "Auth-Fundament" | Claude (per Chat, Nutzer-Bestätigung zu Supabase-Status eingeholt) | 0.1 (Supabase-Live-Status) und 0.3 (STRIDE-Matrix) waren laut Fortschritts-Tabelle noch offen, als die Phase-2-Umsetzung (Registrierung/Login) anstand -- "kein Code vor Gate G0" war damit noch nicht erfüllt. Zusätzlich: `docs/adr-0001-server-client-boundary.md` (akzeptiert, Teil von PR #200) nahm an, Phase 2 würde Supabase nutzen -- eine Annahme einer früheren Session, nie explizit mit dem Nutzer besprochen; der Nutzer entschied jetzt explizit gegen Supabase (selbst gebautes FastAPI+JWT). | 0.1 geschlossen (Nutzer bestätigt: `priceData/supabase/` tot/nur lokal). 0.3 als Matrix für den heutigen Endpoint-Stand nachgetragen (siehe §5, Stufe 0) -- Stufe 2 vollständig abgedeckt, Stufe 1/3/4/5 bleiben explizit offenes akzeptiertes Risiko. Gate G0 für Stufe 2 damit erfüllt, Fortschritts-Tabelle (§1a) aktualisiert. ADR-0001 wird in derselben PR korrigiert (kein Supabase, eigene SQLite-Userdatenbank). |
| 2026-12-15 | G4-Review, `/v1/auth/*` (Stufe 2 "Auth-Fundament" vor Commit/PR) | `/code-review high` (automatisiert, 10 Findings); Claude verifizierte/fixte jedes; zwei weitere Advisor-Durchgänge fanden erst 2 unvollständige/falsche Erstfixes, dann einen bei keinem der beiden Durchgänge getesteten echten Bug (NUL-Byte) | **10 Code-Review-Findings, alle real:** (1) bcrypt hart-ablehnt (ValueError) Passwörter >72 Bytes -- traf `register`/`update_me`'s *neues* Passwort UND, vom ersten Fix übersehen, `login`/`update_me`'s *aktuelles* Passwort an der `verify()`-Stelle. (2) `create_user`s "erster User = admin"-Prüfung war trotz Docstring nicht atomar. (3) Email-Unique-Vorprüfung war ein TOCTOU-Race, der resultierende `IntegrityError` nirgends gefangen -- unbehandelter 500 statt 409. (4) `update_me` widerrief keine anderen Sessions bei Passwortänderung -- ein gestohlenes Cookie überlebte sie bis zum eigenen TTL. (5) `login`s früher Exit bei unbekannter E-Mail war ein Timing-Seitenkanal trotz identischer Fehlermeldung — **gefixt, aber nicht testbar** (Timing-Messung ist kein sinnvoller Unit-Test; akzeptiertes Rest-Risiko, dass der Fix selbst unbemerkt regressiert). (6) `auth_db.with_conn` wandelte sqlite3-Fehler nicht in 503 um. (7) `Login.jsx` zeigte immer dieselbe Meldung, auch bei 403 (gesperrtes Konto). (8) `Profile.jsx` konnte 401 (Session abgelaufen) nicht von "falsches Passwort" unterscheiden. (9) `AuthContext.jsx`s Mount-Effekt konnte einen gerade erfolgreichen `login()` nachträglich zurücksetzen — **gefixt, aber nicht testbar** ohne kontrollierte Promise-Reihenfolge; als Kommentar im Code dokumentiert, nicht als Test. (10) `logout()`s `try/finally` ohne `catch` zeigte "ausgeloggt" auch bei fehlgeschlagener Server-Anfrage. **Advisor-Runde 2** fand 2 unvollständige/falsche Erstfixes (Fix zu (1) deckte nur `hash()` ab, nicht `verify()`; Fix zu (10) machte `logout()` fälschlich wieder fail-silent) plus eine Status-Code-Kollision (`update_me`s 403 für falsches Passwort kollidierte mit `get_current_user`s 403 für gesperrte Konten, auf 400 geändert) — beide korrigiert. **Advisor-Runde 3** stellte infrage, ob die bcrypt-Version in der Dev-`.venv` zufällig günstig war (verifiziert: frisches `venv` aus `requirements.txt` löst identisch bcrypt 5.1.0 auf, 51/51 Tests grün) und liess ein NUL-Byte im Passwort probieren -- **echter, bis dahin unentdeckter 500**: `passlib.exc.PasswordValueError` (bcrypt lehnt `\x00` hart ab) war von keinem der bisherigen Fixes abgedeckt. | Alle 10 Findings + der NUL-Byte-Bug gefixt (`api/schemas.py` NUL-Byte-Check in `_check_password_length`, `api/auth_db.py`, `api/auth.py` inkl. `_verify_password()`-Helper, `price-service-ui/src/auth/AuthContext.jsx`, `Login.jsx`, `Profile.jsx`, `AuthHeaderStatus.jsx`, 4 Locale-JSONs). Tests ergänzt für (1)-(4)/(6)/(8) plus den NUL-Byte-Bug (`api/test_auth.py`, u. a. Thread-basierte Race-Tests, Session-Revoke-Test, 503-Test nach `db.py`s Vorbild) und für (7)/(10) (`Login.test.jsx` 403-Fall, neues `AuthHeaderStatus.test.jsx`); (5) und (9) bewusst ohne Test (Timing- bzw. Promise-Race, siehe oben). 55 Backend- + 42 Frontend-Tests grün (Backend zusätzlich 1x in einer frisch aus `requirements.txt` gebauten venv verifiziert, nicht nur der Dev-`.venv`), Lint/depcruise sauber. **G4-Punkt** erfüllt: D1 nicht verletzt, Granularität (`UserResponse`: `{email, role, created_at}`; `TosResponse`: öffentlicher, statischer Text ohne Nutzerbezug) passt zur heutigen Tarifstufe. |
| 2026-12-15 | Advisor-Runde 4, `/v1/auth/*` (letzter Review-Durchgang vor Commit) | Advisor | **Ein kritischer, bis dahin unentdeckter Bug:** `get_current_user` löste die Identität über `payload["sub"]` (das JWT) auf, nicht über `session["user_id"]` (die Session-Zeile) -- obwohl die STRIDE-Matrix oben explizit behauptet, die Session-Zeile sei die Quelle der Wahrheit, nicht das Token allein. Jeder Token mit `sub` abweichend vom tatsächlichen Session-Owner (z. B. bei einem versehentlich deployten unsicheren Dev-Secret signierbar) hätte als der falsche User authentifiziert -- Privilegieneskalationspfad. **Zusätzlich (nicht blockierend, aber Plan-Abweichung):** `Register.jsx`s ToS-Checkbox hatte keinen Link auf den ToS-Text (6.1.3s eigentlicher Zweck: Nutzer kann lesen, was er akzeptiert) -- Plan-Schritt explizit vergessen. | Identität jetzt über `session["user_id"]` aufgelöst (`api/auth.py::get_current_user`), mit Regressionstest (`test_me_uses_the_sessions_own_user_not_the_tokens_sub_claim`: forged `sub="1"`/`role="admin"` auf einer echten Session von user 2, erwartet weiterhin user 2) UND live gegen einen echten `uvicorn`-Prozess verifiziert (gefälschtes, mit dem Dev-Secret signiertes Token, `/me` liefert korrekt den Session-Owner). Neuer `GET /v1/auth/tos`-Endpoint (öffentlich/unauthenticated) + `TermsOfService.jsx`-Seite + Link von der Checkbox, mit Tests. **Advisor-Runde 5** (direkt im Anschluss) stellte fest, dass der Endpoint die komplette 10.4K-Datei ungeprüft servierte -- inkl. ihres "## Anhang"-Abschnitts (Vollständigkeits-Check + offene Punkte für die noch ausstehende Rechtsberatung 6.1.4, also interne Review-Metadaten, nicht Teil der eigentlichen Klausel) -- gefixt: `get_tos()` schneidet beim "## Anhang"-Marker ab, serviert nur die Klausel selbst (Ziffer 1-8 + Status-Banner, deren eingebettete Copilot-Review-Anmerkungen UNVERÄNDERT gelassen, da Teil der materiellen Klausel-Reichweite, z. B. Ziffer 1(4)); Test `test_tos_excludes_the_internal_review_appendix` + Versionsmarker-Check (`test_tos_is_public_and_matches_register_version` prüft jetzt den Datei-eigenen "Version X"-String gegen `TOS_VERSION`, nicht nur eine Textstelle aus der Klausel). STRIDE-Matrix (§5, Stufe 0) um eine Zeile für `GET /v1/auth/tos` ergänzt. Zusätzlich lokal mit Prettier-Defaults (`npx prettier --write`) formatiert (reine Formatierung, keine Logikänderung) -- deckte dabei auch Formatierungs-Drift in bereits VOR dieser Phase bestehenden Zeilen in `index.css`/den 3 nicht-englischen Locale-JSONs/`.dependency-cruiser.cjs` auf, die jetzt mit-gefixt sind; **ob der `lint`-CI-Job (super-linter, `VALIDATE_JAVASCRIPT_PRETTIER`) dieselben Regeln/denselben Dateiumfang anwendet, ist NICHT verifiziert** -- diese genau drei Dateien wurden bereits in PR #200 im alten Formatierungsstand gemerged und dessen Lint-Job war grün, also erzwingt die tatsächliche CI dort offenbar nicht, was lokales Prettier bemängelt; der Schritt hier ist Vorsicht, kein bestätigter Fix. **Identitäts-Fix jetzt Red-Green-geprüft:** Test erst mit frischem `TestClient` (nicht `self.client`, dessen Cookie-Jar bereits den echten Cookie hielt -- Starlettes eigene Deprecation-Warnung nennt das gemischte Verhalten mehrdeutig) gegen die ALTE Logik (`int(payload["sub"])`) laufen lassen -- schlägt wie erwartet fehl (`admin@b.com` statt `second@b.com`) --, dann der Fix wiederhergestellt, Test wieder grün. Zusätzlich 1x in einer zweiten frischen, aus `requirements.txt` gebauten venv (fastapi 0.168.1, wie CI auflösen würde) komplett grün gelaufen. `maxLength={72}` (UX-Hinweis, bytes≠chars, keine echte Grenze) auf beiden neuen Passwort-Feldern ergänzt. 58 Backend- + 45 Frontend-Tests grün. **Browser-Klick-Durchlauf (Verifikation Schritt 3) nicht möglich:** weder `chromium-cli` noch Playwright in dieser Umgebung verfügbar (geprüft, nicht angenommen); Installation von Playwright+Chromium-Binary als zu schwergewichtig für diese Verifikation eingeschätzt. Ersatzweise: alle Auth-Flows (Register/Login/zweite Session/Passwortänderung+Session-Revoke/Logout/CORS-Preflight/Identitäts-Fälschung) gegen einen echten laufenden `uvicorn`-Prozess per `curl` verifiziert -- deckt das Server-Verhalten ab, nicht aber das tatsächliche Rendering/die Event-Handler im echten Browser (dafür: die 45 React-Component-Tests). |
| 2026-12-16 | Schritt 0 vor Phase 3a: retroaktiver `/code-review high`-Lauf gegen PR #201 (Branch `fix/pr201-retroactive-review`) | `/code-review high` (automatisiert, PR-Nummer direkt akzeptiert, 10 Findings); Claude verifizierte/fixte 9 davon, 1 als Performance-Nit zurückgestellt; danach 1 Advisor-Runde | **Hintergrund:** der `/code-review high`-Lauf in Phase 2 (siehe 2026-12-15-Zeile oben) lief, bevor der ToS-Endpoint, der Identitäts-Fix und der Prettier-Reformat entstanden -- diese drei liefen in PR #201 nur durch `advisor()`-Runden, nie durch den mechanischen Review. Dieser Schritt schliesst genau diese Lücke, bevor Phase 3a (Admin-Fundament) auf `get_current_user`/`auth_db.py` aufbaut. **10 Findings, davon 9 echte Bugs:** (1) `get_current_user`/`logout` indizierten `payload["jti"]` direkt -- PyJWT erzwingt `jti` nicht standardmässig, ein gültig signiertes Token ohne dieses Claim hätte einen unbehandelten 500 statt 401 ausgelöst (`/me`) bzw. einen Crash statt sauberem Logout. (2) `get_tos()` las die ToS-Datei ohne `try/except` -- ein fehlendes/verschobenes File hätte einen 500 statt 503 geliefert. (3) `update_me`s Passwort-Änderung und Session-Widerruf liefen als zwei separate Autocommit-Statements (keine Transaktion) -- ein Fehler zwischen beiden hätte das neue Passwort committet, aber ein gestohlenes Cookie auf einem anderen Gerät überleben lassen, genau das Gegenteil der beabsichtigten Sicherheitseigenschaft. (4) CORS-Kommentar in `api/main.py` unpräzise zu `allow_credentials` vs. `SameSite=Lax` bei einem echt Cross-Site- (nicht nur Cross-Subdomain-)Deployment. (5) `Register.jsx`/`Profile.jsx`s `maxLength={72}` auf den Passwort-Feldern (selbst in Runde 4 der Vorphase ergänzt) truncate stillschweigend auf Browser-Ebene -- ohne Warnung, mit der Folge, dass ein Konto aus einem stillschweigend gekürzten Passwort entsteht und der nächste Login mit dem vollen String fehlschlägt (keine Passwort-Reset-Funktion existiert). (6) `Register.jsx` zeigte bei einem fehlgeschlagenen Auto-Login nach erfolgreicher Registrierung dieselbe generische Meldung wie bei jedem anderen Fehler -- ein erneuter Versuch hätte nur in einem verwirrenden 409 geendet. (7) `Profile.jsx`s 401-Behandlung rief bei fehlgeschlagenem Best-Effort-`logout()` weiterhin nichts auf -- der lokale `user`-State blieb gesetzt, obwohl serverseitig bereits bekannt war, dass die Session tot ist. (8) `AuthContext.jsx`s Mount-Probe behandelte jeden Fehler ausser 401 gleich als "ausgeloggt" -- ein Netzwerkfehler/5xx (z. B. `auth_db.with_conn`s eigener 503-Pfad) zeigte einen gültig eingeloggten Nutzer fälschlich als ausgeloggt. (9) `Login.jsx`s Catch-Block hatte nur einen 403- und einen generischen Zweig -- JEDER Nicht-403-Fehler (401 echt falsches Passwort, aber genauso ein Netzwerkfehler/Timeout/5xx ohne jeden `response.status`) zeigte "invalid email or password", obwohl bei einem Netzwerkfehler das Passwort nie geprüft wurde; erst dieser Fix trennt 401 (echte Ablehnung) von einem eigenen generischen Zweig für alles andere. (10, Performance-Nit, zurückgestellt) Schema-Re-Exec (`conn.executescript(_SCHEMA)`) bei jeder neuen Verbindung statt einmalig -- keine Korrektheits-, nur eine Performance-Frage, akzeptiertes Risiko für diese PR. **Advisor-Runde** fand danach 3 echte Lücken im ersten Fix-Versuch: (a) der Retry-Mechanismus für (8) liess `loading` bei einem Race zwischen einem erfolgreichen `login()` und einer danach ablehnenden Mount-Probe für immer `true` -- Seite blieb dauerhaft hängen; (b) ein 403 (gesperrtes Konto) löste denselben Retry aus wie ein echter Netzwerkfehler, obwohl ein 403 bereits eine endgültige Antwort ist; (c) nach dem Entfernen von `maxLength` landete ein 422 (Backend-Validierung, z. B. Passwort >72 Bytes) im generischen "nochmal versuchen"-Pfad, den ein erneuter Versuch nie lösen kann. | Findings (1)-(9) + die 3 Advisor-Nachträge (a)-(c) gefixt (`api/auth.py`, `api/auth_db.py` neue `change_password_and_revoke_others` mit `BEGIN IMMEDIATE`/`COMMIT`, `api/main.py`-Kommentar, `Register.jsx`, `Profile.jsx`, `Login.jsx`, `AuthContext.jsx`, 4 Locale-JSONs um `registeredButLoginFailed`+`invalidInput` ergänzt). (10) bewusst nicht gefixt, hier als akzeptiertes Performance-Risiko dokumentiert. 62 Backend- + 58 Frontend-Tests grün (Backend zusätzlich in einer frisch aus `requirements.txt` gebauten venv verifiziert); neue Regressionstests inkl. Rot-Grün-Verifikation für die vier am schwersten zu bauenden Fixe: das fehlende-`jti`-Verhalten (echt rot gegen `payload["jti"]` statt `.get()` laufen lassen, dann Fix wiederhergestellt), den atomaren Rollback bei `change_password_and_revoke_others` (simulierter Fehler im zweiten Statement, geprüft dass das Passwort NICHT geändert wurde), den Mount-Probe-Race (`loading` darf nicht hängen bleiben) und die `maxLength`-Guards (Register/Profile) -- je einmal mit absichtlich reintroduziertem Bug rot, dann mit Fix wieder grün laufen lassen. Live-Smoke-Test gegen echten `uvicorn`-Prozess (gefälschtes Token ohne `jti`: `/me` liefert 401, `/logout` liefert 204; normaler Register/Login/Passwort-Änderungs-Flow unverändert funktionsfähig). |
| 2026-12-16 | Schritt 0, finaler `/code-review high`-Lauf (letzter Schritt vor Commit, auf dem tatsächlichen Branch-Diff -- korrigierte Reihenfolge gegenüber Phase 2) | `/code-review high` (automatisiert, 9 Findings, davon 2 zunächst gemeldete Kandidaten verworfen) | **9 Findings, alle real, aber unterschiedlichen Gewichts:** (1) `update_me`s neue Atomaritäts-Garantie (siehe Zeile oben) galt nur zwischen den beiden eigenen Schreibzugriffen, nicht gegenüber einem gleichzeitig laufenden `login()` -- dessen Passwort-Verifikation und Session-Erzeugung sind selbst zwei getrennte Schritte, sodass eine neue Session knapp nach dem Revoke noch mit dem alten Passwort entstehen und überleben kann (eng, aber real; der Docstring-Kommentar hatte das implizit als vollständig gelöst dargestellt). (2) `Profile.jsx`s neue 422-Meldung übernahm wörtlich `Register.jsx`s "E-Mail-Adresse und Passwort"-Text, obwohl Profiles Formular gar kein E-Mail-Feld hat. (3) Die neue `invalidInput`-Formulierung sprach von "8 bis 72 Zeichen", während `api/schemas.py` tatsächlich 72 UTF-8-BYTES durchsetzt -- bei Umlauten/Emoji eine falsche Erwartung. (4) `Profile.jsx`s Catch-Block hatte 400/401/422 + generisch, aber keinen eigenen 403-Zweig, obwohl `get_current_user` bei gesperrtem Konto 403 wirft -- fiel in dieselbe "nochmal versuchen hilft nicht"-Fallklasse, die dieser Diff für 422 gerade erst behoben hatte. (5) Der neue Einmal-Retry bei einem unklaren Mount-Probe-Fehler verdoppelt im ungünstigsten Fall die Zeit, die die ganze App nichts rendert (zwei volle Request-Timeouts + Retry-Delay statt einem) -- bewusster, aber bis dahin unkommentierter Trade-off. (6) `change_password_and_revoke_others` fing nur `sqlite3.Error`, nicht jede Exception -- ein Nicht-DB-Fehler hätte das `ROLLBACK` übersprungen (praktisch folgenlos, da `with_conn`s Verbindungsschluss ohnehin zurückrollt, aber der falsche HTTP-Status wäre sichtbar geblieben). (7) Zwei Kommentare in `Register.jsx` waren nach dem Hinzufügen des neuen 422-Zweigs im selben Diff nicht mehr aktuell (behaupteten weiterhin, 422 lande im generischen Pfad bzw. truncate). (8) `get_current_user` und `logout` implementierten den neuen fehlende-`jti`-Check je für sich, ohne gemeinsamen Hilfspunkt -- ein künftiger dritter Aufrufer könnte den Schutz vergessen. (9) Die eigene §7-Zeile von vorhin (direkt oberhalb) war in sich widersprüchlich: "9 echte Bugs" bei nur 8 nummerierten Posten (die Nummerierung sprang von (8) auf (10)), "2 echte Lücken" bei drei Buchstaben-Posten (a)-(c), "die beiden" bei vier gelisteten Tests -- die eigene Audit-Spur stimmte nicht mit sich selbst überein. Zwei vom Review zunächst vermutete Zusatzfunde wurden geprüft und verworfen (im Review-Protokoll als "refuted" markiert, Details nicht reproduziert, da nicht real). | **7 von 9 gefixt, 2 als akzeptiertes Risiko dokumentiert statt behoben** (Advisor-Gegenprüfung dieser Zeile selbst: (1) und (5) waren im ersten Entwurf fälschlich als "gefixt" gezählt). (1) **nicht gefixt, dokumentiert:** der Kommentar in `api/auth.py::update_me` (nicht, wie zunächst geschrieben, ein Docstring in `auth_db.py`) präzisiert jetzt, dass die Atomarität nur zwischen den zwei eigenen Schreibzugriffen gilt, nicht gegenüber einem parallelen `login()` -- bewusst als ausserhalb des Scopes benannter Restrisiko, nicht behoben (dabei auch "(this function)" im Kommentartext selbst korrigiert, das fälschlich `update_me` statt `login()` meinte). (2)+(3) gefixt: neuer, passwort-spezifischer Schlüssel `auth.errors.invalidPassword` für `Profile.jsx` (statt des wiederverwendeten `invalidInput`), beide Schlüssel in allen 4 Locale-JSONs von "Zeichen" auf "Bytes" korrigiert. (4) gefixt: `Profile.jsx`s 401- und 403-Zweig zusammengelegt (beide bedeuten "diese Session kann hier nichts mehr tun"), mit neuem Test. (5) **nicht gefixt, dokumentiert:** der Retry-Latenz-Trade-off ist jetzt als expliziter Code-Kommentar in `AuthContext.jsx` benannt statt stillschweigend gelassen -- bewusst nicht strukturell geändert, da `lib/api.js`s `TIMEOUT_MS` App-weit geteilt ist und eine eigene kürzere Probe-Timeout-Logik über diese PR hinausgeht. (6) gefixt: `except sqlite3.Error` auf `except Exception` verbreitert. (7) gefixt: beide Kommentare in `Register.jsx` aktualisiert. (8) gefixt: neuer Hilfspunkt `_extract_jti()` in `api/auth.py`, von `get_current_user` und `logout` gemeinsam genutzt. (9) gefixt: die Zeile oben (direkt vor dieser) korrigiert -- Nummerierung (1)-(9) statt (1)-(8)/(10), "10 Findings, 9 echte Bugs" wiederhergestellt (der ursprünglich übersprungene 9. Bug -- `Login.jsx`s fehlender eigener 401-Zweig, siehe dort -- ergänzt), "2 echte Lücken" auf "3", "die beiden" auf "die vier", der Rot-Grün-Check für das fehlende-`jti`-Verhalten jetzt tatsächlich nachgeholt (echt rot gegen `payload["jti"]` statt `.get()` laufen lassen). 62 Backend- + 58 Frontend-Tests grün nach allen Fixes (1 neuer Profile.jsx-Test für die 403-Zusammenlegung, 1 bestehender Test um eine zusätzliche Assertion für die passwort-spezifische 422-Meldung erweitert, bestehende Wortlaut-Assertions auf "Bytes" aktualisiert), Lint/Prettier/Depcruise sauber. Nächster Schritt laut Plan: Commit/Push/PR/CI-Watch/Merge für `fix/pr201-retroactive-review`. |
| 2026-12-17 | Phase 3a "Admin-Fundament" (`require_admin`, Nutzerverwaltung, Online-Status) — zwei `advisor()`-Runden vor dem abschliessenden `/code-review high` (korrigierte Reihenfolge, siehe Plan-Dokument) | `advisor` (2 Durchgänge, je auf dem vollständigen Chat-Verlauf inkl. aller vorherigen Fixes); Claude verifizierte/fixte jeden Fund | **Runde 1, 7 Fundgruppen, alle real:** (1) fehlende Doku (§2.4/STRIDE-Zeile/§7-Eintrag — letzterer zu diesem Zeitpunkt noch nicht geschrieben) sowie drei noch nicht durchgeführte Rot/Grün-Checks (gefälschter Rollen-Claim, Migrations-Aufruf, Migrations-innerer Re-Check). (2) `soft_delete_user` hashte den zufälligen Lösch-Passwort-Hash ursprünglich SELBST, innerhalb seines eigenen `BEGIN IMMEDIATE` — bcrypts `hash()` ist CPU-gebunden (~100ms); während dieser Zeit hätte die Schreibsperre jedes andere Requests eigenen best-effort `touch_last_seen()`-Schreibzugriff blockiert. (3) `list_users` und ein Test-Helper in `test_admin.py` bauten SQL per F-String zusammen (kein echtes Injection-Risiko, da keine Nutzereingabe floss, aber CI's Semgrep-SAST-Job hätte unabhängig vom tatsächlichen Risiko angeschlagen). (4) `AdminUsers.jsx` zeigte bei 401/403/404/409 generische Fehlermeldungen statt des bereits in `Profile.jsx` etablierten Forced-Logout-/Reload-Musters. (5) "zuletzt gesehen" zeigte nur ein Datum, keine Uhrzeit. (6a) kein Test für Entsperren einer bereits gelöschten Zeile. (6b) kein Test, der den `is_locked`-403-Zweig in `get_current_user` direkt über eine künstlich eingefügte, noch aktive Session einer gesperrten Zeile trifft (nur über das implizite 401 der Session-Revoke-Race). (6c) ein Testkommentar nannte genau diesen Zweig fälschlich "hypothetisch", obwohl er über die dokumentierte `login()`-Race tatsächlich erreichbar ist. **Runde 2, 5 Fundgruppen, alle real, aber mechanischer Natur:** (1) Frontend-Lint-Gates (Prettier/eslint/depcruise) liefen seit dem `AdminUsers.jsx`-Rewrite nicht erneut. (2) `touch_last_seen`s Verdrahtung in `get_current_user` war nie direkt getestet — nur die isolierte Funktion. (3) Dokument-Inkonsistenzen: ein Testkommentar referenzierte einen nicht existierenden Testnamen; die §2.4-AC und die STRIDE-Zelle fassten zwei verschiedene 409-Gründe (Admin-Ziel, bereits-gelöschtes-Ziel) in einen irreführenden Satz, inkl. einer erfundenen "Wiederherstellen"-Funktion; "409 in beide Richtungen" war für das Admin-Ziel nur mit `is_locked:true` getestet, nicht mit `false`. (4) `formatLastSeen` rendert ohne Zeitzonen-Label (UTC fest verdrahtet, aber nicht als solches erkennbar). (5, optional) kein Test für `AuthHeaderStatus.jsx`s Admin-Link-Sichtbarkeit; keine Rollback-Tests für `set_locked`/`soft_delete_user`, falls der Session-Revoke fehlschlägt (die Guard-Checks + das Lock/Delete-Update müssten dann zurückgerollt werden, nicht halb angewendet bleiben). | **Alle Funde aus beiden Runden gefixt.** Runde 1: §2.4 + STRIDE-Zeile ergänzt (§7-Zeile hier nachgetragen); alle drei Rot/Grün-Checks nachgeholt (gefälschter Claim bleibt 403 mit `require_admin`-Entfernung rot, Migrations-Aufruf-Entfernung rot, innerer-Re-Check-Entfernung über 2 parallele Threads 8/8-mal zuverlässig rot); Passwort-Hash jetzt in `api/admin.py` (API-Schicht) berechnet, VOR jedem `with_conn`-Aufruf, mit `auth.py`s eigenem `_pwd_context` (kein zweiter `CryptContext`); `list_users` und der Test-Helper auf statisches SQL mit gebundenen Parametern umgestellt; `AdminUsers.jsx` übernimmt das Forced-Logout-/Reload-Muster (`handleSessionDead`/`handleActionError`); `formatLastSeen` zeigt jetzt Datum+Uhrzeit; `test_cannot_unlock_already_deleted_account` und `test_locked_user_with_a_live_session_still_gets_403_not_a_stale_401` ergänzt; der irreführende Testkommentar korrigiert. Runde 2: Lint/Prettier/depcruise erneut grün bestätigt; zwei neue Tests für die `touch_last_seen`-Verdrahtung (`test_touch_last_seen_is_actually_wired_into_get_current_user`, rot/grün verifiziert durch Entfernen des Aufrufs in `get_current_user`; `test_touch_last_seen_failure_does_not_break_the_request`, ohne eigenen Rot-Check — die Funktion war nie ohne das umgebende `try/except` deployed); `test_cannot_unlock_admin_account` ergänzt (409 jetzt für beide Richtungen getestet); falscher Testnamens-Verweis sowie die vermengte 409-AC/STRIDE-Formulierung korrigiert (zwei getrennte Fälle statt einem irreführenden Satz, "Wiederherstellen"-Erwähnung entfernt); `G1` um eine explizite CSRF-Ausnahme ergänzt (CSRF ist browser-only, der CORS-Preflight zählt deshalb hier als echte Kontrolle, ohne `G1`s Kernaussage gegen direkte HTTP-Clients zu widersprechen); `revoke_other_sessions`-Analogon `revoke_all_sessions` aus den zuvor doppelten Inline-`UPDATE`s extrahiert, dazu zwei neue Rollback-Tests (`test_lock_rolls_back_if_session_revoke_fails`, `test_delete_rolls_back_if_session_revoke_fails`), beide rot/grün verifiziert (testweise `BEGIN IMMEDIATE`/`COMMIT`/`ROLLBACK` entfernt → Rollback-Test schlägt wie erwartet fehl, danach wiederhergestellt); `AuthHeaderStatus.test.jsx` um zwei Tests für die Admin-Link-Sichtbarkeit ergänzt; `formatLastSeen`s `timeZoneName: "short"` ergänzt. **96 Backend- + 72 Frontend-Tests grün** (Backend zusätzlich in der aus `requirements.txt` gebauten venv sowie per `python -m unittest discover -s api -p "test_*.py"` exakt wie CI verifiziert), Lint/Prettier/depcruise/Pylint (10.00/10 auf allen geänderten Dateien) sauber. Live-Smoke-Test gegen einen echten `uvicorn`-Prozess nach allen Fixes erneut vollständig durchlaufen (Register/Login, 401 ohne Cookie, 403 für Nicht-Admin, 409 für Admin-Ziel in beide Richtungen, Sperren/Entsperren/Session-Revoke, Soft-Delete inkl. erneuter Lösch-/Sperr-/Entsperr-Versuch → je 409, freigewordene E-Mail erneut registrierbar, Platzhalter-E-Mail selbst nie registrierbar, 404 für unbekannte IDs, gefälschter Admin-Claim auf echter Nicht-Admin-Session → 403, CORS-Preflight für `PATCH`: erlaubte Origin → 200 mit `Access-Control-Allow-Origin`, fremde Origin → 400 ohne diesen Header). Nächster Schritt laut Plan: abschliessender `/code-review high`-Lauf auf dem finalen Diff, verbleibende Funde fixen, dann Commit/Push/PR/CI-Watch/Merge für `feat/webapp-admin-foundation`. |
| 2026-12-17 | Phase 3b "MFA/TOTP", `advisor()`-Runde nach vollständiger Implementierung (Backend + Frontend), vor `/code-review high` | `advisor` (1 Durchgang auf dem vollständigen Chat-Verlauf inkl. aller Implementierungs-Schritte); Claude verifizierte/fixte jeden Fund | **3 blockierende Funde, alle real, plus 2 kleinere + mehrere Verifikationslücken:** (1) Anti-Replay (`record_totp_step_if_new`) zeichnete bei Akzeptanz immer den AKTUELLEN Zeitschritt auf, nicht den tatsächlich getroffenen -- `pyotp`s `valid_window=1` akzeptiert auch den VORHERIGEN Schritt; ein an diesem Schritt akzeptierter Code liess sich dadurch einen Schritt später erneut einreichen. Zusätzlich: `complete_totp_enrollment` setzte `totp_last_used_step` beim Enrollment-Abschluss zurück -- der zum Verifizieren der Einrichtung benutzte Code (noch innerhalb von `pyotp`s Toleranzfenster gültig) liess sich dadurch unmittelbar danach beim Login erneut einlösen (im eigenen Live-Smoke-Test tatsächlich reproduziert: derselbe `537923`-Code wurde ohne Fehler zweimal akzeptiert). (2) Der gemeinsame Lockout war NICHT atomar: `totp_attempt_guard` (Lockout-Lesen) und `record_totp_result` (Zähler-Schreiben) liefen in zwei GETRENNTEN Transaktionen, mit der eigentlichen Code-Prüfung dazwischen ungeschützt -- ein Schwall paralleler Anfragen konnte dadurch alle den (noch nicht aktualisierten) Lockout-Check passieren, bevor auch nur eine von ihnen einen Fehlversuch verbuchte (deutlich mehr als die dokumentierten 5 Versuche pro Fenster). Dieselbe Lücke, die eine frühere Advisor-Runde bereits einmal nur teilweise geschlossen hatte -- §2.5/STRIDE behaupteten zu diesem Zeitpunkt bereits fälschlich "atomar". (3) 401 bedeutete auf den `require_admin`-geschützten Endpoints (`/enroll/verify`, `/disable`, `/backup-codes/regenerate`) zwei verschiedene Dinge -- ein falscher Code UND eine tote/widerrufene Session lieferten denselben Status, sodass z. B. ein zweiter, offener Tab nach einem erfolgreichen Enrollment (das alle anderen Sessions widerruft) "ungültiger Code" statt eines erzwungenen Logouts anzeigte. Gleiche Fehlerklasse wie Runde 1 von Phase 3a (Finding 4). **2 kleinere Funde:** (4) Backup-Codes waren am Login kaum benutzbar -- das Feld hiess "6-stelliger Code" mit `inputMode="numeric"`, obwohl Backup-Codes alphanumerisch sind, und der Server hashte die Eingabe ungenormt (Kleinschreibung/Leerzeichen liessen sowohl Backup-Codes als auch leer-gruppierte TOTP-Codes wie "123 456" scheitern). (5) Der QR-Pfad war ungetestet, wo er tatsächlich läuft (Vitest löst `qrcode` vermutlich gegen den Node-Build auf, der Browser gegen den Canvas-Build) -- kein `npm run build` bis dahin ausgeführt, kein `.catch`-Fallback auf den Text-Secret bei einem fehlgeschlagenen QR-Rendering. **Weitere Hinweise:** `get_current_user`s Verhalten bei einem `pending_token` im `wf_session`-Cookie-Slot war bereits durch die bestehende `_extract_jti`-Defensivprüfung aus Phase 3a abgedeckt (kein Fix nötig, nur verifiziert); fehlende Profile.jsx-Tests für die Admin-Gated-Sichtbarkeit von `MfaSettings`; kein Abbrechen/Zurück in `MfaSettings`s Modi oder Login's MFA-Schritt (nach Ablauf des 5-Minuten-Tokens war die Seite ohne Reload festgefahren); zwei bislang undokumentierte akzeptierte Risiken (wer das Passwort kennt, kann den Admin für 5 Minuten aus dem Login aussperren; `totp_secret` liegt als Klartext in der DB). | **Alle Funde gefixt, ausser den zuletzt genannten zwei akzeptierten Risiken (jetzt explizit in §2.5 dokumentiert statt verschwiegen).** (1) gefixt: `_verify_live_totp` (`api/totp.py`) prüft jetzt explizit alle drei Offsets (-1/0/+1) gegen `pyotp.TOTP(secret).at(now, counter_offset=offset)` und übergibt den TATSÄCHLICH GETROFFENEN Schritt (`step_now + offset`) an die Anti-Replay-Prüfung, nicht mehr pauschal `step_now`; `complete_totp_enrollment` setzt `totp_last_used_step` bewusst NICHT mehr zurück (mit Docstring-Begründung). Neuer Regressionstest `test_totp_code_cannot_be_replayed_at_the_adjacent_step_it_was_matched_at` (mit `unittest.mock.patch("time.time", ...)` voll deterministisch, unabhängig von echter Wanduhrzeit) sowie am Ende erneut live gegen einen echten `uvicorn`-Prozess reproduziert und als behoben bestätigt (Replay direkt nach Enrollment liefert jetzt 401, ein nach dem nächsten Zeitschritt generierter frischer Code liefert eine echte Session). (2) gefixt: neue `auth_db.attempt_totp_verification(conn, user_id, verify_fn)` fasst Lockout-Lesen, Code-Prüfung (inkl. Anti-Replay-Schritt-Update) UND Zähler-Schreiben in EINER `BEGIN IMMEDIATE`-Transaktion zusammen -- `totp_attempt_guard`/`record_totp_result` entfernt, `record_totp_step_if_new` läuft jetzt ohne eigene Transaktion innerhalb der äusseren (SQLite erlaubt keine verschachtelten Transaktionen). Liefert jetzt einen von drei Ausgängen (`"success"`/`"locked"`/`"failed"`) statt eines blossen Bool, siehe (3). Neuer Test `test_lockout_is_atomic_under_concurrent_attempts` (`TOTP_LOCKOUT_THRESHOLD * 3` parallele Threads über `threading.Barrier`, zählt reale HTTP-Statuscodes -- exakt `TOTP_LOCKOUT_THRESHOLD` Versuche erreichen tatsächlich die Prüfung, der Rest ist sofort gesperrt) sowie `test_lockout_resets_after_it_expires` (eine abgelaufene Sperre setzt den Zähler zurück, statt sofort erneut zu sperren -- vorher unspezifiziertes Verhalten, nicht nur ein Test-Nachtrag). (3) gefixt: `api/mfa.py`s neue `_raise_unless_success()` übersetzt `"locked"` zu 429 und jeden anderen Nicht-Erfolg zu 422 (statt 401) auf den drei `require_admin`-Endpoints -- 401/403 bleiben dadurch ausschliesslich für "Session tot" reserviert; `api/auth.py`s öffentliches `/mfa/verify` bleibt bewusst bei einem einzigen undifferenzierten 401 (kein Oracle über Lockout-Status für einen noch nicht authentifizierten Aufrufer). `MfaSettings.jsx` leitet 401/403 jetzt über `useForceLogout()` (wie `AdminUsers.jsx`) statt sie als Code-Fehler anzuzeigen; 422/429/409 bekommen eigene, kontext-abhängige Meldungen (409 bedeutet bei `/enroll/start` "bereits aktiv", bei `/disable`/`/backup-codes/regenerate` "nicht aktiv" -- zuvor beide auf dieselbe Meldung abgebildet). Alle betroffenen Tests (`test_mfa.py`, `MfaSettings.test.jsx`, `Login.test.jsx`) auf die neuen Statuscodes umgestellt, inkl. neuer Tests für die Session-Tod-Weiterleitung und die 409-Unterscheidung. (4) gefixt: `api/totp.py`s neue `_normalize_code`/`_normalize_backup_code` entfernen jeden Whitespace (inkl. mittig gruppierter Codes wie "123 456") bzw. setzen einen Backup-Code zusätzlich auf Grossbuchstaben, VOR dem Vergleich/Hashing -- nicht nur beim Anzeigen. `MfaSettings.jsx`/`Login.jsx`s Code-Felder für Endpoints, die auch Backup-Codes akzeptieren (Login-Verify, Disable, Regenerate), zeigen jetzt ein generisches "Code oder Backup-Code"-Label ohne `inputMode="numeric"`-Einschränkung; nur der reine Enrollment-Verify-Schritt (kein Backup-Code-Fallback) behält "6-stelliger Code" + `inputMode="numeric"`. Neue Tests für Gross-/Kleinschreibung, Whitespace und das gruppierte Format. (5) gefixt: `npm run build` einmal real ausgeführt (baut durch, bestätigt `qrcode`s Browser-Build löst korrekt auf); `MfaSettings.jsx`s `useEffect` fängt `QRCode.toDataURL`s Promise jetzt per `.catch` ab und zeigt eine Fallback-Meldung, der Text-Secret bleibt ohnehin sichtbar; Repo-weiter Grep nach einer Content-Security-Policy bestätigt, dass aktuell keine existiert (`data:`-Bilder also nicht blockiert) -- als Hinweis vermerkt, nicht als Fix, falls künftig eine CSP eingeführt wird. Zusätzlich: `Login.jsx` und `MfaSettings.jsx` bekamen je einen "Abbrechen"-Button für ihre Zwischenschritte (vorher kein Weg zurück ausser Reload); zwei neue `Profile.test.jsx`-Fälle für die Admin-Gated-Sichtbarkeit von `MfaSettings`; die zwei akzeptierten Risiken aus (oben) jetzt explizit in §2.5 dokumentiert. **125 Backend- + 92 Frontend-Tests grün** (Backend erneut per `discover -s . -p "test_*.py"` sowie Pylint 10.00/10 auf den geänderten API-Dateien verifiziert, mit `--disable=missing-function-docstring,missing-class-docstring,duplicate-code,too-many-public-methods` -- dieselben Noise-Regeln, gegen die der gesamte restliche, unberührte Code dieses Repos ohnehin verstösst), Lint/Prettier/depcruise sauber. Finaler Live-Smoke-Test gegen einen frischen `uvicorn`-Prozess bestätigt alle drei blockierenden Fixes end-to-end (422 für falschen Code, 429 nach 5 Fehlversuchen, Replay-Code nach Enrollment liefert 401, ein nach dem nächsten Zeitschritt generierter frischer Code liefert erfolgreich eine Session). Nächster Schritt laut Plan: abschliessender `/code-review high`-Lauf auf dem finalen Diff, verbleibende Funde fixen, dann Commit/Push/PR/CI-Watch/Merge für `feat/webapp-mfa-totp`. |
| 2026-12-17 | Phase 3b "MFA/TOTP", abschliessender `/code-review high`-Lauf (letzter Schritt vor Commit, auf dem tatsächlichen Branch-Diff) | `/code-review high` (automatisiert, 4 Findings); Claude verifizierte/fixte alle 4 | **4 Findings, alle real:** (1) **TOCTOU zwischen geprüftem und aktiviertem Secret:** `api/mfa.py`s `enroll_verify` las `user = auth_db.get_user_by_id(...)` (eine einfache, nicht-transaktionale `SELECT`) VOR dem eigentlichen atomaren Lockout-Block, und `totp.verify_pending_code`/`verify_active_code` prüften den eingereichten Code gegen den so VORAB eingelesenen (potenziell veralteten) `totp_pending_secret`/`totp_secret`-Wert -- während `auth_db.complete_totp_enrollment`s spätere `UPDATE ... SET totp_secret = totp_pending_secret` erst zum COMMIT-Zeitpunkt den dann LIVE in der Spalte stehenden Wert kopierte. Ein zweiter, gleichzeitiger `enroll/start`-Aufruf (erfordert das aktuelle Passwort -- selbes Konto, z. B. ein zweiter offener Tab, oder ein Angreifer, der das Passwort bereits kennt) hätte zwischen diesen beiden Zeitpunkten eine ANDERE Pending-Secret committen können, wodurch eine Einrichtung mit einem Secret abgeschlossen worden wäre, dessen Besitz nie tatsächlich nachgewiesen wurde. Dasselbe Lese-vor-Transaktion-Muster betraf `disable()`/`regenerate_backup_codes()` über `totp_secret`, dort ohne vergleichbare "Aktivierung" aber mit derselben strukturellen Schwäche. (2) `price-service-ui/src/pages/Login.jsx`s `handleMfaSubmit` fing JEDEN Fehler unterschiedslos und zeigte immer "ungültiger Code" -- auch bei einem reinen Netzwerkfehler/Timeout/5xx ganz ohne `err.response` (keine echte Code-Prüfung durch den Server überhaupt stattgefunden), exakt dieselbe Fehlerklasse, gegen die das bereits etablierte Muster in `handleSubmit` direkt darüber (und in früheren Phasen) bewusst absichert. (3) `price-service-ui/src/components/MfaSettings.jsx`s `handleDisable` zeigte nach erfolgreichem Deaktivieren gar keine Bestätigung -- einziges sichtbares Zeichen war der lautlos zurückspringende Button; zusätzlich waren die i18n-Schlüssel `mfa.disabled` und `mfa.navLabel` in allen 4 Sprachdateien angelegt, aber im Code nirgends referenziert (totes Markup). (4) `api/mfa.py`s `enroll_start` und `disable` duplizierten denselben zweizeiligen Passwort-Check (`_verify_password(body.current_password, current_user["password_hash"])` + 400) statt eines gemeinsamen Helpers. | **Alle 4 gefixt.** (1) gefixt, strukturell statt punktuell: `totp.verify_pending_code`/`verify_active_code` nehmen jetzt nur noch eine `user_id` entgegen (keinen vorab gelesenen User-Dict mehr) und lesen die Secret-Spalte selbst FRISCH, als allererste Anweisung INNERHALB der von `auth_db.attempt_totp_verification` gehaltenen `BEGIN IMMEDIATE`-Transaktion -- SQLites eigene Schreibsperre verhindert dadurch strukturell, dass irgendein zweiter Schreiber zwischen diesem Lesen und der Aktivierung dazwischenfunkt. `attempt_totp_verification` bekam dafür einen neuen `on_success`-Callback-Parameter, der INNERHALB derselben Transaktion läuft, bevor committet wird; `complete_totp_enrollment` verliert dafür seine eigene `BEGIN IMMEDIATE`/`COMMIT`-Klammer (läuft jetzt ausschliesslich als dieser Callback, SQLite erlaubt keine verschachtelten Transaktionen -- selbes Muster wie zuvor schon bei `record_totp_step_if_new`). Neuer Regressionstest `test_enroll_verify_cannot_activate_a_secret_different_from_the_one_verified` (zwei echte Threads über `threading.Barrier`, einer verifiziert, der andere versucht gleichzeitig ein zweites `enroll/start` -- Assertion: falls die Einrichtung durchläuft, MUSS das aktivierte Secret exakt das geprüfte sein, nie ein zwischenzeitlich getauschtes; deterministisch grün dank SQLites Sperre, nicht auf Timing angewiesen). (2) gefixt: `handleMfaSubmit`s `catch` prüft jetzt `err.response?.status === 401` explizit -- nur dann die spezifische "ungültiger Code"-Meldung, sonst dieselbe generische Fehlermeldung wie `handleSubmit`s eigener Default-Zweig; neuer Test mit einem reinen `Error`-Objekt ohne `response` bestätigt die generische Meldung. (3) gefixt: neuer `notice`-State in `MfaSettings.jsx`, gesetzt nach erfolgreichem `handleDisable` auf `mfa.disabled`, angezeigt im Idle-Modus, automatisch geleert beim Öffnen eines anderen Modus (neue `openMode()`-Hilfsfunktion); `mfa.navLabel` (nirgends referenziert, keine Nav-Verlinkung für MFA in dieser Phase geplant) aus allen 4 Sprachdateien entfernt, `mfa.disabled` jetzt tatsächlich verwendet. Neuer Test prüft die Bestätigungsmeldung nach Disable. (4) gefixt: neue `_require_current_password(current_user, current_password)` in `api/mfa.py`, von `enroll_start` und `disable` gemeinsam genutzt. **126 Backend- + 93 Frontend-Tests grün** (Backend erneut per `discover -s . -p "test_*.py"` in der aus `requirements.txt` gebauten venv verifiziert, Pylint weiterhin 10.00/10 auf allen geänderten Dateien), Lint/Prettier/depcruise sauber. Finaler Live-Smoke-Test gegen einen frischen `uvicorn`-Prozess bestätigt den TOCTOU-Fix end-to-end nicht-regressiv (voller Enrollment-Flow inkl. Anti-Replay-Ablehnung des wiederverwendeten Codes weiterhin korrekt, Login mit klein geschriebenem/mit Leerzeichen versehenem Backup-Code weiterhin erfolgreich, Disable weiterhin erfolgreich mit sofortiger `totp_enabled=0`/`totp_secret=NULL`-Bestätigung in der DB). Nächster Schritt: Commit/Push/PR/CI-Watch/Merge für `feat/webapp-mfa-totp`, danach Phase 3c von `origin/master` branchen. |
| 2026-12-17 | Phase 3a "Admin-Fundament", abschliessender `/code-review high`-Lauf (letzter Schritt vor Commit, auf dem tatsächlichen Branch-Diff) | `/code-review high` (automatisiert, 9 Findings); Claude verifizierte/fixte 6 davon, 3 als akzeptiertes Risiko dokumentiert | **9 Findings, alle real, unterschiedlichen Gewichts:** (1) `user_id` war ein unbeschränkter `int`-Pfad-Parameter -- ein Wert ausserhalb von SQLites 64-Bit-Integer-Bereich löste beim Binden als Query-Parameter einen `OverflowError` aus, der keine `sqlite3.Error`-Unterklasse ist und von `with_conn`s `except`-Klausel nicht gefangen wird -- unbehandelter 500 statt sauberem 404/422, empirisch gegen einen echten `TestClient` verifiziert. (2) `AdminUsers.jsx`s `pendingId` war ein einzelner Skalar statt einer Menge pro Zeile -- eine Aktion auf Zeile B entsperrte die Buttons einer ANDEREN, noch laufenden Aktion auf Zeile A, sobald B gestartet wurde (der Doppelklick-Schutz griff dann zeilenübergreifend nicht mehr; Konsequenz mild, da ein doppeltes Lock-PATCH idempotent ist und ein doppeltes Delete ohnehin auf den bestehenden 409-Guard trifft, aber der Mechanismus war real). (3) `get_current_user` rief `touch_last_seen` bei JEDEM authentifizierten Request auf, auch auf dem No-Op-Pfad (ca. 59 von 60 Aufrufen) -- obwohl die bereits geladene Session-Zeile `last_seen_at` längst enthält; ein No-Op-`UPDATE` nimmt trotzdem SQLites Schreibsperre, um sein eigenes `WHERE` auszuwerten. (4) `list_users`s angezeigtes `last_seen_at` ist ein `MAX` über ALLE Sessions unabhängig von `revoked_at`, während `is_online`/`has_active_session` beide auf `revoked_at IS NULL` filtern -- nach einem Sperren/Löschen kann dieselbe Zeile einen aktuellen `last_seen_at`-Zeitstempel neben `is_online=false` zeigen. (5) `list_users` fragt pro zurückgegebener Nutzerzeile drei unindizierte korrelierte Subqueries gegen `sessions` ab, ohne Index auf `sessions.user_id` -- bei jedem Admin-Listen-Aufruf UND jeder einzelnen Sperr-/Entsperr-/Lösch-Aktion. (6) `migrate_schema` führt auf JEDER Verbindung zwei `PRAGMA table_info`-Abfragen aus, ohne billigen Gate-Check (z. B. `PRAGMA user_version`), um die Prüfung nach der ersten erfolgreichen Migration zu überspringen. (7) `set_locked` und `soft_delete_user` duplizierten ein fast identisches Transaktions-Skelett (`BEGIN IMMEDIATE`/Laden/404-falls-None/409-falls-Admin/409-falls-bereits-gelöscht/`COMMIT`/`except`-`ROLLBACK`) nahezu wortgleich. (8) `AdminUsers.jsx`s `handleSessionDead` duplizierte exakt das in `Profile.jsx` bereits etablierte Forced-Logout-Muster (try `logout()`, catch `clearSession()`, dann `navigate("/login")`). (9) `with_conn`s `conn.close()` umschliesst nur den `try`-Block um `fn(conn)`, nicht den vorangehenden `_conn()`-Aufruf -- ein `sqlite3.Error` innerhalb von `migrate_schema` nach dem Öffnen der Verbindung lässt diese von diesem Code nicht explizit geschlossen (verlässt sich auf CPythons Refcount-GC); vom Review selbst als niedrige Schwere eingestuft, kein beobachtetes Leck. | **6 von 9 gefixt, 3 als akzeptiertes Risiko dokumentiert statt behoben.** (1) gefixt: `api/admin.py` begrenzt `user_id` jetzt über `Path(ge=1, le=9223372036854775807)` (SQLites Integer-Maximum) -- ein zu grosser Wert liefert jetzt sauber 422, mit Rot/Grün-Check (Grenze testweise entfernt → derselbe `OverflowError` reproduziert, dann wiederhergestellt) und neuem Test. (2) gefixt: `pendingId` zu `pendingIds` (ein `Set`) umgebaut, mit neuem Regressionstest (`"starting an action on one row does not re-enable another row's buttons mid-flight"`, rot/grün verifiziert: Skalar-Version testweise wiederhergestellt → Test schlägt wie erwartet fehl). (3) gefixt: neue `auth_db.is_last_seen_stale()` prüft die bereits geladene Session-Zeile in Python, BEVOR `touch_last_seen` überhaupt aufgerufen wird -- der No-Op-Pfad führt jetzt gar kein `UPDATE` mehr aus, nicht nur ein durch die eigene `WHERE`-Klausel wirkungsloses; neuer Test (`test_touch_last_seen_is_skipped_when_last_seen_is_already_fresh`, rot/grün verifiziert), bestehender Wiring-Test-Kommentar präzisiert (nicht umbenannt). **Advisor-Nachtrag direkt im Anschluss an diesen Fix:** `test_touch_last_seen_failure_does_not_break_the_request` war dadurch unbemerkt wirkungslos geworden -- nach dem Login ist `last_seen_at` frisch, `is_last_seen_stale()` liefert `False`, das gepatchte `failing_touch` wurde nie aufgerufen (derselbe Aufbau wie der neue Skip-Test oben bewies das: `calls == []`). Gefixt durch `self._set_last_seen(..., seconds_ago=10*60)` vor dem `GET`, jetzt mit eigenem Rot-Check (das umgebende `try/except` testweise entfernt → 503 statt 200, dann wiederhergestellt). (4) **nicht gefixt, dokumentiert:** der genehmigte Plan selbst legt `last_seen_at` explizit als `MAX` über alle Sessions des Users fest (ohne `revoked_at`-Filter), unabhängig von `has_active_session`/`is_online` -- kein Versehen, sondern das spezifizierte Verhalten; dazu ein Kommentar direkt an der `MAX`-Subquery in `auth_db.list_users` ergänzt, damit "dokumentiert" auf den Code selbst zeigt, nicht nur auf diese Zeile hier. (5) gefixt: `CREATE INDEX IF NOT EXISTS idx_sessions_user_id ON sessions(user_id)` zu `_SCHEMA` ergänzt -- läuft wie jede andere `_SCHEMA`-Anweisung über `executescript` auf jeder Verbindung, auch gegen eine alte Phase-2-Datei, ohne eigene Migrations-Logik nötig; neuer Test (`test_creates_session_index_on_an_old_schema_file_too`). (6) **nicht gefixt, dokumentiert:** das wiederholte `PRAGMA table_info` ist Teil des im Plan-Dokument selbst so festgelegten Doppel-Check-Locking-Designs (ausserhalb jeder Transaktion, bewusst billig) -- ein zusätzliches `user_version`-Gate wäre eine über den Plan hinausgehende Optimierung mit eigenem Korrektheitsrisiko (Version müsste exakt im selben Moment wie die letzte `ALTER TABLE` committet werden); als akzeptierter, im Plan selbst schon einkalkulierter Kostenpunkt belassen. (7) gefixt: neue `_get_lockable_user_or_raise(conn, user_id, action)` fasst die drei Guard-Checks (404/409-Admin/409-bereits-gelöscht) zusammen, von `set_locked` und `soft_delete_user` gemeinsam genutzt, `action`-Parameter variiert nur den 409-Text; bestehende Tests (prüfen nur Status-Codes, keine Detail-Texte) bleiben unverändert grün. (8) gefixt: neuer Hook `useForceLogout()` (`src/auth/useForceLogout.js`) kapselt das Forced-Logout-Muster, jetzt von `Profile.jsx` UND `AdminUsers.jsx` gemeinsam genutzt. (9) **nicht gefixt, dokumentiert:** vom Review selbst als niedrige Schwere ohne beobachtetes Leck eingestuft (`migrate_schema`s eigenes `ROLLBACK` gibt die DB-Sperre bereits frei, bevor die Exception nach aussen dringt; CPythons Refcounting schliesst die verwaiste Connection praktisch sofort) -- eine Restrukturierung der Connection-Lifecycle-Verantwortung in `with_conn`/`_conn()` dafür wäre ein grösserer Eingriff als dieser PR rechtfertigt; als akzeptiertes Restrisiko belassen. **99 Backend- + 73 Frontend-Tests grün** (Backend erneut per `discover -s . -p "test_*.py"` sowie Pylint 10.00/10 auf allen geänderten Dateien verifiziert), Lint/Prettier/depcruise sauber. Finaler Live-Smoke-Test gegen einen frischen `uvicorn`-Prozess bestätigt Fix (1) end-to-end über HTTP (422 für `user_id` ausserhalb des SQLite-Bereichs) und zeigt keine Regression im normalen Sperren/Entsperren/Löschen-Flow sowie bei `is_online`/`has_active_session` -- Fix (2) ist reiner React-State und dort nicht beobachtbar (abgedeckt durch den neuen Component-Test), Fix (3)s No-Op-Skip ist über HTTP ebenfalls nicht sichtbar (abgedeckt durch die beiden neuen `touch_last_seen`-Tests). Nächster Schritt laut Plan: Commit/Push/PR/CI-Watch/Merge für `feat/webapp-admin-foundation`. |
| 2026-12-17 | Gate G0 für Stufe 5 (Phase-3c-Scope), vor Phase 3c "Search-Log + Aktivitätshistorie + Admin-Aktions-Log" | Claude (laut genehmigtem Plan, siehe Plan-Dokument) | Stufe 5's bestehende 5.3-Beschreibung ("Audit-Log: jeder Request mit Key/IP/Endpoint/Resultgrösse") ist breiter als das, was Phase 3c tatsächlich umsetzt (nur `/v1/search`, nur Session-Aktivität, nur Admin-Aktionen) -- ohne explizite Abgrenzung würde "Stufe 5 umgesetzt" fälschlich suggerieren, dass die volle Vision erledigt ist. Ausserdem: Retention (90 Tage) und IP-Speicherung (maskiert bei `search_log`, voll bei `admin_action_log`) waren bereits in einer früheren Advisor-Runde des Plans entschieden, aber noch nicht in diesem Dokument selbst (nur im Plan-Dokument) festgehalten. | Scope-Abgrenzung (3 neue Tabellen statt "jeder Request") und die Retention-/IP-Entscheidung direkt unter 5.3 ergänzt, inkl. Begründung ("berechtigtes Interesse", keine ToS-Versionsänderung nötig); §1a um eine eigene Stufe-5-Zeile ergänzt (🟡, nicht ✅ -- die volle 5.3-Vision bleibt offen). Gate G0 für den Phase-3c-Scope damit erfüllt, vor dem ersten Zeilen-Code dieser Phase. |
| 2026-12-17 | Phase 3c "Search-Log/Aktivitätshistorie/Admin-Aktions-Log", `advisor()`-Runde nach vollständiger Implementierung (Backend + Frontend), vor `/code-review high` | `advisor` (1 Durchgang auf dem vollständigen Chat-Verlauf inkl. aller Implementierungs-Schritte); Claude verifizierte/fixte jeden Fund | **3 echte Bugs, plus mehrere unterdotierte Tests und Doku-Lücken:** (1) `AdminUsers.jsx`s neuer "Verlauf"-Toggle hatte ein Stale-Response-Rennen -- Klick auf Zeile A, dann auf Zeile B vor Auflösung von A's Fetch, liess A's später eintreffende Antwort (fremde Sessions/IPs/User-Agents) unter Zeile B rendern, da `historySessions`/`historyError` nur EINEN gemeinsamen State ohne Zuordnung zur ursprünglich angefragten Zeile hielten. (2) `GET /v1/admin/users/{id}/sessions` lieferte die komplette `session_activity`-Historie pro Session ungedeckelt zurück -- bei `TOUCH_LAST_SEEN_THROTTLE_SECONDS=60` kann eine durchgehend aktive Session über die vollen 90 Tage Retention bis zu ~130.000 Zeitstempel ansammeln; die UI reihte diese zusätzlich ungekürzt mit Komma aneinander. (3) `list_admin_action_log`/`AdminActionLogEntry`/`AdminAuditLog.jsx` zeigten nur nackte `actor_user_id`/`target_user_id` -- ohne begleitende E-Mail aus `AdminUsers.jsx` kann ein Admin nicht erkennen, wer hinter einer ID steckt. **Testqualität:** vier der ursprünglich geschriebenen `test_admin_logs.py`-Fälle bestanden auch mit der jeweils getesteten Eigenschaft faktisch entfernt (falsch-positiv grün): die Masked-IP- und die Truncation-Prüfung nutzten Starlettes `TestClient`-Default-Pseudo-Host ("testclient", keine erkennbare IPv4/IPv6-Form) bzw. einen bereits auf 200 Zeichen vorbegrenzten Request (die API-seitige `max_length=200`-Grenze griff zuerst, nie die DB-seitige Kappung selbst); der Prune-Start-Test prüfte nur "App bootet", nie dass tatsächlich etwas gelöscht wurde; der Sortier-Test für `session_activity` hatte nie mehr als einen Tick pro Session, sodass eine fehlende `ORDER BY` unbemerkt geblieben wäre. Ausserdem fehlten: 403-Tests für einen eingeloggten Nicht-Admin auf allen drei neuen `GET`-Endpoints (nur 401 ungetestet geprüft), ein Rollback-Test für `admin_action_log` auf dem Lösch-Pfad (nur der Sperr-Pfad war abgedeckt), sowie Prune-Abdeckung für `session_activity`/`admin_action_log` (nur `search_log` war getestet). `test_admin_logs.py`s eigenes `setUp`/`tearDown` sicherte `auth_db.AUTH_DB_PATH`/`db.DB_PATH` zudem nie und restaurierte sie nie -- Konvention aus den übrigen Testdateien an dieser Stelle verfehlt. Kleinere Doku-Lücken: `user_id` in `search_log` ist HEUTE immer `NULL` (keine Identität am anonymen `/v1/search`), nicht nur "meist", wie der Plan-Wortlaut suggerierte; `SearchPanel.jsx` debounced Tastatureingaben (300 ms) und sendet dabei jeden Zwischenstand als eigenen Request, `search_log` enthält deshalb auch Präfixe, nicht nur final abgeschickte Suchen -- bis dahin nirgends festgehalten; kein Hinweis, dass der Browser-Klick-Durchlauf (Verifikationsschritt) in dieser Umgebung nicht verfügbar war. | **Alle 3 Bugs gefixt, alle Testlücken geschlossen.** (1) gefixt: neuer `historyRequestIdRef` (per `useRef`) hält die zuletzt angefragte Zeilen-ID fest -- eine Antwort wird nur noch übernommen, wenn die Ref zum Zeitpunkt der Auflösung noch mit der beim Request-Start erfassten ID übereinstimmt; neuer Regressionstest (`AdminUsers.test.jsx`, zwei Zeilen, eine mit künstlich verzögerter, eine mit sofort auflösender Antwort -- die spätere, verzögerte Antwort darf die bereits angezeigte zweite Zeile nie überschreiben). Dabei auch `AdminUsers.jsx`s eigene, bis dahin duplizierte `formatLastSeen` entfernt und durch den für `AdminSearchLog.jsx`/`AdminAuditLog.jsx` ohnehin schon existierenden gemeinsamen `lib/adminFormat.js`-Helper ersetzt. (2) gefixt: `auth_db.list_user_sessions` deckelt jede Session jetzt serverseitig per SQL-Window-Funktion (`ROW_NUMBER() OVER (PARTITION BY session_id ...)`) auf die jeweils letzten `MAX_ACTIVITY_PER_SESSION=20` Einträge, statt alles zu laden und in Python zu kappen; `AdminUsers.jsx`s Aktivitäts-Zelle zeigt jetzt "N Einträge, erster – letzter Zeitpunkt" (`admin.activitySummary`, alle 4 Sprachdateien) statt einer potenziell seitenlangen, Komma-getrennten Liste. Neuer Test `test_sessions_endpoint_caps_activity_at_the_most_recent_entries` (mehr als der Cap eingefügt, prüft Anzahl UND dass die NEUESTEN, nicht die ältesten, erhalten bleiben). (3) gefixt: `list_admin_action_log` joint jetzt `actor_email`/`target_email` aus `users` (LEFT JOIN, toleriert ein fehlendes Users-Row defensiv), `AdminActionLogEntry`/`get_audit_log`/`AdminAuditLog.jsx` entsprechend erweitert -- die Tabelle zeigt jetzt E-Mails statt nackter IDs (Fallback auf die ID nur falls die E-Mail fehlt). Testqualität: `test_search_writes_a_masked_search_log_entry`/`test_search_truncates_an_overlong_query_before_logging` nutzen jetzt einen `TestClient(main.app, client=("203.0.113.42", 50000))` bzw. rufen `auth_db.record_search` direkt mit einem 500-Zeichen-String auf; `test_prune_runs_once_at_api_startup_without_breaking_it` sät jetzt eine bereits abgelaufene Zeile vor dem Lifespan-Start und prüft deren Verschwinden danach; der Sortier-Test für `session_activity` fügt jetzt drei Einträge absichtlich AUSSER DER REIHE ein und prüft die vom Endpoint zurückgegebene chronologische Reihenfolge. Neue Tests: `test_search_log_endpoint_rejects_a_logged_in_non_admin`, `test_sessions_endpoint_rejects_a_logged_in_non_admin`, `test_audit_log_endpoint_rejects_a_logged_in_non_admin` (403, über einen neuen `_plain_client()`-Helper), `test_delete_rollback_also_rolls_back_the_admin_action_log_entry` (mirrors den bestehenden Lock-Rollback-Test für den Lösch-Pfad), `test_prune_also_covers_session_activity_and_admin_action_log`. `test_admin_logs.py`s `setUp`/`tearDown` sichert/restauriert jetzt `auth_db.AUTH_DB_PATH`/`db.DB_PATH`, Konvention-konform mit den übrigen Testdateien. Doku: Gate-G0-Abschnitt um die `user_id`-Präzisierung, die Debounce-/Präfix-Eigenschaft von `search_log`, die `MAX_ACTIVITY_PER_SESSION`-Skalierungsgrenze sowie eine explizite Notiz zur nicht möglichen Browser-Verifikation ergänzt; STRIDE-Matrix um eine neue Zeile für die drei neuen `GET /v1/admin/*`-Endpoints sowie eine aktualisierte Repudiation-Zelle für `/v1/search` ergänzt; die Phase-3a-STRIDE-Zelle, die das Audit-Log noch als offen auswies, auf "geschlossen" aktualisiert; §1a-Zeile präzisiert. **155 Backend- (vorher 149, +6 durch die neuen/gestärkten Tests) + 106 Frontend-Tests (vorher 105, +1 Race-Regressionstest) grün** (Backend zusätzlich in der aus `requirements.txt` gebauten venv per `discover -s . -p "test_*.py"` verifiziert, Pylint 10.00/10 mit `--rcfile=../.github/linters/.python-lint` auf allen geänderten/neuen API-Dateien), Lint/Prettier/depcruise sauber. Live-Smoke-Test gegen einen echten `uvicorn`-Prozess (Register/Login als erster = Admin, `/v1/search` befüllt `search_log` mit maskierter IP, Sperren eines Nutzers befüllt `audit-log` mit voller IP + korrektem Actor/Target, `GET /v1/admin/users/{id}/sessions` liefert die eigene Session samt leerer Aktivität) bestätigt den vollständigen Endpoint-Flow. **Browser-Klick-Durchlauf (Verifikationsschritt) nicht möglich:** weder `chromium-cli` noch Playwright in dieser Umgebung installiert (geprüft, nicht angenommen; eine Installation als zu schwergewichtig für diese Verifikation eingeschätzt, wie bereits in Phase 2 dokumentiert) -- ersatzweise `npm run build` einmal real durchgeführt (baut durch) und der Vite-Dev-Server gegen alle drei neuen Routen sowie die neuen JSX-Module per `curl` angefragt (200, keine Transform-Fehler), zusammen mit den 106 jsdom-basierten Component-Tests (inkl. echter Klick-/Toggle-/Pagination-Interaktion über Testing Library) als Ersatz für das tatsächliche Rendering im Browser. Nächster Schritt laut Plan: abschliessender `/code-review high`-Lauf auf dem finalen Diff, verbleibende Funde fixen, dann Commit/Push/PR/CI-Watch/Merge für `feat/webapp-search-log-audit`. |
| 2026-12-17 | Phase 3c, `/code-review high` auf dem finalen Diff (letzter Schritt vor Commit/PR laut Plan) | `/code-review high` (Subagent-Fork, voller Chat-Verlauf inkl. der bereits gefixten `advisor()`-Runde oben) | **10 Funde, davon 2 echte Sicherheits-/Korrektheitsbugs:** (1) `totp.py`s `_verify_live_totp` verglich den eingereichten Code via `hmac.compare_digest(expected, submitted_code)` mit `submitted_code` als rohem `str` -- bei nicht-ASCII-Eingabe (z.B. Vollbreiten-Ziffern) wirft `compare_digest` für zwei `str`-Argumente ein `TypeError` statt eines einfachen Nicht-Gleich, und zwar BEVOR `attempt_totp_verification`s Fehlversuch-Buchführung läuft -- ein ungefangener 500 UND eine Umgehung des TOTP-Lockout-Zählers (beliebig viele kostenlose Versuche über malformed Input). (2) `list_admin_action_log` joinete `actor_email`/`target_email` live gegen die aktuelle `users`-Tabelle (aus der vorherigen `advisor()`-Runde, s. Zeile oben) -- fachlich falsch für ein Append-only-Audit-Log: `soft_delete_user` überschreibt `users.email` mit der Anonymisierungs-Platzhalteradresse, wodurch JEDE historische Audit-Zeile zu diesem Nutzer (nicht nur die Lösch-Aktion selbst) rückwirkend die Platzhalteradresse statt der echten E-Mail zum Zeitpunkt der jeweiligen Aktion zeigte, sobald der Nutzer später gelöscht wird. **1 echtes, geringer eingestuftes Problem:** (3) `record_search`s best-effort-Schreibzugriff lief über `auth_db._conn()`s Standard-`busy_timeout=5000`ms -- eine gleichzeitige, kontendierte Admin-Transaktion (Lock/Delete/Login) liess den ÖFFENTLICHEN, unauthentifizierten `/v1/search`-Endpoint selbst bis zu 5 Sekunden lang blockieren, nicht nur das Risiko eines (ohnehin abgefangenen) Fehlers eingehen -- das bestehende `try/except` um den Schreibzugriff fängt nur die Exception ab, nicht das vorangehende Warten. **1 bestätigte Frontend/Backend-Diskrepanz:** (4) `SearchPanel.jsx`s Sucheingabe hatte kein `maxLength`, obwohl das Backend (aus der vorherigen Runde) bereits `max_length=200` auf `q` erzwingt -- Regression gegenüber der bestehenden Konvention clientseitiger `maxLength`-Hinweise (z.B. Passwortfelder in `Register.jsx`/`Profile.jsx`). **1 bestätigtes Nebenläufigkeits-Race:** (5) `record_session_activity`s neuer `INSERT` (aus der vorherigen Runde) war unbedingt -- die Staleness-Prüfung selbst lief einmal pro Request in Python AUSSERHALB jeder Transaktion/jedes Locks, sodass mehrere gleichzeitige Requests auf derselben veralteten Session alle die Prüfung bestehen konnten, bevor einer von ihnen schrieb, und dadurch mehrere `session_activity`-Zeilen für denselben Tick erzeugten. **5 Code-Qualitäts-/Duplizierungs-Funde:** (6) `AdminSearchLog.jsx`/`AdminAuditLog.jsx` fast identisch (Lade-/Paginierungs-/Fehlerzustand + zugehöriger `useEffect`), nur Spalten/Fetch-Funktion unterschiedlich. (7) der admin-Rollen-Gate (`if (loading) return null; if (!user) return <Navigate to="/login" .../>; if (user.role !== "admin") return <Navigate to="/search" .../>;`) dreifach wortgleich dupliziert (`AdminUsers.jsx`, `AdminSearchLog.jsx`, `AdminAuditLog.jsx`) -- ironisch, da dieselbe PR bereits `useForceLogout.js` als gemeinsamen Hook aus genau diesem Duplizierungs-Grund extrahiert hatte, das eigene Muster aber nicht auf den neuen Code angewendet wurde. (8) `request.client.host if request.client else None` viermal eigenständig reimplementiert (`admin.py`s `_client_ip`, zweimal inline in `auth.py`, einmal inline in `routes.py`). (9) `main.py`s `lifespan` rief `auth_db.with_conn(auth_db.prune_old_logs)` SYNCHRON innerhalb der `async def`-Funktion auf -- ein blockierender `sqlite3`-Aufruf im Event-Loop blockiert damit den gesamten Loop (jeden gleichzeitigen Request) für die Dauer des Prune-Laufs, nicht nur den Start selbst. (10) `migrate_schema`s Spaltennamen sind strukturell doppelt gelistet (einmal im billigen `missing_columns()`-Check, einmal im `ALTER TABLE`-Block) -- vorbestehendes Muster aus Phase 2/3a/3b, von 3c nicht verschärft (3c fügt nur neue, eigenständige Tabellen hinzu, keine neuen Spalten über `ALTER TABLE`). | **9 von 10 Funden gefixt, 1 bewusst als akzeptierte Altlast dokumentiert (keine Code-Änderung).** (1) gefixt: `expected`/`normalized` werden vor dem Vergleich beide zu `bytes` encodiert (`hmac.compare_digest` wirft nie für zwei `bytes`-Argumente, unabhängig vom Inhalt); neuer Regressionstest `test_mfa_verify_with_non_ascii_code_is_401_not_500` (Vollbreiten-Ziffern als Code, erwartet sauberes 401 statt 500). (2) gefixt: `admin_action_log` bekommt zwei neue, eigene Spalten `actor_email`/`target_email`, befüllt von `record_admin_action` zum Schreibzeitpunkt als Snapshot -- `target_email` wird dabei vom jeweiligen Aufrufer (`set_locked`/`soft_delete_user`) aus der VOR der Mutation bereits geladenen Nutzerzeile übergeben (für `soft_delete_user` entscheidend: diese Zeile wird VOR dem `UPDATE users SET email=<Platzhalter>...` gelesen), `actor_email` wird frisch innerhalb derselben Funktion nachgeschlagen (unkritisch, da der Admin nie das eigene Ziel sein kann). `list_admin_action_log` liest beide Spalten jetzt direkt, kein `LEFT JOIN` mehr gegen `users`. Neuer Regressionstest `test_deleting_a_user_does_not_retroactively_rewrite_their_earlier_audit_rows` (Sperren→Entsperren→Löschen, prüft dass alle drei historischen Zeilen weiterhin die echte Original-E-Mail zeigen, inkl. der Lösch-Zeile selbst). (3) gefixt: `with_conn`/`_conn` bekommen einen neuen `busy_timeout_ms`-Parameter (Default weiterhin 5000ms für jeden normalen Aufrufer); `routes.py`s `record_search`-Aufruf übergibt `busy_timeout_ms=200` -- ein kontendierter Schreibzugriff schlägt jetzt sofort fehl (vom bestehenden `try/except` ohnehin abgefangen) statt zu blockieren. Neuer Regressionstest `test_search_does_not_stall_while_the_auth_db_is_write_locked` (hält den Schreib-Lock aus einem zweiten Thread für die Dauer des Suchaufrufs, misst die Antwortzeit, erwartet deutlich unter 1s statt der vollen 5s) -- rot/grün verifiziert (mit dem alten Default-Timeout lieferte derselbe Test tatsächlich ≈5.1s). (4) gefixt: `maxLength={200}` auf `SearchPanel.jsx`s Sucheingabe ergänzt, neuer Test `caps the search input at the same length the backend enforces`. (5) gefixt: `record_session_activity`s `INSERT` ist jetzt ein einzelnes `INSERT ... SELECT ... WHERE NOT EXISTS (...)`, exakt nach demselben Einzelstatement-Idempotenz-Muster wie `touch_last_seen`s eigenes `UPDATE ... WHERE`. Neuer Regressionstest `test_concurrent_requests_on_a_stale_session_insert_only_one_activity_row` (8 parallele Threads gegen dieselbe veraltete Session, erwartet genau 1 Zeile) -- rot/grün verifiziert (ohne die `WHERE NOT EXISTS`-Bedingung lieferte derselbe Test wiederholt 2-3 Zeilen). (6) gefixt: neuer gemeinsamer Hook `lib/usePaginatedAdminLog.js` kapselt Lade-/Paginierungs-/Fehlerzustand + `useEffect`, beide Seiten behalten nur noch ihre jeweils unterschiedlichen Spalten/Zeilen-Templates. (7) gefixt: neue gemeinsame Komponente `auth/AdminGate.jsx` kapselt die drei Redirect-Zeilen, alle drei Seiten nutzen sie jetzt statt eigener Kopien. (8) gefixt: neue gemeinsame Funktion `client_ip(request)` in `auth.py`, importiert von `admin.py`/`routes.py`; `admin.py`s eigene `_client_ip` entfernt, beide Inline-Stellen in `auth.py` selbst ebenfalls auf die neue Funktion umgestellt. (9) gefixt: `await asyncio.to_thread(auth_db.with_conn, auth_db.prune_old_logs)` statt eines direkten synchronen Aufrufs. (10) **bewusst nicht gefixt, als akzeptierte Altlast dokumentiert**: betrifft ausschliesslich vorbestehenden Code aus Phase 2/3a/3b, der von 3c nicht angefasst/verschärft wird (3c fügt nur `CREATE TABLE IF NOT EXISTS` für komplett neue Tabellen hinzu, keine `ALTER TABLE`-Spalten auf bestehenden Tabellen) -- eine Refaktorierung dieser gemeinsam genutzten, bereits testabgedeckten Funktion ausserhalb des eigentlichen 3c-Scopes hätte unnötiges Risiko für diese PR bedeutet. **159 Backend- (vorher 155, +4 durch die 4 neuen Regressionstests) + 107 Frontend-Tests (vorher 106, +1 `maxLength`-Test) grün**, Pylint erneut 10.00/10 (`--rcfile=../.github/linters/.python-lint`, inkl. einer Korrektur: `record_admin_action` mit 6 statt der von Pylints `R0917` erlaubten 5 positionellen Parameter -- `ip` zu einem reinen Keyword-Parameter gemacht), Lint/Prettier/depcruise erneut sauber, `dist/` neu gebaut. Live-Smoke-Test gegen einen echten `uvicorn`-Prozess wiederholt, diesmal gezielt den E-Mail-Snapshot-Fix prüfend: Sperren→Entsperren→Löschen eines Nutzers, danach `GET /v1/admin/audit-log` zeigt für alle drei historischen Zeilen (inkl. der Lösch-Zeile selbst) weiterhin die echte Original-E-Mail, nie die Anonymisierungs-Platzhalteradresse. **Nach einem `advisor()`-Gegen-Check dieser Fixes** (vor Commit, wie in §7's eigenem Prozess vorgesehen) wurden zwei weitere Punkte nachgezogen, kein neuer Code-Fund: Test (1) prüfte ursprünglich nur den HTTP-Status (401), nicht die eigentlich relevante Sicherheitseigenschaft -- erweitert um eine Assertion, dass `users.totp_failed_attempts` nach dem Versuch tatsächlich auf 1 steht (der Zähler also wirklich mitzählt, nicht nur der Request sauber abgewiesen wird), UND per `Edit`-Tool (nicht per Datei-Backup-Trick wie bei den beiden vorherigen Rot/Grün-Checks dieser Session, wo ein Backup-Fehler den Fix einmal kurzzeitig verwarf) sauber rot verifiziert (Entfernen der beiden `.encode("utf-8")`-Aufrufe reproduziert exakt den ursprünglichen `TypeError`) und wieder grün hergestellt; `grep -n compare_digest api/*.py` bestätigt, dass dies die einzige `compare_digest`-Stelle im Code ist (Backup-Codes werden über Hash-Gleichheit verglichen, nie über `compare_digest`, daher dort keine äquivalente Lücke). Dieser Abschnitt (s.o., "Bewusste Konsequenz...") wurde ergänzt, um explizit festzuhalten, dass der E-Mail-Snapshot-Fix aus (2) eine neue, bewusste Konsequenz hat: die echte E-Mail eines gelöschten Nutzers bleibt bis zu 90 Tage im Klartext in `admin_action_log` erhalten, statt mit der Anonymisierung sofort zu verschwinden -- ohne diese Doku-Ergänzung wäre das nur im Diff sichtbar gewesen, nicht im Security-Konzept selbst. Die `AdminGate`/`usePaginatedAdminLog`-Extraktion (Funde 6/7) wurde ebenfalls nur per jsdom-Tests und Dev-Server-Modul-Transform-Checks verifiziert, kein echter Browser-Durchlauf (gleiche Einschränkung wie schon in der `advisor()`-Runde oben dokumentiert). |
| 2026-12-17 | Phase 3d "Admin-Dashboard/Import-Trigger", `advisor()`-Runde nach vollständiger Implementierung (Backend + Frontend), vor `/code-review high` | `advisor` (1 Durchgang auf dem vollständigen Chat-Verlauf inkl. aller Implementierungs-Schritte); Claude verifizierte/fixte jeden Fund | **3 echte Design-/Korrektheits-Lücken, plus 2 "quick ones" und 1 per Testlauf (nicht per `advisor`) gefundener Frontend-Crash:** (1) `data/build_db.py`s `_record_build_metadata()` schreibt `started_at`/`completed_at` naiv-lokal (`datetime.now().isoformat()`, Mikrosekunden, kein "Z"/Offset) -- fundamental anders als jeder sonstige Zeitstempel in diesem System; das Frontend hätte diese beiden Felder über `formatTimestamp()` laufen lassen, das (fälschlich) UTC annimmt und als Browser-lokale Zeit interpretiert hätte, dann aber trotzdem "UTC" beschriftet -- eine falsche Zeitangabe, stillschweigend falsch gekennzeichnet. (2) der ursprüngliche körperlose `POST /import/trigger` wäre vom Browser NICHT preflighted worden (keine Custom-Header, "simple" Content-Type) -- der einzige `/v1/admin/*`-Schreibzugriff, der sich damit ausschliesslich auf `SameSite=Lax` statt auf CORS-Allowlist+`SameSite=Lax` zusammen verlassen hätte, anders als die bestehende, in `admin.py` selbst dokumentierte Konvention für `PATCH`/`DELETE`. (3) die ursprüngliche Fehlerbehandlung liess bei JEDER fehlgeschlagenen GitHub-Antwort (Status ODER Transportfehler) dieselbe Alternative offen, ohne zwischen "GitHub hat definitiv abgelehnt" und "unklar, ob GitHub den Request je erhalten hat" zu unterscheiden -- ohne diese Trennung hätte ein Admin nach einem falschen/abgelaufenen Token entweder unnötig die vollen 10 Minuten warten müssen oder (schlimmer, falls doch freigegeben) ein Doppel-Dispatch nach einem echten Transport-Timeout riskiert. **Quick ones:** `get_dashboard` öffnete zwei separate Connections gegen die Preis-DB für einen logisch einzelnen Request, statt `db.with_conn`s eigener Konvention (eine Connection pro Request) zu folgen; die STRIDE-Zelle beschrieb die Zählungen noch ungenau als "zwei `COUNT(*)`-Abfragen" statt der tatsächlichen vier plus einem Build-Read. **Per Testlauf gefunden** (nicht durch `advisor` selbst, sondern durch `npm test -- --run`, das direkt im Anschluss an diese Runde lief): `AdminDashboard.jsx` las `user.mfa_enabled` ohne Optional-Chaining -- ein erzwungener Logout (`useForceLogout`s `clearSession()`) setzt `user` im selben Render-Zyklus auf `null`, während `dashboard` noch befüllt ist, wodurch dieser JSX-Zweig weiter konstruiert wird und mit einem `TypeError` crasht. | **Alle 3 Design-Lücken, beide "quick ones" und der Frontend-Crash gefixt.** (1) gefixt: `BuildInfo.started_at`/`completed_at` werden im Frontend als rohe, unformatierte Strings gerendert statt durch `formatTimestamp` zu laufen, mit einem erklärenden i18n-Hinweistext (`admin.dashboard.lastBuild.timeNote`, alle 4 Sprachdateien); Test-Fixtures auf die realistische naiv-lokale Form umgestellt (`'2026-10-01T03:12:07.512394'` statt erfundener `...Z`-Werte), damit der Fix überhaupt scharf getestet wird. (2) gefixt: das Frontend sendet jetzt einen inhaltlich leeren `{}`-Body (zwingt Axios zu `Content-Type: application/json`, keine CORS-"simple" Content-Type, erzwingt den Preflight); STRIDE-Zeile dokumentiert diesen CSRF-Sonderfall explizit. (3) gefixt: `except httpx.HTTPStatusError` (GitHub hat geantwortet -- definitiv, Cooldown freigeben) getrennt von `except httpx.HTTPError` (Transportfehler -- ambig, Cooldown halten); `record_import_trigger_if_not_cooling_down` liefert dafür jetzt `(trigger_id, triggered_at)` statt nur eines Zeitstempels, neue `release_import_trigger_cooldown(conn, trigger_id)`. Quick ones: `get_dashboard` kombiniert beide Preis-DB-Reads jetzt in einem `db.with_conn(lambda conn: (...))`-Aufruf; STRIDE-Zelle auf "vier `COUNT(*)`-Abfragen plus ein Read des letzten Builds" korrigiert. Frontend-Crash gefixt: `user?.mfa_enabled` statt `user.mfa_enabled`, mit erklärendem Inline-Kommentar; alle 115 Frontend-Tests liefen danach wieder grün. Backend erneut 177 Tests grün, Pylint 10.00/10, Prettier/Lint/Tests nach dem JSX-Fix erneut verifiziert. Nächster Schritt laut Plan: abschliessender `/code-review high`-Lauf auf dem finalen Diff, verbleibende Funde fixen, dann Commit/Push/PR/CI-Watch/Merge. |
| 2026-12-22 | Stufe 4.3 (Tarif-abhängige Aggregation) + Stufe 1.2-Teilschritt, ausgelöst durch einen externen Bericht statt eines geplanten Phasen-Starts | Nutzer (leitete den Bericht weiter, forderte sofortigen Start: "wir sollten JETZT mit dem Schutz beginnen"); Claude mass die Lücke zunächst selbst live nach (nicht ungeprüft übernommen), bevor Code geschrieben wurde | Live gegen `https://finewineprice.com` verifiziert, nicht nur aus dem Bericht übernommen: `/v1/wines/{id}/prices?vintage=1982` (Lafite Rothschild) lieferte 1'573 rohe Einzellos-Punkte (exaktes Datum/Preis/Haus/Ort) ohne jede Authentifizierung; `/v1/search` verriet zusätzlich `lot_count: 51216` für den ganzen Wein; 20 identische Requests in Folge alle `200` (kein Rate-Limit); `/v1/docs`+`/v1/openapi.json` (volles Endpoint-Schema) ebenfalls ohne Auth erreichbar; `robots.txt` erlaubte uneingeschränkt alles. Gegenprobe (kein echter Fund): ein vermeintlicher Source-Map-Leak (`/assets/*.js.map` lieferte `200`) entpuppte sich als harmloser SPA-Fallback auf `index.html`, kein echtes Map-File. | **Stufe 4.3 umgesetzt** (Details in Stufe 4.3's eigener Zeile oben: Quartals-/Wochen-/Roh-Tiering nach anonym/registriert/Admin, live gegen Produktionsdaten und im echten Browser über alle drei Tiers verifiziert). **Zusätzlich, unabhängig von D4 schon möglich:** `/v1/docs`/`/v1/redoc`/`/v1/openapi.json` standardmässig deaktiviert (neues `API_DOCS_ENABLED`-Flag, fail-closed); `robots.txt` härtet namentlich bekannte KI-Crawler (GPTBot, CCBot, ClaudeBot, Google-Extended, u.a.) sowie `/v1/*` für alle anderen Crawler aus. **Nicht Teil dieses Fixes** (bewusst als Backlog erfasst statt hier mitgezogen, siehe `docs/backlog.md`): Cloudflare/WAF selbst (D4 weiterhin offen, aber vom Nutzer explizit zur Top-Priorität erklärt), echtes Rate-Limiting (Stufe 3), Subnetz-/Fuzzy-IP-Tracking und kurzlebige Anti-Scraping-Tokens (neue, vom Nutzer selbst vorgeschlagene Ideen, noch nicht in dieses Dokument integriert, nur im Backlog vermerkt), die vom Nutzer mitgelieferten "wilde Ideen" **falsche Preise an Verdächtige** und **Zip-Bomben** wurden geprüft und ausdrücklich verworfen (nicht nur unbearbeitet liegen gelassen): falsche Preise vergiften ohne verlässliche Verdachtserkennung auch echte Kunden und das Produkt selbst ist exakt die Daten, deren Integrität beworben wird — Stufe 5.1/5.2 (Canary-Weine, Wasserzeichen) liefern den gleichen forensischen Nutzen ohne dieses Risiko; Zip-Bomben wirken gegen einen kompetenten Scraper kaum, bergen aber reale Kollateral-/Rechtsrisiken (keine Rechtsberatung, aber ein Rat zur Vorsicht). 384 Backend- + 167 Frontend-Tests grün, Pylint 10.00/10, Lint/Prettier/depcruise sauber. |
| 2026-12-17 | Phase 3d "Admin-Dashboard/Import-Trigger", `/code-review high` auf dem finalen Diff (letzter Schritt vor Commit/PR laut Plan) | `/code-review high` (Subagent-Fork, voller Chat-Verlauf inkl. der bereits gefixten `advisor()`-Runde dieser Phase); Claude verifizierte/fixte alle 5 Funde | **5 Funde, 3 echte Korrektheitsbugs, 2 Qualitäts-/Robustheits-Verbesserungen:** (1) `import_triggers` hatte keine `outcome`-Spalte -- eine Reservierung, deren Dispatch AMBIG blieb (Timeout nach dem `httpx.post`, nicht released, da unklar ob GitHub den Request erhielt), wurde vom Dashboard identisch zu einer tatsächlich bestätigten Annahme angezeigt ("zuletzt ausgelöst von X am Y" ohne jeden Hinweis auf Unsicherheit). (2) in der `except httpx.HTTPStatusError`-Behandlung konnte der verschachtelte `auth_db.with_conn(...)`-Aufruf zum Freigeben der Cooldown-Reservierung selbst ein `HTTPException(503)` werfen (z. B. bei kurzzeitig kontendierter Auth-DB) -- dieses propagierte ungefangen nach aussen und ersetzte den eigentlich beabsichtigten, spezifischeren `HTTPException(502)` auf der nächsten Zeile; der Admin sah einen irreführenden 503 UND die Cooldown-Reservierung blieb bestehen (das `DELETE` committete nie), obwohl GitHub den Fehler bereits eindeutig beantwortet hatte. (3) ein 5xx von GitHub wurde identisch zu einem 4xx als "DEFINITIV: nichts dispatcht" behandelt und löste die Cooldown-Reservierung bedingungslos -- ein 5xx beweist aber nicht, dass GitHub den Dispatch nie angenommen hat (dieselbe epistemische Kategorie, die der Code selbst für reine Transportfehler bereits als "ambig" einstuft und dort bewusst NICHT freigibt); ein sofortiger Retry nach einem fälschlich freigegebenen 5xx hätte einen echten Doppel-Dispatch auslösen können. **2 Qualitäts-Funde:** (4) `_dashboard_counts` führte vier separate sequentielle `COUNT(*)`-Round-Trips aus statt einer einzigen Abfrage mit vier skalaren Sub-Selects. (5) `triggerImport()`s absichtlich leerer `{}`-Body (einzig zum Erzwingen des CORS-Preflights, siehe Tampering-Zelle oben) stand als anonymes Literal direkt am Call-Site -- ein künftiges "Aufräumen" (z. B. zu `axios.post(url, null, ...)`, da der Body inhaltlich wirklich nichts trägt) hätte diesen CSRF-Schutz unbemerkt entfernen können, mit nichts ausser einem Code-Kommentar und einer Test-Assertion als Schutz dagegen. | **Alle 5 gefixt.** (1) gefixt: `import_triggers` bekommt eine neue `outcome`-Spalte (`NULL` bis zur Auflösung, dann `"dispatched"` oder `"ambiguous"`); neue `auth_db.mark_import_trigger_outcome()`, `LastImportTrigger.outcome` im Response-Schema, `AdminDashboard.jsx` zeigt einen eigenen Hinweistext ("Ergebnis nicht bestätigt", alle 4 Sprachdateien), sobald `outcome !== "dispatched"` -- ein unbestätigter Trigger sieht jetzt sichtbar anders aus als ein bestätigter. Neue Tests `test_dashboard_shows_the_last_manual_trigger_after_one` (erweitert um `outcome == "dispatched"`-Assertion), `test_ambiguous_transport_failure_is_502_and_still_consumes_the_cooldown` (erweitert um `outcome == "ambiguous"` nach dem Dashboard-Reload). (2) gefixt: neue `_finalize_trigger_best_effort(trigger_id, outcome)` kapselt das Freigeben/Markieren in einem eigenen `try/except HTTPException`, das einen Fehler hier nur loggt statt ihn den beabsichtigten 502 überschreiben zu lassen; neuer Regressionstest `test_a_failure_finalizing_trigger_bookkeeping_does_not_mask_the_intended_502` (ein präparierter, zählender `auth_db.with_conn`-Ersatz lässt genau den dritten Aufruf innerhalb des Requests scheitern -- Aufruf 1 ist `get_current_user`s eigener Session-Lookup, Aufruf 2 die Cooldown-Reservierung, erst Aufruf 3 der Finalize-Call, den dieser Test eigentlich treffen soll; ein naiverer erster Versuch dieses Tests liess stattdessen Aufruf 2 scheitern und bestand ebenfalls nicht, prüfte damit aber nur, dass ein Fehler in der Reservierung selbst sauber als 503 durchschlägt -- unverändertes, korrektes Bestandsverhalten, kein Fund). Echter Rot/Grün-Check per `Edit`-Tool auf `_finalize_trigger_best_effort`s `except HTTPException:` → `except KeyError:` (lässt `HTTPException(503)` ungefangen durch): liefert damit tatsächlich 503 statt 502 (rot), nach Wiederherstellung wieder 502 (grün, alle 20 Tests dieser Datei bestätigt). (3) gefixt: die `HTTPStatusError`-Behandlung unterscheidet jetzt `status < 500` (definitiv, Cooldown freigeben) von `status >= 500` (ambig, Cooldown halten wie bei einem Transportfehler); neuer Test `test_github_5xx_is_treated_as_ambiguous_not_definitive` (503 von GitHub → sofortiger Retry liefert weiterhin 429, nicht frei). (4) gefixt: `_dashboard_counts` ist jetzt eine einzelne statische Abfrage mit vier skalaren Sub-Selects (`(SELECT COUNT(*) FROM wines) AS wines, ...`) -- weiterhin keine dynamische SQL-Konstruktion (Semgrep-konform), aber nur noch ein Round-Trip statt vier. (5) gefixt: der `{}`-Body ist jetzt eine eigene, kommentierte Modul-Konstante `_FORCE_PREFLIGHT_BODY` statt eines anonymen Literals an der Call-Site -- macht die Absicht für einen künftigen Editor sichtbarer, ohne das Laufzeitverhalten zu ändern (dieselbe `toHaveBeenCalledWith(..., {}, ...)`-Assertion bleibt gültig, da beide strukturell gleich sind). **2 neue + 2 erweiterte Tests in `test_admin_dashboard.py`** (vorher 18, jetzt 20: 2 neue -- 5xx- und Bookkeeping-Regressionstest --, 2 bestehende um `outcome`-Assertions erweitert) + 2 neue Frontend-Tests in `AdminDashboard.test.jsx` (zeigen/verstecken den Unconfirmed-Hinweis je nach `outcome`) -- **179 Backend- + 117 Frontend-Tests grün**, Pylint erneut 10.00/10 (`--rcfile=../.github/linters/.python-lint`), Lint/Prettier/depcruise erneut sauber, `dist/` neu gebaut. STRIDE-Zeile für `/v1/admin/dashboard`+`/v1/admin/import/trigger` (Tampering-/Repudiation-Zellen) entsprechend aktualisiert. **Live-Smoke-Test wiederholt** (der ursprüngliche lief vor diesen 5 Fixes gegen die alte Trigger-Fehlerbehandlung, war also veraltete Evidenz) gegen einen frischen `uvicorn`-Prozess mit NEUEN, leeren Scratchpad-Fixture-Dateien (eine alte Auth-DB hätte `import_triggers` noch ohne die neue `outcome`-Spalte, `CREATE TABLE IF NOT EXISTS` ergänzt diese nicht nachträglich; geprüft, dass unter `api/app_auth.sqlite` -- dem Default-Pfad ohne `AUTH_DB_PATH`-Override -- lokal ohnehin keine Datei existiert, also auch keine Alt-Schema-Migration nötig ist): Register/Login als erster Admin → `GET /dashboard` zeigt die Zählungen über die neue Einzel-Abfrage sowie die naive-lokalen Build-Zeitstempel korrekt als Rohtext → MFA-Enrollment (echtes `pyotp`) → `POST /import/trigger` mit einem bewusst ungültigen Token löst einen ECHTEN Request gegen `api.github.com` aus, das mit einem echten 401 antwortet (`WARNING:root:ingest dispatch rejected by GitHub (status 401)` im Log, zweimal) → Endpoint liefert 502 → **sofortiger Retry liefert ebenfalls 502, nicht 429** (401 ist `< 500`, released die Cooldown-Reservierung jedes Mal neu, exakt wie Fix (3) es vorsieht) → `GET /dashboard` zeigt `last_manual_trigger: null` (die Zeile wurde beide Male komplett gelöscht, nicht nur markiert). **Ehrlich eingegrenzt, was das tatsächlich beweist:** end-to-end bestätigt sind damit Fund (4) (die neue Einzel-Abfrage liefert korrekte Zählungen), der 4xx-Freigabe-Zweig von Fund (2)/(3) über den neuen `_finalize_trigger_best_effort`-Helper (läuft durch, kein 503), sowie dass das neue `outcome`-Spalten-Schema sauber auf einer frischen DB entsteht und ein leeres `import_triggers` den Dashboard-Read nicht bricht -- NICHT bestätigt: kein `outcome`-Wert wurde je geschrieben oder im Dashboard angezeigt (dieser Lauf landete nie im `dispatched`- oder `ambiguous`-Zweig von Fund (1)), und der neue 5xx-Zweig aus Fund (3) lief nie (GitHub antwortete real mit 401, nie mit einem 5xx). Der `dispatched`/`204`-Erfolgspfad, der `ambiguous`-5xx/Transport-Pfad und ein 429 NACH einem echten erfolgreichen Dispatch bleiben weiterhin nur Mock-verifiziert (unveränderte Einschränkung gegenüber der vorherigen Smoke-Test-Runde dieser Phase -- ein echter GitHub-Dispatch gegen das reale Repo würde einen echten `ingest.yml`-Lauf auslösen, bewusst nicht Teil dieser Verifikation). **Nach einem `advisor()`-Gegen-Check dieser Fixes** (vor Commit, wie in §7's eigenem Prozess vorgesehen) wurden drei weitere Punkte nachgezogen, kein neuer Code-Fund: der ursprüngliche Rot/Grün-Beleg für Fix (2) war selbst falsch -- der erste Testaufbau liess versehentlich den FALSCHEN `auth_db.with_conn`-Aufruf scheitern (die Cooldown-Reservierung, Aufruf 2, statt des Finalize-Calls, Aufruf 3), weshalb der ursprünglich beobachtete 503 nur unverändertes, korrektes Bestandsverhalten zeigte, keinen echten Rot-Zustand des Fixes selbst; mit der korrigierten Aufruf-Zählung UND einem echten temporären `except HTTPException:` → `except KeyError:`-Swap wurde der Fix jetzt tatsächlich rot/grün verifiziert (s. o.). Die erste Live-Smoke-Verifikation dieser Zeile überzeichnete ebenfalls, was sie bewies -- oben auf die tatsächlich getesteten Pfade präzisiert (4xx-Zweig, Einzel-Abfrage, leeres `import_triggers`), statt pauschal "Fund (1)/(3)/(4) bestätigt" zu behaupten. Ausserdem: `test_admin_dashboard.py`s `setUp`/`tearDown` sicherte `auth_db.AUTH_DB_PATH`/`db.DB_PATH` nie und restaurierte sie nie -- derselbe Konvention-Fehler, den die 3c-Zeile oben für `test_admin_logs.py` bereits einmal beheben musste, hier erneut übersehen; jetzt nach demselben Save/Restore-Muster gefixt (179 Backend-Tests weiterhin grün, Pylint erneut 10.00/10). Nächster Schritt laut Plan: Commit/Push/PR (inkl. Disclosure dieser verbleibenden Mock-only-Pfade und des Ops-Vorbereitungsschritts `INGEST_TRIGGER_TOKEN`)/CI-Watch/Merge für `feat/webapp-admin-dashboard-import-trigger`, danach separat die Dependabot-`vite`-Warnung untersuchen (ausserhalb des 3b/3c/3d-Scopes). |
| 2026-12-22 | Stufe 3.5 "Teergrube" + Backlog-Tickets 3/4/5, `advisor()`-Runde nach der ersten Implementierung, vor Commit | `advisor` (1 Durchgang auf dem vollständigen Chat-Verlauf); Claude verifizierte/fixte jeden Fund | **8 Funde, teils blockierend:** (1) **Selbst-DoS**: die erste Fassung rief `time.sleep(delay)` aus dem SYNCHRONEN `def`-Routen-Körper von `/search`/`/prices` auf -- hält einen von Starlettes begrenzten Threadpool-Threads (Default-Kapazität ~40) bis zu `_MAX_DELAY_SECONDS` (8s); genug gleichzeitige Über-Schwellenwert-Requests EINES Clients hätten den Pool erschöpft und jeden anderen sync-Endpoint (Login, Admin) mitgelähmt -- exakt die Art Selbstschaden, die die Teergrube verhindern soll, nicht verursachen. (2) **unverifiziert**: ob `client_ip()` in Produktion echte, unterschiedliche Besucher-IPs liefert statt der internen Docker-Adresse. (3) **Schwellenwert zu niedrig**: `_FREE_REQUESTS=20`/60s wird von normalem Browsing (300ms-Debounce + paralleler Multi-Vintage-`Promise.all` in `SearchPanel.jsx`) plausibel überschritten, nicht nur von einem Scraper. (4) **bereits live, widerspricht einer frischen Nutzerentscheidung**: der am selben Tag unter Stufe 1.2 ausgerollte `robots.txt`-Block nennt `ChatGPT-User`/`PerplexityBot` namentlich -- widerspricht der ebenfalls am selben Tag getroffenen Entscheidung, `ai_search`/`ai_user` am Cloudflare-Edge offen zu lassen. (5) **unverifiziert**: ob `finewineprice.com` nach Aktivierung von Bot Fight Mode im echten Browser weiterhin fehlerfrei lädt. (6) **unbelegte Behauptung**: `docs/backlog.md`s "Erledigt"-Abschnitt behauptete ein `cf-cache-status: HIT` nach dem `robots.txt`-Cache-Purge, ohne das tatsächlich nachgeprüft zu haben (nur `MISS` war beobachtet). (7) **Scope-Widerspruch**: Backlog-Tickets 4/5 erklärten Monitoring/SEO für "nicht heute", direkt entgegen der expliziten Nutzeransage "HEUTE alles vollständig abarbeiten. NO excuses. No tolerance." (8) **Scope-Lücke**: die vollständige P0/P1/P2-Liste aus dem externen Bericht war trotz einer früheren Aussage "alle vier Instruktionen abgeschlossen" nie in dieses Dokument gemergt worden, und die eigentlichen P0-Punkte des Berichts (`lot_count` weiterhin anonym sichtbar, `/vintages`-Lot-Counts, `/wines/top`) blieben unberührt -- die Teergrube selbst stammt aus der P2-Liste des Berichts ("abstruse Ideen"), nicht aus P0. | **Punkte 1-7 vollständig bearbeitet, Punkt 8 separat weitergeführt (siehe eigene Zeile unten/Folge-Arbeit).** (1) gefixt: `apply_tarpit` ist jetzt eine `async def`-FastAPI-Dependency, die `await asyncio.sleep(delay)` statt `time.sleep` nutzt -- eine async Dependency wird direkt auf dem Event-Loop awaited, hält keinen Worker-Thread. Per echtem Parallel-Lasttest verifiziert (70 gleichzeitige `curl`-Aufrufe gegen einen lokalen `uvicorn`): dabei wurde zusätzlich ein GRÖSSERES, aber VORBESTEHENDES (nicht durch die Teergrube verursachtes) Problem gefunden und sauber von der Teergrube abgegrenzt -- s. eigene Zeile direkt unten. (2) gefixt: `docker compose logs api` auf dem Produktionsserver zeigt zahlreiche echte, unterschiedliche IPv4-/IPv6-Adressen (mehr als zehn verschiedene, nicht wiederholt dieselbe -- aus Datenschutzgründen hier nicht einzeln aufgeführt), keine interne `172.28.0.x`-Adresse -- `client_ip()` funktioniert wie vorgesehen. (3) gefixt: `_FREE_REQUESTS` von 20 auf 60 angehoben (Begründung direkt im Code: ein realistischer Mehr-Wein-Vergleich innerhalb einer Minute erreicht plausibel die niedrigen Zehner, 60 liegt komfortabel darüber; ein ~150-Request-Scrape bleibt trotzdem stark gebremst -- 90 Requests über Schwelle erreichen die 8s-Obergrenze bereits nach den ersten 16, macht ~74 der 150 Requests je 8s teurer). (4) gefixt, eigene PR #237 (da PR #236 bereits gemerged war): Block-Liste auf reine Trainings-Crawler getrimmt (s. eigene Review-Log-Zeile für PR #237 oben). (5) gefixt: echter Browser-Durchlauf (Claude in Chrome) gegen `https://finewineprice.com` nach Bot-Fight-Mode-Aktivierung -- Suche, Jahrgangs-Auswahl, Chart-Rendering, Preisprognose funktionieren fehlerfrei, alle 4 `/v1/*`-Calls `200`, keine Konsolenfehler, keine Cloudflare-Challenge. (6) gefixt: per `curl -sD -` nachverifiziert -- `cf-cache-status: HIT` jetzt tatsächlich bestätigt (3 Folgeabfragen konsistent `HIT`), `docs/backlog.md` entsprechend präzisiert. (7) gefixt, nicht nur Text gestrichen: für Ticket 4 (Monitoring) eine echte Heute-Scheibe geliefert -- neue `tarpit_hits`-Tabelle, `GET /v1/admin/tarpit-log`, `AdminTarpitLog.jsx` (wer wurde wo wie lange gebremst, sichtbar für den Admin); für Ticket 5 (SEO) ebenfalls eine echte Heute-Scheibe -- `robots.txt`-Fix (s. (4)), neue `llms.txt`, OG-/Twitter-Card-Tags + `<link rel="canonical">` in `index.html`. Beide Tickets benennen jetzt explizit, was NICHT heute gemacht wurde (Dashboard-Auswertung/Alarmierung bzw. strukturierte Daten/Sitemap), statt es unter einer "nicht heute"-Pauschalformulierung zu verstecken. **398 Backend- (vorher 395) + 173 Frontend-Tests (vorher 167) grün**, Pylint erneut 10.00/10, Lint/Prettier/depcruise/tsc erneut sauber, `dist/` neu gebaut. |
| 2026-12-22 | Neuer, von der Teergrube unabhängiger Fund während des Parallel-Lasttests oben (Advisor-Fund (1)) | Claude (Lasttest `xargs -P 70`/`-P 20` gegen echten `uvicorn`, dann sauber gegen den PR-#236-Basisstand OHNE jede Teergrube-Zeile nachgebaut, um Ursache zweifelsfrei zuzuordnen) | **Kritisch, aber NICHT durch die Teergrube verursacht**: bereits 20 gleichzeitige anonyme `/v1/search`-Requests lassen die GESAMTE API (inkl. `/v1/stats`, vermutlich Login/Admin über denselben Threadpool) für über 15 Sekunden hängen -- kein Scraping-Skript nötig, mehrere normale gleichzeitige Nutzer reichen. Ursache: `db.py`s `ulower()` ist eine PYTHON-Funktion, die SQLite per `conn.create_function` pro Zeile aufruft -- unter Pythons GIL konkurrieren viele Threads dabei nicht nur um CPU, sondern bremsen sich gegenseitig fast vollständig aus (bestätigt: identisches Hängen beim exakt gleichen Test gegen den PR-#236-Stand VOR jeder Teergrube-Zeile; die Teergrube selbst macht es nachweislich nicht schlimmer -- gleicher Test mit Teergrube-Code liefert dasselbe Bild). Potenziell schwerwiegender als der ursprüngliche externe Bericht (dort: Scraping über Zeit; hier: sofortiger Voll-Ausfall durch normale Gleichzeitigkeit). | **Dem Nutzer im Chat gemeldet, bewusst NICHT in dieser PR mitgefixt** (eigener Root-Cause ausserhalb des Teergrube-Scopes, braucht eigene Analyse -- z. B. Ersatz des Python-UDF durch eine SQLite-native Lösung, oder Begrenzung gleichzeitiger schwerer Abfragen). Als eigener, dringlicher Punkt für die weitere Bearbeitung vorgemerkt (Ergänzung in `docs/backlog.md`/P0-Liste ausstehend, s. Fund (8) oben). |
| 2026-12-22 | Stufe 6.3 (`robots.txt`) Korrektur -- `advisor()`-Fund nach der Teergrube-Implementierung (Stufe 3.5) | Claude (advisor-Review der Teergrube, separater Arbeitsstrang, s. Stufe-3.5-Zeile oben) | Der am selben Tag unter Stufe 1.2 ausgerollte `robots.txt`-Block (s. Zeile oben, "Zusätzlich, unabhängig von D4...") nannte `ChatGPT-User` und `PerplexityBot` namentlich -- widersprach damit der NEUEN, ebenfalls am 2026-12-22 vom Nutzer getroffenen Cloudflare-Entscheidung (`ai_search`/`ai_user` bleiben am Edge bewusst offen, s. Backlog-Ticket 5: "wir müssen unsere Seite noch SEO/LLM-Optimieren"). Cloudflares eigener `ai_training`-Block deckt diese beiden Crawler NICHT ab -- `robots.txt`s Named-Block war damit das EINZIGE, was sie tatsächlich noch ausbremste, live in Produktion, direkt entgegen der expliziten Nutzerentscheidung. | **Block-Liste auf reine Trainings-Crawler getrimmt**: entfernt `ChatGPT-User`, `Claude-Web`, `PerplexityBot`, `Amazonbot` (Echtzeit-Fetch im Auftrag eines Nutzers bzw. Antwort-Engine-Crawler, kein Bulk-Training) -- bleiben geblockt: `GPTBot`, `Google-Extended`, `CCBot`, `ClaudeBot`, `anthropic-ai`, `Bytespider`, `Applebot-Extended`, `Meta-ExternalAgent`. Kommentar im File selbst erklärt die Trennung samt Verweis auf Cloudflares `ai_training`-Block als zusätzliche, scharfe Durchsetzungsebene. Eigener Fix/PR, da PR #236 bereits gemerged/deployed war -- erfordert eigenen Produktions-Redeploy + Cloudflare-Cache-Purge für `robots.txt`. |
| 2026-12-22 | Stufe 6.3 (`robots.txt`) Nachkorrektur -- Nutzerfrage "ist das wirklich so, wie wir denken?" nach dem PR-#237/#238-Redeploy | Claude (Cloudflare Radar API `GET /radar/bots`, live Edge-Test mit `curl -A "<UA>"` gegen `https://finewineprice.com/` für jeden betroffenen Bot-Namen) | Die obige Zeile ging davon aus, `ChatGPT-User`/`Claude-Web`/`PerplexityBot`/`Amazonbot` seien alle gleichermassen "Echtzeit-Fetch, kein Bulk-Training" -- das stimmte nur für zwei der vier. Cloudflares Radar API klassifiziert `Amazonbot` tatsächlich als `AI_CRAWLER`/`contentUse=full` (derselbe Bucket wie `GPTBot`/`ClaudeBot`), nicht als Echtzeit-Assistent -- Live-Test bestätigt `HTTP 403` (von `ai_training: block` am Edge geblockt, unabhängig von `robots.txt`). `Claude-Web` ist in Cloudflares aktuellem Verified-Bots-Katalog gar nicht mehr gelistet (Anthropics aktueller Name für den Echtzeit-Bot ist `Claude-User`), trotzdem liefert ein Live-Test mit genau dieser alten UA ebenfalls `HTTP 403` -- Cloudflares Edge behandelt den veralteten Namen weiterhin wie einen Trainings-Crawler. `ChatGPT-User` (Kategorie `AI_ASSISTANT`) und `Claude-User` (ebenfalls `AI_ASSISTANT`, nicht `Claude-Web`) liefern beide `HTTP 200`, `PerplexityBot` (kein Cloudflare-Verified-Bot) ebenfalls `HTTP 200` -- diese drei sind tatsächlich offen, wie beabsichtigt. **Praktische Konsequenz: PR #237s robots.txt-Änderung hatte für `Amazonbot`/`Claude-Web` keine Wirkung** -- beide waren und sind am Edge hart geblockt, unabhängig vom Inhalt dieser Datei; nur für `ChatGPT-User`/`PerplexityBot` war die Änderung tatsächlich nötig und wirksam. | **Kommentar + Block-Liste in `robots.txt` korrigiert**: `Amazonbot` wieder explizit in den Trainings-Crawler-Block aufgenommen (korrekt nach Cloudflares eigener Klassifizierung, ändert das Live-Verhalten nicht, da ohnehin schon am Edge geblockt -- nur für die Ehrlichkeit dieser "polite ask"-Datei relevant); Kommentar nennt jetzt `Claude-User` statt des veralteten `Claude-Web` als den tatsächlich offen bleibenden Bot und erklärt den Unterschied zwischen Radar-Katalog-Klassifizierung und Live-Edge-Test. Keine Code-/Test-Änderung nötig (reine Konfigurationsdatei), kein erneuter Produktions-Redeploy zwingend (das Verhalten am Edge ändert sich nicht), aber für Konsistenz trotzdem einmal mitgemacht.
| 2026-12-23 | Backlog-Ticket 6 -- GIL-Stall bei ~20 gleichzeitigen `/v1/search`-Requests, `advisor()`-Runde vor der Implementierung | Claude (`advisor()`; lokaler Benchmark ohne uvicorn gegen die echte DB; echter `data/build_db.py`-Rebuild; Lasttest gegen das reale `Dockerfile.api`-Image unter `docker run --cpus=2`, passend zum per SSH verifizierten `nproc=2` des Produktionsservers) | `advisor()` korrigierte zwei Annahmen vor der Umsetzung: (1) die Diagnose war bis dahin nur aus dem Lasttest abgeleitet, nie an einer isolierten Einzel-Query gegen `ulower()` vs. natives `LIKE` gemessen; (2) der naheliegendste "schnelle" Fix (die bereits vorhandenen, befüllten `wines.canonical_key`/`producer_key`-Spalten direkt wiederverwenden, kein DB-Rebuild nötig) hätte `/v1/search`s Ergebnisse sichtbar verändert -- `data/wine_resolution/normalize.py` faltet Akzente, entfernt Satzzeichen UND ersetzt das Wort "ch" durch "chateau" (`_ABBREV`), gedacht für Alias-Key-Gleichheit, nicht für Teilstring-Suche. Ein lokaler Vergleich (13 Testbegriffe) bestätigte das empirisch: nur 3 von 13 Ergebnislisten blieben mit `canonical_key` identisch zu `ulower()`. Nutzerentscheidung: verhaltensidentische Variante trotz nötigem DB-Rebuild. | **Gefixt**: neue, precomputed `wines.canonical_name_ci`/`producer_ci`-Spalten (reines Python-`str.lower()`, keine Akzent-/Satzzeichen-Normalisierung -- exakt `ulower()`s bisherige Semantik, einmalig in `data/build_wines.py`s `INSERT INTO wines` statt pro Zeile pro Suchanfrage berechnet). `api/routes.py`s `/search`-Query und `api/db.py`s `_conn()` nutzen/registrieren kein `ulower()`-UDF mehr. **Verifiziert, nicht nur angenommen**: (a) 13 repräsentative Suchbegriffe (Akzente, Gross-/Kleinschreibung, Sonderzeichen) liefern gegen einen echten, frischen `data/build_db.py`-Lauf (identische 5.491.466 Lots wie der vorherige Stand) BYTE-IDENTISCHE Ergebnislisten alt vs. neu -- keine Verhaltensänderung; (b) 4-19x schnellere Einzel-Query (z. B. "lafite": 1.05s auf 0.057s); (c) der ursprüngliche Repro (20 gleichzeitige `/v1/search`, `/v1/stats`-Latenz während der Last gemessen) gegen das echte `Dockerfile.api`-Image unter einem echten `--cpus=2`-Limit (nicht die 14-Kern-Dev-Maschine, die das Bild beschönigt hätte) zeigt `/v1/stats` jetzt bei ~0.35s statt den ursprünglichen 15+ Sekunden Totalausfall; die 20 Suchen sind nach ~3s komplett durch. **Ehrlich nicht vollständig gelöst**: bei 70 gleichzeitigen Requests (der höheren Laststufe aus dem ursprünglichen Fund) bleibt unter demselben `--cpus=2`-Limit eine spürbare Verzögerung (~14s Gesamtzeit, `/v1/stats` zunächst ~7.5s, danach normal) -- CPU-Messung während des Tests zeigt jetzt aber echte Multi-Core-Auslastung (~12 von 14 Kernen auf der Dev-Maschine), also echte Rechenlast-Sättigung statt der vorherigen GIL-Pathologie (die frühere Variante liess selbst leichte, unabhängige Endpoints wie `/v1/stats` dauerhaft hängen -- das passiert hier nicht mehr, `/v1/stats` erholt sich nach der ersten Verzögerung normal). Diese verbleibende Hochlast-Situation wird nicht hier weiter gefixt, sondern an Backlog-Ticket 2 (Rate-Limiting/Turnstile VOR der API) verwiesen -- die naheliegendere Verteidigung gegen "70 gleichzeitige Requests von einer Quelle" ist, diese Zahl am Zugang gar nicht erst zuzulassen, nicht jede einzelne Anfrage noch schneller zu machen. 399 Backend-Tests (2 neu), Pylint 10.00/10, 807 Datenpipeline-Tests weiterhin grün. **Deployment-Hinweis**: braucht einen DB-Rebuild (neue `NOT NULL`-Spalten) VOR dem Code-Deploy -- die bereits durchgeführte lokale Neuberechnung muss vor dem Produktions-Redeploy dieses Fixes auf den Server kopiert werden. |
| 2026-12-23 | Backlog-Ticket 2 -- Stufe 3.1/3.2 Token-Bucket (hartes Rate-Limiting), Nutzerdiskussion zu Turnstile vorweg, `advisor()`-Runde vor der Implementierung | Claude (`advisor()`; Code-Lesung von `deploy/Caddyfile`/`deploy/Dockerfile.api`/`docker-compose.yml` statt Annahme zur IP-Fälschbarkeit; WebSearch gegen Cloudflares eigene Doku für Turnstile-Token-Lebensdauer/JA3-JA4-Plananforderungen/ASN-Rate-Limiting-Plananforderungen; Lasttest gegen das reale `Dockerfile.api`-Image unter `docker run --cpus=2`) | `advisor()` korrigierte die erste Fassung vor der Umsetzung: (1) ungeprüfte Annahme, ob `client_ip()` client-seitig fälschbar ist (Cloudflare hängt an ein clientseitig gesetztes `X-Forwarded-For` nur an, ersetzt es nicht) -- Code-Lesung zeigte, dass `deploy/Caddyfile` bereits `CF-Connecting-IP` nur von cloudflareds gepinnter Adresse vertraut und `X-Forwarded-For` komplett damit überschreibt, BEVOR es an `api` geht, und Uvicorns `--forwarded-allow-ips` wiederum nur Caddys Adresse vertraut -- bereits sauber gehärtet, keine Änderung nötig. (2) Die ersten Kapazitätswerte (SEARCH=30/PRICES=60) widersprachen den eigenen Zielen: niedriger als die Teergrube's 60/60s-Freizone (hätte VOR dem sanften Delay hart abgelehnt, falsche Reihenfolge) UND in Summe (90) über der bisher als unproblematisch gemessenen Konkurrenz-Obergrenze (20, Ticket 6). Neu kalibriert (SEARCH=10/refill=1.0/s, PRICES=15/refill=1.5/s) und GEGEN DAS ECHTE BILD GEMESSEN statt nur gerechnet. | **Umgesetzt**: `api/ratelimit.py` (Token-Bucket, zwei unabhängige Dimensionen pro Gruppe), `api/routes.py:apply_rate_limit` (FastAPI-Dependency-Factory, Admin ausgenommen, VOR `apply_tarpit` deklariert). **Verifiziert, nicht nur angenommen**: 20 gleichzeitige `/search` derselben IP -- exakt 10 durch, 10 sofort `429`; Ticket 6's eigener 70-gleichzeitig-Repro (dort als "~14s, echte CPU-Sättigung" offen gelassen) läuft jetzt in ~1.35s durch (10 angenommen, 60 `429`), `/v1/stats` bleibt bei 0.02s; kombinierter Such+Preis-Worst-Case (25 zugelassene Requests) hält `/v1/stats` bei 0.09s. Nebenbefund aus derselben Recherche (Turnstile-Diskussion, s. Backlog-Ticket 2): Cloudflare-JA3/JA4-Felder brauchen Enterprise+Bot-Management (unsere Zone ist Free) -- als Idee zurückgestellt, nicht umgesetzt; ASN-Filterung ist als Rate-Limit-Zählkriterium ebenfalls Enterprise-only, aber als WAF-Custom-Rule-Filter auf Free machbar. 415 Backend-Tests (16 neu: 10 reine Bucket-Logik, 6 HTTP-Integration inkl. eines Tests, der beweist, dass eine Ablehnung nie die Teergrube erreicht). |
| 2026-12-23 | Dieselbe Stufe 3.1/3.2-Umsetzung, `/code-review high` vor Commit/PR | `/code-review high` (gegen den committeten Branch-Diff `origin/master...add-search-rate-limiting`) | 3 Funde: (1) **wichtig**: der Modul-Docstring in `api/ratelimit.py` behauptete pauschal "kommt nie vor der Teergrube" -- stimmt nur für die Dauerrate (60/60s), nicht für die Burst-Kapazität (10/15, bewusst weit unter der Teergrube's eigener 60er-Burst-Grenze, damit ein echter Burst genau HIER abgefangen wird, nicht erst durch die Teergrube muss) -- die Formulierung hätte eine künftige Änderung in die Irre geführt, die sich auf eine falsche Invariante verlässt. (2) Nit: ein harter 429 wird nirgends protokolliert, anders als die Teergrube's `record_tarpit_hit` -- genau der Traffic, den dieses Modul stoppen soll, bleibt im Admin-Monitoring unsichtbar. (3) Nit: `mock.patch("ratelimit.time.monotonic", ...)` in den neuen Tests patcht das echte, geteilte `time`-Modul prozessweit, nicht nur `ratelimit`s eigene Nutzung -- harmlos heute, aber eine Falle für einen künftigen Test, der innerhalb desselben `with`-Blocks auch Teergrube-Timing prüft. | (1) **gefixt**: Docstrings in `ratelimit.py` UND `routes.py:apply_rate_limit` sowie die entsprechenden deutschen Stellen in diesem Dokument und `docs/backlog.md` präzisiert -- Dauerrate vs. Burst-Kapazität jetzt explizit getrennt benannt, keine pauschale Behauptung mehr. (2) **bewusst zurückgestellt, nicht gefixt**: gehört eher zu Ticket 4 (Monitoring) als zu diesem Slice -- in `docs/backlog.md`s Ticket-2-Eintrag als offener Punkt vermerkt statt hier mit hineingezogen. (3) **dokumentiert, kein Code-Fix nötig**: Kommentar in `api/test_main.py` an der ersten betroffenen Stelle ergänzt, der künftige Testautoren warnt. |

---

## 8. Reihenfolge & Aufwand (grob)

Stufe 0: 1–2 Tage (hängt an Entscheidungsgeschwindigkeit D1–D5, nicht an
Code) · Stufe 1: 1–2 Tage · Stufe 2: 2 Tage · Stufe 3: 3–4 Tage ·
Stufe 4: 3–4 Tage (Kernstück, am aufwändigsten) · Stufe 5: 2 Tage ·
Stufe 6: parallel, operativ, kein Blocker für Stufe 1–5 ausser 6.3
(Code) · Stufe 7: 1–2 Tage ⇒ **≈ 3 Wochen** nach Klärung von D1–D5,
wovon Stufe 4 den grössten Hebel hat (D1 wird erst dort technisch wahr)
und Stufe 7 (Gate G7) die einzige Instanz ist, die "zero tolerance"
tatsächlich testet statt behauptet.
