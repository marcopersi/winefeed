# ADR-0001: Server/Client-Grenze

**Status:** Accepted

**Korrektur 2026-12-15:** Dieses Dokument nahm ursprünglich an, Phase 2
("Auth-Fundament") würde Supabase einführen -- eine Annahme der Session, die
diese ADR geschrieben hat, nie explizit mit dem Nutzer besprochen. Beim
tatsächlichen Start von Phase 2 hat der Nutzer sich explizit dagegen
entschieden: kein Supabase, sondern ein selbst gebautes FastAPI+JWT-Auth mit
einer eigenen SQLite-Datei (`api/auth_db.py`), getrennt von der read-only
Preis-DB. Die Grenzentscheidung selbst (Frontend spricht nie direkt eine
Datenschicht an, nur die REST-API) bleibt unverändert gültig -- nur "Supabase"
ist durch "die eigene Identitäts-DB unter `api/`" zu ersetzen, wo immer es
unten vorkommt. `priceData/supabase/` bleibt unabhängig davon ein totes,
unverbundenes Altprojekt (siehe `docs/data-api-security-plan.md` 0.1).

## Kontext

`api/` (FastAPI-Backend) und `price-service-ui/` (React-Frontend) lassen den
Browser heute schon nie direkt auf die SQLite-Marktdaten-DB zugreifen -- das
Frontend spricht ausschließlich die REST-API an. Phase 2 führt Identität/
Auth ein (siehe `docs/data-api-security-plan.md`'s D2/D3-Entscheidungen für
Zugriffs-Tiers), über eine eigene, serverseitige SQLite-Datenbank, nicht über
Supabase (siehe Korrektur oben). Diese Grenze muss *vor* diesem Code
feststehen, nicht erst beim Schreiben ad hoc entschieden werden.

## Entscheidung

- Das Frontend spricht ausschließlich die FastAPI-REST-API (`/v1/...`) an.
- Das Frontend importiert oder ruft **nie** einen Supabase-Client direkt auf
  (unabhängig davon, dass Phase 2 kein Supabase mehr nutzt -- die Regel bleibt
  als generelle Architektur-Grenze bestehen, siehe Durchsetzung unten).
- **Kein** Secret -- egal welcher Art (Datenbank-Credentials, JWT-Signier-
  Schlüssel, Service-Role- oder Anon-Keys) -- landet je in client-seitigem
  Code oder in einer `VITE_`-präfixten Env-Variable. Vite inlined jede
  `VITE_*`-Variable wörtlich in das ausgelieferte JS-Bundle -- ein solcher
  Leak wäre ein literaler, öffentlicher Leak, kein Konfigurationsfehler mit
  Vorbehalt.
- Jedes Secret existiert ausschließlich in der serverseitigen Umgebung des
  FastAPI-Prozesses (z. B. `JWT_SECRET`, `AUTH_DB_PATH`).

## Konsequenzen

Phase 2's Identitäts-Infrastruktur (`api/auth.py`, `api/auth_db.py`) lebt
vollständig unter `api/`. Der einzige neue Frontend-Code in Phase 2 ist der
Aufruf neuer `/v1/auth/...`-Endpunkte über eine HttpOnly-Session-Cookie --
genau wie heute schon `/v1/search` aufgerufen wird, nur mit
`withCredentials: true`.

## Durchsetzung

Automatisiert über die `no-supabase-in-client`-Regel in
`price-service-ui/.dependency-cruiser.cjs` (verbietet jeden Import von
`^@supabase/` aus `src/**`) -- im Geiste von Guardrail G7 aus
`docs/data-api-security-plan.md` ("jede Sicherheitsmaßnahme braucht einen
automatisierten Test"), auch wenn diese Grenze selbst noch keine Stufe-2-7-
Zugriffskontrolle ist. Die Regel bleibt bestehen, obwohl Phase 2 kein
Supabase nutzt -- sie verbietet weiterhin zuverlässig den schlimmsten
Einzelfall (ein Datenschicht-Client direkt im Browser), unabhängig davon,
welcher Anbieter das wäre.

**Verifikation:** ein testweiser `import { createClient } from
"@supabase/supabase-js"` irgendwo unter `price-service-ui/src/` lässt
`npm run depcruise` fehlschlagen (bestätigt bei Einführung dieser Regel).
