"""Pedidos, deudas, calendario y clientes sin compras."""

from calendar import monthrange
from collections import defaultdict
from datetime import date, timedelta

from psycopg import Connection
from pydantic import BaseModel, Field

from comun import (
    Entidad,
    ErrorDeUso,
    Momento,
    Paginado,
    Respuesta,
    ars,
    ars_texto,
    cabecera,
    iso,
    leer_clientes,
    leer_empresas,
    normalizar,
    paginar,
    resolver,
    texto,
    validar_opcion,
    validar_pagina,
    validar_rango,
)
from reporte import limpiar, nombre_cliente, nombre_empresa

# Las cuatro situaciones de backend/models.py (estado_cobranza_de), sobre mcp.pedido.
ESTADO_COBRANZA = """CASE
    WHEN fecha_cobro IS NOT NULL THEN 'COBRADO'
    WHEN vencimiento < %(hoy)s THEN 'ATRASADO'
    WHEN entrega_para_vencimiento <= %(hoy)s THEN 'A_COBRAR'
    ELSE 'EN_CAMINO'
END"""
# LogisticsStatus.status de la app.
ESTADO_ENTREGA = """CASE
    WHEN entrega_real IS NOT NULL THEN 'ENTREGADO'
    WHEN entrega_estimada < %(utc)s THEN 'ATRASADO'
    ELSE 'EN_CAMINO'
END"""
PEDIDOS = f"(SELECT p.*, {ESTADO_COBRANZA} AS estado_cobranza, {ESTADO_ENTREGA} AS estado_entrega FROM mcp.pedido p) p"

LARGO_LISTA = 300  # caracteres de productos y nota en los listados
LARGO_DETALLE = 10_000
MAX_PAGOS_LISTA = 6
MAX_PAGOS_DETALLE = 100
MAX_DIAS_CALENDARIO = 366

ESTADOS_ENTREGA = ("todos", "entregado", "atrasado", "en_camino")
SITUACIONES = ("abiertas", "pendientes", "vencidas", "cobradas", "pagadas_sin_marcar")
TIPOS_EVENTO = ("todos", "entrega", "cobranza", "cumpleanos")
TRAMOS = ("todos", "1_a_2_meses", "2_a_3_meses", "3_meses_o_mas", "nunca")
AGRUPACIONES = ("cliente", "cliente_y_empresa")

AVISO_ENTREGA = (
    "Las entregas son casi siempre estimaciones: entrega_real suele ser una copia de la estimada o el "
    "día en que se marcó, no una confirmación del transporte."
)
AVISO_FACTURA = "El sistema no guarda número de factura, solo el tipo de comprobante."


# ---------------------------------------------------------------- modelos


class Pago(BaseModel):
    tipo: str = Field(description="pago o nota_de_credito")
    fecha: str | None = Field(description="Fecha del pago; en cheques puede ser la de cobro del cheque")
    cargado: str | None = Field(description="Día en que se cargó en el sistema")
    forma: str | None
    monto_ars: str | None
    tiene_adjunto: bool


class PagoDetalle(Pago):
    nota: str | None


class Pedido(BaseModel):
    pedido_id: int
    cliente_id: int
    cliente: str
    empresa_id: int
    empresa: str
    sucursal: str | None
    fecha_pedido: str
    entrega_estimada: str | None
    entrega_real: str | None = Field(description="Fecha cargada como real; puede ser copia de la estimada")
    entrega_real_igual_a_estimada: bool = Field(
        description="true: la fecha real coincide con la estimada, probablemente no se confirmó"
    )
    estado_entrega: str = Field(description="ENTREGADO, ATRASADO o EN_CAMINO")
    productos: str | None = Field(description="Texto libre; null: no se cargó qué productos eran")
    nota: str | None
    importe_ars: str | None = Field(description="null: sin monto cargado; no es cero")
    importe_texto: str
    comprobante: str | None = Field(description="FACTURA o REMITO; no hay número")
    forma_pago: str | None
    plazo_pago_dias: int
    vencimiento: str | None
    estado_cobranza: str = Field(description="COBRADO, ATRASADO, A_COBRAR o EN_CAMINO")


