# ADR-0001: Server/Client-Grenze

**Status:** Accepted

## Kontext

`api/` (FastAPI-Backend) und `price-service-ui/` (React-Frontend) lassen den
Browser heute schon nie direkt auf die SQLite-Marktdaten-DB zugreifen -- das
Frontend spricht ausschließlich die REST-API an. Phase 2 führt Supabase ein
(Auth/User/Logs, siehe `docs/data-api-security-plan.md`'s D2/D3-Entscheidungen
für Zugriffs-Tiers). Diese Grenze muss *vor* diesem Code feststehen, nicht erst
beim Schreiben ad hoc entschieden werden.

## Entscheidung

- Das Frontend spricht ausschließlich die FastAPI-REST-API (`/v1/...`) an.
- Das Frontend importiert oder ruft **nie** einen Supabase-Client direkt auf.
- **Kein** Supabase-Key -- weder Service-Role noch Anon -- landet je in
  client-seitigem Code oder in einer `VITE_`-präfixten Env-Variable. Vite
  inlined jede `VITE_*`-Variable wörtlich in das ausgelieferte JS-Bundle --
  ein `VITE_SUPABASE_SERVICE_ROLE_KEY` wäre also ein literaler, öffentlicher
  Leak, kein Konfigurationsfehler mit Vorbehalt.
- Der Service-Role-Key existiert ausschließlich in der serverseitigen
  Umgebung des FastAPI-Prozesses.

## Konsequenzen

Phase 2's Supabase-Integration lebt vollständig unter `api/` (ein noch nicht
benanntes zukünftiges Modul). Der einzige neue Frontend-Code in Phase 2 ist
der Aufruf neuer `/v1/auth/...`-Endpunkte -- genau wie heute schon `/v1/search`
aufgerufen wird.

## Durchsetzung

Automatisiert über die `no-supabase-in-client`-Regel in
`price-service-ui/.dependency-cruiser.cjs` (verbietet jeden Import von
`^@supabase/` aus `src/**`) -- im Geiste von Guardrail G7 aus
`docs/data-api-security-plan.md` ("jede Sicherheitsmaßnahme braucht einen
automatisierten Test"), auch wenn diese Grenze selbst noch keine Stufe-2-7-
Zugriffskontrolle ist.

**Verifikation:** ein testweiser `import { createClient } from
"@supabase/supabase-js"` irgendwo unter `price-service-ui/src/` lässt
`npm run depcruise` fehlschlagen (bestätigt bei Einführung dieser Regel).
