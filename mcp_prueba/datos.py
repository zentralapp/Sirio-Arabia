"""Lectura de la base con el rol mcp_reader: solo las vistas del esquema mcp (sql/)."""

from datetime import date

import psycopg
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row

from reporte import ComprasPar, DeudaAbierta, fin_de_hoy, nombre_cliente, nombre_empresa

ROL = "mcp_reader"
TIMEOUT_CONEXION_S = 5
TIMEOUT_CONSULTA_MS = 10_000


def problema_en_url(url: str) -> str | None:
    """Motivo por el que no se puede usar la URL, sin repetir nada de su contenido."""
    if not url:
        return "falta"
    try:
        usuario = conninfo_to_dict(url).get("user")
    except psycopg.Error:
        return "no es una URL de PostgreSQL válida"
    if usuario != ROL:
        return f"tiene que usar el rol {ROL}, no el de la app"
    return None


def leer(url: str, hoy: date) -> tuple[list[DeudaAbierta], list[ComprasPar]]:
    """Deudas vencidas, que vencen "hoy" o sin vencimiento, y días de compra hasta hoy."""
    with psycopg.connect(
        url, connect_timeout=TIMEOUT_CONEXION_S, application_name="mcp_reporte"
    ) as conn:
        conn.read_only = True
        conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ  # misma foto en las dos consultas
        conn.execute("SELECT set_config('statement_timeout', %s, true)", [str(TIMEOUT_CONSULTA_MS)])
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT pedido_id, razon_social, fantasia, empresa, marca,
                       vencimiento, saldo, pagada_sin_registrar
                FROM mcp.deuda_abierta
                WHERE vencimiento <= %s OR vencimiento IS NULL
                """,
                [fin_de_hoy(hoy)],
            )
            deudas = [
                DeudaAbierta(
                    pedido_id=f["pedido_id"],
                    cliente=nombre_cliente(f["razon_social"], f["fantasia"]),
                    empresa=nombre_empresa(f["empresa"], f["marca"]),
                    vencimiento=f["vencimiento"],
                    saldo=f["saldo"],
                    pagada_sin_registrar=f["pagada_sin_registrar"],
                )
                for f in cur
            ]
            cur.execute(
                """
                SELECT cliente_id, razon_social, fantasia, empresa, marca,
                       array_agg(dia ORDER BY dia) AS dias
                FROM mcp.dia_compra
                WHERE dia <= %s
                GROUP BY cliente_id, empresa_id, razon_social, fantasia, empresa, marca
                ORDER BY cliente_id, empresa_id
                """,
                [hoy],
            )
            compras = [
                ComprasPar(
                    cliente_id=f["cliente_id"],
                    cliente=nombre_cliente(f["razon_social"], f["fantasia"]),
                    empresa=nombre_empresa(f["empresa"], f["marca"]),
                    dias=f["dias"],
                )
                for f in cur
            ]
    return deudas, compras