class Totales(BaseModel):
    cantidad: int
    cantidad_sin_monto: int = Field(description="NO están sumados en los totales")
    importe_ars: str
    importe_texto: str


class Pedidos(Respuesta):
    pedidos: list[Pedido] = Field(description="Del más nuevo al más viejo")
    totales: Totales = Field(description="De todos los pedidos que cumplen los filtros")
    paginado: Paginado


class DetallePedido(Respuesta):
    pedido: Pedido
    demora_estimada_dias: int | None
    plazo_origen: str = Field(description="De dónde sale el plazo: pedido, empresa o por_defecto (30)")
    vencimiento_origen: str | None = Field(
        description="cargado: fecha escrita en la cobranza; calculado: entrega + plazo"
    )
    entrega_usada_para_vencimiento: str | None
    entrega_usada_origen: str | None = Field(
        description="real, cobranza (cargada en la cobranza, puede ser provisoria) o estimada"
    )
    tiene_registro_de_cobranza: bool
    fecha_cobro: str | None
    pagado_ars: str
    saldo_ars: str | None
    saldo_texto: str
    tiene_adjuntos: bool
    pagos: list[PagoDetalle]
    cantidad_pagos: int


class Deuda(BaseModel):
    pedido_id: int
    cliente_id: int
    cliente: str
    empresa_id: int
    empresa: str
    estado: str = Field(description="COBRADO, ATRASADO, A_COBRAR o EN_CAMINO")
    fecha_pedido: str
    comprobante: str | None = Field(description="FACTURA o REMITO; no hay número")
    tiene_adjuntos: bool
    vencimiento: str | None
    dias_vencida: int = Field(description="0 si no está vencida o ya se cobró")
    plazo_pago_dias: int
    monto_cargado: bool = Field(description="false: la deuda existe pero no tiene monto; no es cero")
    monto_ars: str | None = Field(description="Importe original")
    pagado_ars: str = Field(description="Suma de pagos y notas de crédito registrados")
    saldo_ars: str | None = Field(description="Lo que falta cobrar; null sin monto; 0 si está cobrada")
    saldo_texto: str
    fecha_cobro: str | None
    forma_cobro: str | None
    pagos: list[Pago] = Field(description=f"Hasta {MAX_PAGOS_LISTA}; el resto en detalle_pedido")
    cantidad_pagos: int


class TotalesDeuda(BaseModel):
    cantidad: int
    cantidad_sin_monto: int = Field(description="Deudas que NO están sumadas en los totales")
    monto_ars: str
    saldo_ars: str
    saldo_texto: str


class Deudas(Respuesta):
    situacion: str
    deudas: list[Deuda]
    totales: TotalesDeuda = Field(description="De todas las deudas que cumplen los filtros")
    paginado: Paginado


class Evento(BaseModel):
    fecha: str
    tipo: str = Field(description="entrega (estimada), cobranza (vencimiento) o cumpleanos")
    titulo: str
    cliente_id: int
    pedido_id: int | None
    estado_cobranza: str | None = Field(
        description="COBRADO, ATRASADO, A_COBRAR, EN_CAMINO o SIN_COBRANZA; null en cumpleaños"
    )
    dias_atraso: int = Field(description="Días de atraso del pago, no de la entrega")


class Calendario(Respuesta):
    desde: str
    hasta: str = Field(description="Incluido")
    eventos: list[Evento]
    cantidad_por_tipo: dict[str, int]
    paginado: Paginado


class SinCompra(BaseModel):
    cliente_id: int
    cliente: str
    tramo: str
    ultima_compra: str
    dias_sin_comprar: int
    empresas: list[str] = Field(description="A qué empresa le compró esa última vez")


class NuncaCompro(BaseModel):
    cliente_id: int
    cliente: str
    fecha_incorporacion: str | None


class SinCompras(Respuesta):
    agrupado_por: str
    cantidad_por_tramo: dict[str, int]
    sin_comprar: list[SinCompra] = Field(description="De la última compra más reciente a la más vieja")
    nunca_compraron: list[NuncaCompro] = Field(description="Solo se llena con tramo=nunca")
    paginado: Paginado


