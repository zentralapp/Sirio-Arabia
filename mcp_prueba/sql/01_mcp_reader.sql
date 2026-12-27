-- Rol y vistas de solo lectura para el servidor MCP. Idempotente: se puede correr varias veces.
--
--   psql "$URL_ADMIN" -X -v ON_ERROR_STOP=1 -f sql/01_mcp_reader.sql
--
-- * Correrlo con el rol dueño de las tablas (el de la app): las vistas leen con SUS permisos,
--   así mcp_reader no necesita ningún permiso sobre public.
-- * No tiene contraseña a propósito. Se pone aparte con `\password mcp_reader`.
-- * Si algo no cierra, el control del final aborta y no queda nada aplicado.
-- * Las reglas son las de backend/models.py (vencimiento) y backend/services/saldos.py (saldo).
--   Si cambian allá, hay que cambiarlas acá.

BEGIN;
SET LOCAL lock_timeout = '5s';

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'mcp_reader') THEN
        CREATE ROLE mcp_reader LOGIN;
    END IF;
END $$;

ALTER ROLE mcp_reader CONNECTION LIMIT 5;
ALTER ROLE mcp_reader SET default_transaction_read_only = on;
ALTER ROLE mcp_reader SET statement_timeout = '10s';
ALTER ROLE mcp_reader SET lock_timeout = '3s';
ALTER ROLE mcp_reader SET idle_in_transaction_session_timeout = '15s';
ALTER ROLE mcp_reader SET search_path = mcp;

CREATE SCHEMA IF NOT EXISTS mcp;
REVOKE ALL ON SCHEMA mcp FROM PUBLIC;

DROP VIEW IF EXISTS mcp.deuda_abierta;
DROP VIEW IF EXISTS mcp.dia_compra;

-- Pedidos vigentes sin cobrar. saldo NULL = sin monto cargado.
CREATE VIEW mcp.deuda_abierta WITH (security_barrier = true) AS
SELECT
    o.id AS pedido_id,
    c.apellido AS razon_social,
    c.nombre AS fantasia,
    e.nombre AS empresa,
    e.marca,
    COALESCE(
        col.fecha_pago_estimada::date,
        COALESCE(l.fecha_entrega_efectiva, col.fecha_entrega_efectiva, l.fecha_entrega_estimada)::date
            + COALESCE(o.plazo_pago_dias, e.plazo_pago_promedio_dias, 30)
    ) AS vencimiento,
    CASE
        WHEN m.monto IS NULL THEN NULL
        -- Hasta un centavo es redondeo; negativo = sobrepago.
        WHEN m.monto - p.pagado > 0 AND m.monto - p.pagado <= 0.01 THEN 0
        ELSE m.monto - p.pagado
    END AS saldo,
    COALESCE(p.pagado > 0 AND m.monto - p.pagado <= 0.01, false) AS pagada_sin_registrar
FROM public."order" o
JOIN public.client c ON c.id = o.client_id
JOIN public.company e ON e.id = o.company_id
LEFT JOIN public.collection col ON col.order_id = o.id
LEFT JOIN public.logistics_status l ON l.order_id = o.id
-- Monto base: el primero mayor que cero.
CROSS JOIN LATERAL (
    SELECT CASE
        WHEN col.monto > 0 THEN col.monto
        WHEN o.precio_final > 0 THEN o.precio_final
        WHEN l.precio > 0 THEN l.precio
    END AS monto
) m
-- Pagos y notas de crédito, sin borradores ni anulados.
CROSS JOIN LATERAL (
    SELECT COALESCE(SUM(ABS(cp.amount)), 0) AS pagado
    FROM public.collection_payment cp
    WHERE cp.order_id = o.id
      AND cp.kind IN ('PAYMENT', 'CREDIT_NOTE')
      AND cp.voided_at IS NULL
) p
WHERE o.deleted_at IS NULL
  AND col.fecha_cobro_efectiva IS NULL;

-- Días distintos en que cada cliente le compró a cada empresa, sin clientes ni empresas archivados.
CREATE VIEW mcp.dia_compra WITH (security_barrier = true) AS
SELECT DISTINCT
    o.client_id AS cliente_id,
    o.company_id AS empresa_id,
    c.apellido AS razon_social,
    c.nombre AS fantasia,
    e.nombre AS empresa,
    e.marca,
    COALESCE(l.fecha_compra, o.created_at)::date AS dia
FROM public."order" o
JOIN public.client c ON c.id = o.client_id
JOIN public.company e ON e.id = o.company_id
LEFT JOIN public.logistics_status l ON l.order_id = o.id
WHERE o.deleted_at IS NULL
  AND NOT c.archived
  AND NOT e.archived;

GRANT USAGE ON SCHEMA mcp TO mcp_reader;
GRANT SELECT ON mcp.deuda_abierta, mcp.dia_compra TO mcp_reader;

-- Control: mcp_reader tiene que poder leer esas dos vistas y nada más.
DO $$
DECLARE
    sobra text;
BEGIN
    IF EXISTS (
        SELECT FROM pg_roles
        WHERE rolname = 'mcp_reader'
          AND (rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls OR NOT rolcanlogin)
    ) OR EXISTS (SELECT FROM pg_auth_members WHERE member = 'mcp_reader'::regrole) THEN
        RAISE EXCEPTION 'mcp_reader ya existía con atributos o membresías de más: revisarlo a mano';
    END IF;

    SELECT string_agg(n.nspname, ', ') INTO sobra
    FROM pg_namespace n
    WHERE n.nspname NOT LIKE 'pg\_%' AND has_schema_privilege('mcp_reader', n.oid, 'CREATE');
    IF sobra IS NOT NULL THEN
        RAISE EXCEPTION 'mcp_reader puede crear objetos en: %', sobra
            USING HINT = 'Bases creadas antes de PostgreSQL 15: REVOKE CREATE ON SCHEMA public FROM PUBLIC;';
    END IF;

    SELECT string_agg(c.oid::regclass::text, ', ') INTO sobra
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname NOT LIKE 'pg\_%' AND n.nspname <> 'information_schema'
      AND CASE
        WHEN c.relkind = 'S' THEN has_sequence_privilege('mcp_reader', c.oid, 'USAGE, SELECT, UPDATE')
        WHEN c.relkind NOT IN ('r', 'p', 'v', 'm', 'f') THEN false
        WHEN c.oid IN ('mcp.deuda_abierta'::regclass, 'mcp.dia_compra'::regclass) THEN
            has_table_privilege('mcp_reader', c.oid, 'INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER')
        ELSE has_table_privilege('mcp_reader', c.oid, 'SELECT, INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER')
          OR has_any_column_privilege('mcp_reader', c.oid, 'SELECT, INSERT, UPDATE, REFERENCES')
      END;
    IF sobra IS NOT NULL THEN
        RAISE EXCEPTION 'mcp_reader tiene permisos de más sobre: %', sobra;
    END IF;
END $$;

COMMIT;
