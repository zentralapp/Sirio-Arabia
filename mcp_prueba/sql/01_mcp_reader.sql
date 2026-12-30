-- Rol y vistas de solo lectura para el servidor MCP. Idempotente: se puede correr varias veces.
--
--   psql "$URL_ADMIN" -X -v ON_ERROR_STOP=1 -f sql/01_mcp_reader.sql
--
-- * Correrlo con el rol dueño de las tablas (el de la app): las vistas leen con SUS permisos,
--   así mcp_reader no necesita ningún permiso sobre public.
-- * No tiene contraseña a propósito. Se pone aparte con `\password mcp_reader`.
-- * Sirve igual en una base nueva y en una que ya tiene la versión anterior (dos vistas): rehace
--   las vistas y no toca la contraseña del rol.
-- * Si algo no cierra, el control del final aborta y no queda nada aplicado.
-- * Las vistas enumeran sus columnas. Nunca van: usuarios de la app, auditoría de anulaciones,
--   direcciones (URL) de archivos ni datos de cuentas bancarias.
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
DROP VIEW IF EXISTS mcp.cliente;
DROP VIEW IF EXISTS mcp.cliente_empresa;
DROP VIEW IF EXISTS mcp.cliente_sucursal;
DROP VIEW IF EXISTS mcp.cliente_lugar_entrega;
DROP VIEW IF EXISTS mcp.cliente_contacto;
DROP VIEW IF EXISTS mcp.cliente_documento;
DROP VIEW IF EXISTS mcp.empresa;
DROP VIEW IF EXISTS mcp.empresa_documento;
DROP VIEW IF EXISTS mcp.empresa_catalogo;
DROP VIEW IF EXISTS mcp.empresa_catalogo_documento;
DROP VIEW IF EXISTS mcp.pedido;
DROP VIEW IF EXISTS mcp.pago;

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

-- ------------------------------------------------------------------ clientes y empresas
-- Client.apellido es la razón social y Client.nombre la fantasía. Los archivados van marcados.
CREATE VIEW mcp.cliente WITH (security_barrier = true) AS
SELECT
    c.id AS cliente_id,
    c.apellido AS razon_social,
    c.nombre AS fantasia,
    c.archived AS archivado,
    c.cuit,
    c.telefono,
    c.mail,
    c.provincia,
    c.direccion_principal,
    c.forma_pago_habitual,
    c.fecha_incorporacion,
    c.transporte_recomendado,
    c.transporte_contacto,
    c.delivery_schedule AS entrega_horario,
    c.delivery_contact AS entrega_contacto,
    c.delivery_phone AS entrega_telefono
FROM public.client c;

CREATE VIEW mcp.empresa WITH (security_barrier = true) AS
SELECT
    e.id AS empresa_id,
    e.nombre AS empresa,
    e.marca,
    e.archived AS archivada,
    e.cuit,
    e.mail_pedido,
    e.mail_pago,
    e.demora_despacho_promedio_dias AS demora_estimada_dias,
    e.plazo_pago_promedio_dias AS plazo_pago_dias,
    e.plazo_usual,
    e.forma_pago_default AS forma_pago,
    e.pedido_estandar_recomendado,
    e.nota_pedido,
    e.notas,
    COALESCE(btrim(e.cuenta_bancaria_notas), '') <> '' AS tiene_cuenta_bancaria
FROM public.company e;

-- Vínculo cliente-empresa: TRABAJA, TRABAJABA o A_INCORPORAR.
CREATE VIEW mcp.cliente_empresa WITH (security_barrier = true) AS
SELECT
    v.client_id AS cliente_id,
    v.company_id AS empresa_id,
    v.status::text AS relacion,
    v.comprobante_tipo AS comprobante,
    v.descuento,
    v.plazo_pago_dias
FROM public.client_company_link v;

CREATE VIEW mcp.cliente_sucursal WITH (security_barrier = true) AS
SELECT s.client_id AS cliente_id, s.nombre FROM public.client_branch s;

CREATE VIEW mcp.cliente_lugar_entrega WITH (security_barrier = true) AS
SELECT d.client_id AS cliente_id, d.nombre, d.provincia, d.nota, d.horario, d.contacto, d.telefono
FROM public.client_delivery_place d;

-- Sin el año de nacimiento ni las notas personales.
CREATE VIEW mcp.cliente_contacto WITH (security_barrier = true) AS
SELECT
    b.id AS contacto_id,
    b.client_id AS cliente_id,
    b.nombre,
    b.puesto,
    EXTRACT(MONTH FROM b.fecha)::int AS cumple_mes,
    EXTRACT(DAY FROM b.fecha)::int AS cumple_dia