# ---------------------------------------------------------------- pedidos


def _filtros(
    conn: Connection, cliente: str | None, cliente_id: int | None,
    empresa: str | None, empresa_id: int | None,
) -> tuple[Entidad | None, Entidad | None]:  # fmt: skip
    return (
        resolver(leer_clientes(conn), "cliente", cliente, cliente_id),
        resolver(leer_empresas(conn), "empresa", empresa, empresa_id),
    )


def _aviso_filtros(cliente: Entidad | None, empresa: Entidad | None) -> str | None:
    partes = [f"{t}: {e.nombre}" for t, e in (("cliente", cliente), ("empresa", empresa)) if e]
    return f"Filtrado por {', '.join(partes)}." if partes else None


def _donde(params: dict, *condiciones: tuple[str, str, object]) -> str:
    """WHERE con parámetros: (nombre, condición fija, valor). Los valores en None no filtran."""
    usadas = []
    for nombre, sql, valor in condiciones:
        if valor is not None:
            params[nombre] = valor
            usadas.append(sql)
    return " AND ".join(usadas) or "true"


def _pedido(f: dict, largo: int) -> Pedido:
    estimada = iso(f["entrega_estimada"])
    real = iso(f["entrega_real"])
    return Pedido(
        pedido_id=f["pedido_id"],
        cliente_id=f["cliente_id"],
        cliente=nombre_cliente(f["razon_social"], f["fantasia"]),
        empresa_id=f["empresa_id"],
        empresa=nombre_empresa(f["empresa"], f["marca"]),
        sucursal=texto(f["sucursal"]),
        fecha_pedido=iso(f["fecha_pedido"]),
        entrega_estimada=estimada,
        entrega_real=real,
        entrega_real_igual_a_estimada=real is not None and real == estimada,
        estado_entrega=f["estado_entrega"],
        productos=texto(f["descripcion"], largo),
        nota=texto(f["nota"], largo),
        importe_ars=ars(f["importe"]),
        importe_texto=ars_texto(f["importe"]),
        comprobante=texto(f["comprobante"]),
        forma_pago=texto(f["forma_pago"]),
        plazo_pago_dias=f["plazo_pago_dias"],
        vencimiento=iso(f["vencimiento"]),
        estado_cobranza=f["estado_cobranza"],
    )


def listar_pedidos(
    conn: Connection, momento: Momento, *, cliente: str | None, cliente_id: int | None,
    empresa: str | None, empresa_id: int | None, desde: str | None, hasta: str | None,
    estado_entrega: str, limite: int, desde_fila: int,
) -> Pedidos:  # fmt: skip
    validar_pagina(limite, desde_fila)
    estado = validar_opcion("estado_entrega", estado_entrega, ESTADOS_ENTREGA)
    d, h = validar_rango("desde", desde, "hasta", hasta)
    c, e = _filtros(conn, cliente, cliente_id, empresa, empresa_id)
    params = momento.params
    donde = _donde(
        params,
        ("cliente", "cliente_id = %(cliente)s", c and c.id),
        ("empresa", "empresa_id = %(empresa)s", e and e.id),
        ("desde", "fecha_pedido >= %(desde)s", d),
        ("hasta", "fecha_pedido <= %(hasta)s", h),
        ("estado", "estado_entrega = %(estado)s", None if estado == "todos" else estado.upper()),
    )
    t = conn.execute(
        f"SELECT count(*) AS n, count(*) FILTER (WHERE importe IS NULL) AS sin_monto, "
        f"COALESCE(sum(importe), 0) AS importe FROM {PEDIDOS} WHERE {donde}",
        params,
    ).fetchone()
    filas = conn.execute(
        f"SELECT * FROM {PEDIDOS} WHERE {donde} "
        "ORDER BY fecha_pedido DESC, pedido_id DESC LIMIT %(limite)s OFFSET %(desde_fila)s",
        {**params, "limite": limite, "desde_fila": desde_fila},
    )
    pedidos, paginado = paginar([_pedido(f, LARGO_LISTA) for f in filas], t["n"], desde_fila)
    return Pedidos(
        **cabecera(
            momento,
            _aviso_filtros(c, e),
            AVISO_ENTREGA,
            _aviso_sin_monto(t["sin_monto"]),
            "Incluye clientes y empresas archivados; no incluye pedidos eliminados.",
        ),
        pedidos=pedidos,
        totales=Totales(
            cantidad=t["n"],
            cantidad_sin_monto=t["sin_monto"],
            importe_ars=ars(t["importe"]),
            importe_texto=ars_texto(t["importe"]),
        ),
        paginado=paginado,
    )


