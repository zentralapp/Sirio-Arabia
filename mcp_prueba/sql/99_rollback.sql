-- Deshace 01_mcp_reader.sql. Idempotente. No toca ninguna tabla de la app.
--
--   psql "$URL_ADMIN" -X -v ON_ERROR_STOP=1 -f sql/99_rollback.sql
--
-- Al correrlo, el servidor MCP deja de poder leer y la herramienta responde con error.

BEGIN;
SET LOCAL lock_timeout = '5s';

DROP VIEW IF EXISTS mcp.deuda_abierta;
DROP VIEW IF EXISTS mcp.dia_compra;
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