FROM public.client_birthday b;

-- De los documentos en general, solo qué hay y desde cuándo: ni el nombre del archivo ni su dirección.
CREATE VIEW mcp.cliente_documento WITH (security_barrier = true) AS
SELECT d.client_id AS cliente_id, d.category AS categoria, d.uploaded_at::date AS subido
FROM public.client_document d;

CREATE VIEW mcp.empresa_documento WITH (security_barrier = true) AS
SELECT d.company_id AS empresa_id, d.category AS categoria, d.uploaded_at::date AS subido
FROM public.company_document d;

-- La planilla de productos vigente (la última subida, como en la app), con su contenido.
CREATE VIEW mcp.empresa_catalogo WITH (security_barrier = true) AS
SELECT DISTINCT ON (s.company_id)
    s.company_id AS empresa_id,
    s.filename AS archivo,
    s.uploaded_at::date AS subido,
    COALESCE(octet_length(s.data), 0) AS bytes,
    s.data AS contenido
FROM public.company_product_sheet s
ORDER BY s.company_id, s.uploaded_at DESC, s.id DESC;

-- Los catálogos subidos como documento, con su contenido. Es la única categoría de company_document
-- que se puede abrir: el filtro va acá, así el rol no llega a las demás (constancias, cuentas
-- bancarias) ni a las de empresas archivadas. Sin el nombre del archivo ni su dirección.
CREATE VIEW mcp.empresa_catalogo_documento WITH (security_barrier = true) AS
SELECT
    d.id AS documento_id,
    d.company_id AS empresa_id,
    CASE
        WHEN lower(d.mimetype) = 'application/pdf' THEN 'pdf'
        WHEN lower(d.mimetype) LIKE 'image/%' THEN 'imagen'
        ELSE 'otro'
    END AS tipo,
    d.uploaded_at::date AS subido,
    COALESCE(octet_length(d.data), 0) AS bytes,
    d.data AS contenido
FROM public.company_document d
JOIN public.company e ON e.id = d.company_id
WHERE d.category = 'CATALOGO' AND NOT e.archived;

-- ------------------------------------------------------------------ pedidos y pagos
-- Todos los pedidos no eliminados, cobrados o no. Mismo vencimiento y saldo que deuda_abierta.
CREATE VIEW mcp.pedido WITH (security_barrier = true) AS
SELECT
    o.id AS pedido_id,
    o.client_id AS cliente_id,
    c.apellido AS razon_social,
    c.nombre AS fantasia,
    c.archived AS cliente_archivado,
    o.company_id AS empresa_id,
    e.nombre AS empresa,
    e.marca,
    e.archived AS empresa_archivada,
    o.sucursal,
    COALESCE(l.fecha_compra, o.created_at)::date AS fecha_pedido,
    l.fecha_entrega_estimada AS entrega_estimada,
    l.fecha_entrega_efectiva::date AS entrega_real,
    COALESCE(l.fecha_entrega_efectiva, col.fecha_entrega_efectiva, l.fecha_entrega_estimada)::date
        AS entrega_para_vencimiento,
    CASE
        WHEN l.fecha_entrega_efectiva IS NOT NULL THEN 'real'
        WHEN col.fecha_entrega_efectiva IS NOT NULL THEN 'cobranza'
        WHEN l.fecha_entrega_estimada IS NOT NULL THEN 'estimada'
    END AS entrega_origen,
    COALESCE(o.demora_despacho_promedio_dias, e.demora_despacho_promedio_dias) AS demora_estimada_dias,
    COALESCE(o.plazo_pago_dias, e.plazo_pago_promedio_dias, 30) AS plazo_pago_dias,
    CASE
        WHEN o.plazo_pago_dias IS NOT NULL THEN 'pedido'
        WHEN e.plazo_pago_promedio_dias IS NOT NULL THEN 'empresa'
        ELSE 'por_defecto'
    END AS plazo_origen,
    COALESCE(
        col.fecha_pago_estimada::date,
        COALESCE(l.fecha_entrega_efectiva, col.fecha_entrega_efectiva, l.fecha_entrega_estimada)::date
            + COALESCE(o.plazo_pago_dias, e.plazo_pago_promedio_dias, 30)
    ) AS vencimiento,
    col.fecha_pago_estimada IS NOT NULL AS vencimiento_cargado,
    col.id IS NOT NULL AS tiene_cobranza,
    col.fecha_cobro_efectiva::date AS fecha_cobro,
    COALESCE(NULLIF(col.forma_pago_detalle, ''), col.forma_pago::text) AS forma_cobro,
    COALESCE(NULLIF(o.forma_pago_detalle, ''), o.forma_pago::text) AS forma_pago,
    o.tipo_comprobante AS comprobante,
    COALESCE(NULLIF(btrim(o.descripcion), ''), l.descripcion) AS descripcion,
    COALESCE(NULLIF(btrim(o.nota), ''), l.nota) AS nota,
    (SELECT count(*) FROM public.order_attachment a WHERE a.order_id = o.id)::int AS adjuntos,
    m.monto AS importe,
    p.pagado,
    CASE
        WHEN m.monto IS NULL THEN NULL
        WHEN m.monto - p.pagado > 0 AND m.monto - p.pagado <= 0.01 THEN 0
        ELSE m.monto - p.pagado
    END AS saldo,
    col.fecha_cobro_efectiva IS NULL
        AND COALESCE(p.pagado > 0 AND m.monto - p.pagado <= 0.01, false) AS pagada_sin_registrar