def _aviso_sin_monto(cantidad: int) -> str | None:
    if not cantidad:
        return None
    return f"Sin monto cargado: {cantidad}. No están sumados en los totales y no valen cero."


def detalle_pedido(conn: Connection, momento: Momento, pedido_id: int) -> DetallePedido:
    f = conn.execute(
        f"SELECT * FROM {PEDIDOS} WHERE pedido_id = %(id)s", {**momento.params, "id": pedido_id}
    ).fetchone()
    if f is None:
        raise ErrorDeUso(f"No existe el pedido {pedido_id}, o fue eliminado.")
    pagos = _pagos(conn, [pedido_id])[pedido_id]
    pedido = _pedido(f, LARGO_DETALLE)
    origen = None
    if f["vencimiento"]:
        origen = "cargado" if f["vencimiento_cargado"] else "calculado"
    return DetallePedido(
        **cabecera(
            momento,
            AVISO_ENTREGA,
            AVISO_FACTURA,
            _aviso_sin_monto(int(f["importe"] is None)),
            "Los pagos registrados cubren el importe, pero el pedido no está marcado como cobrado."
            if f["pagada_sin_registrar"]
            else None,
        ),
        pedido=pedido,
        demora_estimada_dias=f["demora_estimada_dias"],
        plazo_origen=f["plazo_origen"],
        vencimiento_origen=origen,
        entrega_usada_para_vencimiento=iso(f["entrega_para_vencimiento"]),
        entrega_usada_origen=f["entrega_origen"],
        tiene_registro_de_cobranza=f["tiene_cobranza"],
        fecha_cobro=iso(f["fecha_cobro"]),
        pagado_ars=ars(f["pagado"]),
        saldo_ars=ars(_saldo(f)),
        saldo_texto=ars_texto(_saldo(f)),
        tiene_adjuntos=f["adjuntos"] > 0,
        pagos=[
            PagoDetalle(**_pago(p), nota=texto(p["nota"], LARGO_LISTA)) for p in pagos[:MAX_PAGOS_DETALLE]
        ],
        cantidad_pagos=len(pagos),
    )


# ---------------------------------------------------------------- deudas


def _saldo(f: dict):
    """Una deuda marcada como cobrada no debe nada, aunque no se hayan cargado los pagos."""
    if f["saldo"] is None or f["fecha_cobro"] is None:
        return f["saldo"]
    return f["saldo"] * 0


def _pagos(conn: Connection, pedidos: list[int]) -> dict[int, list[dict]]:
    por_pedido = defaultdict(list)
    for f in conn.execute(
        "SELECT * FROM mcp.pago WHERE pedido_id = ANY(%s) "
        "ORDER BY COALESCE(fecha, cargado), pago_id",
        [pedidos],
    ):
        por_pedido[f["pedido_id"]].append(f)
    return por_pedido


def _pago(p: dict) -> dict:
    return {
        "tipo": "nota_de_credito" if p["es_nota_credito"] else "pago",
        "fecha": iso(p["fecha"]),
        "cargado": iso(p["cargado"]),
        "forma": texto(p["forma"]),
        "monto_ars": ars(p["monto"]),
        "tiene_adjunto": p["tiene_adjunto"],
    }


