-- Quita las vistas agregadas después de reporte_del_dia. Idempotente. No toca ninguna tabla de la app.
--
--   psql "$URL_ADMIN" -X -v ON_ERROR_STOP=1 -f sql/98_volver_a_reporte.sql
--
-- reporte_del_dia sigue andando y el rol conserva su contraseña: es el estado de la versión
-- anterior. Las demás herramientas responden con error hasta volver a correr 01_mcp_reader.sql.

BEGIN;
SET LOCAL lock_timeout = '5s';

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

COMMIT;
