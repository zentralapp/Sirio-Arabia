-- Deshace 01_mcp_reader.sql. Idempotente. No toca ninguna tabla de la app.
--
--   psql "$URL_ADMIN" -X -v ON_ERROR_STOP=1 -f sql/99_rollback.sql
--
-- Al correrlo, el servidor MCP deja de poder leer y todas las herramientas responden con error.
-- Borra también el rol y su contraseña. Para volver solo a la versión anterior: 98_volver_a_reporte.sql.

BEGIN;
SET LOCAL lock_timeout = '5s';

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
-- Sin CASCADE: si alguien agregó otra cosa al esquema, frena en vez de borrarla.
DROP SCHEMA IF EXISTS mcp;

DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'mcp_reader') THEN
        PERFORM pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = 'mcp_reader';
        DROP ROLE mcp_reader;
    END IF;
END $$;

COMMIT;