def listar_deudas(
    conn: Connection, momento: Momento, *, situacion: str, cliente: str | None,
    cliente_id: int | None, empresa: str | None, empresa_id: int | None, vence_desde: str | None,
    vence_hasta: str | None, cobro_desde: str | None, cobro_hasta: str | None, limite: int,
    desde_fila: int,
) -> Deudas:  # fmt: skip
    validar_pagina(limite, desde_fila)
    situacion = validar_opcion("situacion", situacion, SITUACIONES)
    vd, vh = validar_rango("vence_desde", vence_desde, "vence_hasta", vence_hasta)
    cd, ch = validar_rango("cobro_desde", cobro_desde, "cobro_hasta", cobro_hasta)
    if (cd or ch) and situacion != "cobradas":
        raise ErrorDeUso("cobro_desde y cobro_hasta solo sirven con situacion=cobradas.")
    c, e = _filtros(conn, cliente, cliente_id, empresa, empresa_id)
    params = momento.params
    # Una deuda ya pagada pero sin marcar no se reclama: va aparte, igual que en reporte_del_dia.
    en_situacion = {
        "abiertas": "fecha_cobro IS NULL AND NOT pagada_sin_registrar",
        "pendientes": "estado_cobranza IN ('A_COBRAR', 'EN_CAMINO') AND NOT pagada_sin_registrar",
        "vencidas": "estado_cobranza = 'ATRASADO' AND NOT pagada_sin_registrar",
        "cobradas": "estado_cobranza = 'COBRADO'",
        "pagadas_sin_marcar": "pagada_sin_registrar",
    }
    comunes = _donde(
        params,
        ("cliente", "cliente_id = %(cliente)s", c and c.id),
        ("empresa", "empresa_id = %(empresa)s", e and e.id),
        ("vence_desde", "vencimiento >= %(vence_desde)s", vd),
        ("vence_hasta", "vencimiento <= %(vence_hasta)s", vh),
        ("cobro_desde", "fecha_cobro >= %(cobro_desde)s", cd),
        ("cobro_hasta", "fecha_cobro <= %(cobro_hasta)s", ch),
    )
    donde = f"{en_situacion[situacion]} AND {comunes}"
    orden = "fecha_cobro DESC" if situacion == "cobradas" else "vencimiento ASC NULLS LAST"
    t = conn.execute(
        f"SELECT count(*) AS n, count(*) FILTER (WHERE importe IS NULL) AS sin_monto, "
        f"COALESCE(sum(importe), 0) AS importe, "
        f"COALESCE(sum(saldo) FILTER (WHERE fecha_cobro IS NULL), 0) AS saldo, "
        f"count(*) FILTER (WHERE vencimiento IS NULL) AS sin_vencimiento, "
        f"count(*) FILTER (WHERE NOT tiene_cobranza) AS sin_registro "
        f"FROM {PEDIDOS} WHERE {donde}",
        params,
    ).fetchone()
    pagadas = 0
    if situacion in ("abiertas", "pendientes", "vencidas"):
        pagadas = conn.execute(
            f"SELECT count(*) AS n FROM {PEDIDOS} WHERE pagada_sin_registrar AND {comunes}", params
        ).fetchone()["n"]
    filas = conn.execute(
        f"SELECT * FROM {PEDIDOS} WHERE {donde} "
        f"ORDER BY {orden}, pedido_id LIMIT %(limite)s OFFSET %(desde_fila)s",
        {**params, "limite": limite, "desde_fila": desde_fila},
    ).fetchall()
    pagos = _pagos(conn, [f["pedido_id"] for f in filas])
    deudas, paginado = paginar(
        [_deuda(f, pagos[f["pedido_id"]], momento.hoy) for f in filas], t["n"], desde_fila
    )
    return Deudas(
        **cabecera(
            momento,
            _aviso_filtros(c, e),
            _aviso_sin_monto(t["sin_monto"]),
            AVISO_FACTURA,
            f"Pagadas sin marcar como cobradas, no listadas: {pagadas} (situacion=pagadas_sin_marcar)."
            if pagadas
            else None,
            f"Sin fecha de vencimiento, porque no hay entrega cargada: {t['sin_vencimiento']}."
            if t["sin_vencimiento"]
            else None,
            f"Pedidos sin registro de cobranza, que la pantalla Deudas de la app no muestra: "
            f"{t['sin_registro']}."
            if t["sin_registro"]
            else None,
            "Incluye clientes y empresas archivados; no incluye pedidos eliminados.",
        ),
        situacion=situacion,
        deudas=deudas,
        totales=TotalesDeuda(
            cantidad=t["n"],
            cantidad_sin_monto=t["sin_monto"],
            monto_ars=ars(t["importe"]),
            saldo_ars=ars(t["saldo"]),
            saldo_texto=ars_texto(t["saldo"]),
        ),
        paginado=paginado,
    )