FROM public."order" o
JOIN public.client c ON c.id = o.client_id
JOIN public.company e ON e.id = o.company_id
LEFT JOIN public.collection col ON col.order_id = o.id
LEFT JOIN public.logistics_status l ON l.order_id = o.id
CROSS JOIN LATERAL (
    SELECT CASE
        WHEN col.monto > 0 THEN col.monto
        WHEN o.precio_final > 0 THEN o.precio_final
        WHEN l.precio > 0 THEN l.precio
    END AS monto
) m
CROSS JOIN LATERAL (
    SELECT COALESCE(SUM(ABS(cp.amount)), 0) AS pagado
    FROM public.collection_payment cp
    WHERE cp.order_id = o.id
      AND cp.kind IN ('PAYMENT', 'CREDIT_NOTE')
      AND cp.voided_at IS NULL
) p
WHERE o.deleted_at IS NULL;

-- Pagos y notas de crédito vigentes, sin borradores, anulados ni pedidos eliminados.
CREATE VIEW mcp.pago WITH (security_barrier = true) AS
SELECT
    cp.id AS pago_id,
    cp.order_id AS pedido_id,
    cp.kind = 'CREDIT_NOTE' AS es_nota_credito,
    NULLIF(cp.method, '') AS forma,
    ABS(cp.amount) AS monto,
    cp.due_date::date AS fecha,
    -- created_at está en UTC: se pasa al día argentino.
    (cp.created_at AT TIME ZONE 'UTC' AT TIME ZONE 'America/Argentina/Buenos_Aires')::date AS cargado,
    cp.notes AS nota,
    COALESCE(cp.attachment_url, '') <> '' AS tiene_adjunto
FROM public.collection_payment cp
JOIN public."order" o ON o.id = cp.order_id
WHERE o.deleted_at IS NULL
  AND cp.kind IN ('PAYMENT', 'CREDIT_NOTE')
  AND cp.voided_at IS NULL;

GRANT USAGE ON SCHEMA mcp TO mcp_reader;
GRANT SELECT ON
    mcp.deuda_abierta,
    mcp.dia_compra,
    mcp.cliente,
    mcp.cliente_empresa,
    mcp.cliente_sucursal,
    mcp.cliente_lugar_entrega,
    mcp.cliente_contacto,
    mcp.cliente_documento,
    mcp.empresa,
    mcp.empresa_documento,
    mcp.empresa_catalogo,
    mcp.empresa_catalogo_documento,
    mcp.pedido,
    mcp.pago
TO mcp_reader;

-- Control: mcp_reader tiene que poder leer esas vistas y nada más.
DO $$
DECLARE
    vistas CONSTANT regclass[] := ARRAY[
        'mcp.deuda_abierta',
        'mcp.dia_compra',
        'mcp.cliente',
        'mcp.cliente_empresa',
        'mcp.cliente_sucursal',
        'mcp.cliente_lugar_entrega',
        'mcp.cliente_contacto',
        'mcp.cliente_documento',
        'mcp.empresa',
        'mcp.empresa_documento',
        'mcp.empresa_catalogo',
        'mcp.empresa_catalogo_documento',
        'mcp.pedido',
        'mcp.pago'
    ]::regclass[];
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
        WHEN c.oid = ANY (vistas) THEN
            has_table_privilege('mcp_reader', c.oid, 'INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER')
        ELSE has_table_privilege('mcp_reader', c.oid, 'SELECT, INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER')
          OR has_any_column_privilege('mcp_reader', c.oid, 'SELECT, INSERT, UPDATE, REFERENCES')
      END;
    IF sobra IS NOT NULL THEN
        RAISE EXCEPTION 'mcp_reader tiene permisos de más sobre: %', sobra;
    END IF;
END $$;

COMMIT;