def _deuda(f: dict, pagos: list[dict], hoy: date) -> Deuda:
    vencida = f["estado_cobranza"] == "ATRASADO"
    return Deuda(
        pedido_id=f["pedido_id"],
        cliente_id=f["cliente_id"],
        cliente=nombre_cliente(f["razon_social"], f["fantasia"]),
        empresa_id=f["empresa_id"],
        empresa=nombre_empresa(f["empresa"], f["marca"]),
        estado=f["estado_cobranza"],
        fecha_pedido=iso(f["fecha_pedido"]),
        comprobante=texto(f["comprobante"]),
        tiene_adjuntos=f["adjuntos"] > 0 or any(p["tiene_adjunto"] for p in pagos),
        vencimiento=iso(f["vencimiento"]),
        dias_vencida=(hoy - f["vencimiento"]).days if vencida else 0,
        plazo_pago_dias=f["plazo_pago_dias"],
        monto_cargado=f["importe"] is not None,
        monto_ars=ars(f["importe"]),
        pagado_ars=ars(f["pagado"]),
        saldo_ars=ars(_saldo(f)),
        saldo_texto=ars_texto(_saldo(f)),
        fecha_cobro=iso(f["fecha_cobro"]),
        forma_cobro=texto(f["forma_cobro"]) if f["fecha_cobro"] else None,
        pagos=[Pago(**_pago(p)) for p in pagos[:MAX_PAGOS_LISTA]],
        cantidad_pagos=len(pagos),
    )


# ---------------------------------------------------------------- calendario


def calendario(
    conn: Connection, momento: Momento, *, desde: str | None, hasta: str | None, tipo: str,
    cliente: str | None, cliente_id: int | None, empresa: str | None, empresa_id: int | None,
    limite: int, desde_fila: int,
) -> Calendario:  # fmt: skip
    """Los mismos eventos que /api/calendario/events de la app, con el último día incluido."""
    validar_pagina(limite, desde_fila)
    tipo = validar_opcion("tipo", tipo, TIPOS_EVENTO)
    d, h = validar_rango("desde", desde, "hasta", hasta)
    d = d or (min(momento.hoy, h) if h else momento.hoy)
    h = h or d + timedelta(days=30)
    if (h - d).days >= MAX_DIAS_CALENDARIO:
        raise ErrorDeUso(f"El período no puede pasar de {MAX_DIAS_CALENDARIO} días: pedilo en partes.")
    c, e = _filtros(conn, cliente, cliente_id, empresa, empresa_id)
    params = {**momento.params, "desde": d, "hasta": h}
    donde = _donde(
        params,
        ("cliente", "cliente_id = %(cliente)s", c and c.id),
        ("empresa", "empresa_id = %(empresa)s", e and e.id),
    )
    eventos = []
    if tipo in ("todos", "entrega"):
        filas = conn.execute(
            f"SELECT *, entrega_estimada::date AS dia FROM {PEDIDOS} WHERE {donde} "
            "AND entrega_real IS NULL AND entrega_estimada::date BETWEEN %(desde)s AND %(hasta)s",
            params,
        )
        eventos += [_evento(f, "entrega", "Entrega estimada", momento.hoy) for f in filas]
    if tipo in ("todos", "cobranza"):
        filas = conn.execute(
            f"SELECT *, vencimiento AS dia FROM {PEDIDOS} WHERE {donde} "
            "AND tiene_cobranza AND fecha_cobro IS NULL "
            "AND vencimiento BETWEEN %(desde)s AND %(hasta)s",
            params,
        )
        eventos += [_evento(f, "cobranza", "Cobranza", momento.hoy) for f in filas]
    if tipo in ("todos", "cumpleanos"):
        eventos += _cumpleanos(conn, d, h, c, e)
    eventos.sort(key=lambda ev: (ev.fecha, TIPOS_EVENTO.index(ev.tipo), ev.titulo, ev.pedido_id or 0))
    cantidades = {t: sum(ev.tipo == t for ev in eventos) for t in TIPOS_EVENTO[1:]}
    pagina, paginado = paginar(eventos[desde_fila : desde_fila + limite], len(eventos), desde_fila)
    return Calendario(
        **cabecera(
            momento,
            _aviso_filtros(c, e),
            "Las entregas son estimadas y solo aparecen las que no se marcaron como entregadas; las "
            "cobranzas caen en su vencimiento y solo aparecen las no cobradas.",
        ),
        desde=d.isoformat(),
        hasta=h.isoformat(),
        eventos=pagina,
        cantidad_por_tipo=cantidades,
        paginado=paginado,
    )


def _evento(f: dict, tipo: str, rotulo: str, hoy: date) -> Evento:
    atraso = (hoy - f["vencimiento"]).days if f["vencimiento"] else 0
    cliente = nombre_cliente(f["razon_social"], f["fantasia"])
    return Evento(
        fecha=iso(f["dia"]),
        tipo=tipo,
        titulo=f"{rotulo}: {cliente} - {nombre_empresa(f['empresa'], f['marca'])}",
        cliente_id=f["cliente_id"],
        pedido_id=f["pedido_id"],
        estado_cobranza=f["estado_cobranza"] if f["tiene_cobranza"] else "SIN_COBRANZA",
        dias_atraso=max(atraso, 0),
    )


def _cumpleanos(
    conn: Connection, desde: date, hasta: date, cliente: Entidad | None, empresa: Entidad | None
) -> list[Evento]:
    params: dict = {}
    donde = _donde(
        params,
        ("cliente", "k.cliente_id = %(cliente)s", cliente and cliente.id),
        ("empresa",
         "EXISTS (SELECT FROM mcp.cliente_empresa v WHERE v.cliente_id = k.cliente_id "
         "AND v.empresa_id = %(empresa)s)", empresa and empresa.id),
    )  # fmt: skip
    eventos = []
    for f in conn.execute(
        "SELECT k.*, c.razon_social, c.fantasia FROM mcp.cliente_contacto k "
        f"JOIN mcp.cliente c USING (cliente_id) WHERE k.cumple_mes IS NOT NULL AND {donde}",
        params,
    ):
        puesto = limpiar(f["puesto"])
        for anio in range(desde.year, hasta.year + 1):
            try:
                dia = date(anio, f["cumple_mes"], f["cumple_dia"])
            except ValueError:  # 29 de febrero: la app tampoco lo muestra en años comunes
                continue
            if desde <= dia <= hasta:
                eventos.append(
                    Evento(
                        fecha=dia.isoformat(),
                        tipo="cumpleanos",
                        titulo=f"Cumpleaños: {limpiar(f['nombre'])}{f' ({puesto})' if puesto else ''} - "
                        f"{nombre_cliente(f['razon_social'], f['fantasia'])}",
                        cliente_id=f["cliente_id"],
                        pedido_id=None,
                        estado_cobranza=None,
                        dias_atraso=0,
                    )
                )
    return eventos


# ---------------------------------------------------------------- clientes sin compras


def restar_meses(dia: date, meses: int) -> date:
    """Mismo día del mes, o el último si no existe: 31/03 menos un mes es 28/02."""
    anio, mes = divmod(dia.year * 12 + dia.month - 1 - meses, 12)
    return date(anio, mes + 1, min(dia.day, monthrange(anio, mes + 1)[1]))


def tramo_de(ultima: date, hoy: date) -> str | None:
    """None: compró hace menos de un mes."""
    if ultima > restar_meses(hoy, 1):
        return None
    if ultima > restar_meses(hoy, 2):
        return TRAMOS[1]
    if ultima > restar_meses(hoy, 3):
        return TRAMOS[2]
    return TRAMOS[3]


def clientes_sin_compras(
    conn: Connection, momento: Momento, *, tramo: str, agrupar_por: str, empresa: str | None,
    empresa_id: int | None, limite: int, desde_fila: int,
) -> SinCompras:  # fmt: skip
    validar_pagina(limite, desde_fila)
    tramo = validar_opcion("tramo", tramo, TRAMOS)
    agrupar_por = validar_opcion("agrupar_por", agrupar_por, AGRUPACIONES)
    por_par = agrupar_por == "cliente_y_empresa"
    empresas = {e.id: e for e in leer_empresas(conn)}
    elegida = resolver(list(empresas.values()), "empresa", empresa, empresa_id)
    clientes = {c.id: c for c in leer_clientes(conn) if not c.archivada}

    # Última compra de cada par; un pedido con fecha futura cuenta como compra reciente.
    ultimas: dict[tuple, dict[int, date]] = defaultdict(dict)
    con_compras = set()
    for f in conn.execute(
        "SELECT cliente_id, empresa_id, max(fecha_pedido) AS ultima FROM mcp.pedido "
        "GROUP BY cliente_id, empresa_id"
    ):
        cid, eid = f["cliente_id"], f["empresa_id"]
        if cid not in clientes or (elegida and eid != elegida.id):
            continue
        con_compras.add(cid)
        if por_par and empresas[eid].archivada and not elegida:
            continue
        ultimas[(cid, eid) if por_par else (cid,)][eid] = f["ultima"]

    filas = []
    for clave, por_empresa in ultimas.items():
        ultima = max(por_empresa.values())
        if (cual := tramo_de(ultima, momento.hoy)) is None:
            continue
        filas.append(
            SinCompra(
                cliente_id=clave[0],
                cliente=clientes[clave[0]].nombre,
                tramo=cual,
                ultima_compra=ultima.isoformat(),
                dias_sin_comprar=(momento.hoy - ultima).days,
                empresas=sorted(empresas[e].nombre for e, dia in por_empresa.items() if dia == ultima),
            )
        )
    filas.sort(key=lambda f: (f.dias_sin_comprar, normalizar(f.cliente), f.cliente_id, f.empresas))

    candidatos = set(clientes) - con_compras
    if elegida:  # con una empresa puntual, solo los que tienen vínculo cargado con ella
        candidatos &= {
            f["cliente_id"]
            for f in conn.execute(
                "SELECT cliente_id FROM mcp.cliente_empresa WHERE empresa_id = %s", [elegida.id]
            )
        }
    altas = {
        f["cliente_id"]: f["fecha_incorporacion"]
        for f in conn.execute("SELECT cliente_id, fecha_incorporacion FROM mcp.cliente")
    }
    nunca = [
        NuncaCompro(cliente_id=i, cliente=clientes[i].nombre, fecha_incorporacion=iso(altas[i]))
        for i in sorted(candidatos, key=lambda i: (normalizar(clientes[i].nombre), i))
    ]
    cantidades = {t: sum(f.tramo == t for f in filas) for t in TRAMOS[1:4]} | {"nunca": len(nunca)}
    lista = nunca if tramo == "nunca" else [f for f in filas if tramo in ("todos", f.tramo)]
    pagina, paginado = paginar(lista[desde_fila : desde_fila + limite], len(lista), desde_fila)
    hoy = momento.hoy
    return SinCompras(
        **cabecera(
            momento,
            _aviso_filtros(None, elegida),
            f"Meses calendario: 1 mes = última compra hasta el {restar_meses(hoy, 1):%d/%m/%Y}; "
            f"2 meses, hasta el {restar_meses(hoy, 2):%d/%m/%Y}; 3 meses, hasta el "
            f"{restar_meses(hoy, 3):%d/%m/%Y}.",
            "Cuenta por cliente y empresa: puede seguir comprándole a otras."
            if por_par or elegida
            else "Cuenta por cliente: no le compró a ninguna empresa desde esa fecha.",
            f"Aparte, {len(nunca)} nunca compraron (tramo=nunca)." if tramo != "nunca" and nunca else None,
            "No incluye clientes archivados ni pedidos eliminados.",
        ),
        agrupado_por=agrupar_por,
        cantidad_por_tramo=cantidades,
        sin_comprar=[] if tramo == "nunca" else pagina,
        nunca_compraron=pagina if tramo == "nunca" else [],
        paginado=paginado,
    )
