"""Clientes, empresas y catálogos. Cada función recibe una conexión abierta por datos.conectar."""

from psycopg import Connection
from pydantic import BaseModel, Field

from catalogo import MAX_BYTES, formato_legible, leer_planilla
from comun import (
    ErrorDeUso,
    Momento,
    Paginado,
    Respuesta,
    ars,
    ars_texto,
    cabecera,
    coincide,
    exigir,
    iso,
    leer_clientes,
    leer_empresas,
    normalizar,
    paginar,
    resolver,
    texto,
    validar_pagina,
)
from movimientos import ESTADO_COBRANZA
from reporte import limpiar, nombre_empresa

MAX_ANIDADOS = 40  # sucursales, lugares de entrega y contactos que entran en una ficha

AVISO_PLAZO = (
    "Plazos en días. El vencimiento de cada deuda usa el plazo del pedido; si falta, el de la empresa; "
    "si falta, 30. El plazo pactado con cada cliente es el que se propone al cargar un pedido."
)


# ---------------------------------------------------------------- modelos


class EmpresaDelCliente(BaseModel):
    empresa_id: int
    empresa: str
    relacion: str = Field(description="TRABAJA, TRABAJABA o A_INCORPORAR")
    plazo_pago_dias: int | None = Field(description="Plazo pactado con esa empresa; null: no cargado")
    plazo_de_la_empresa_dias: int | None = Field(description="Plazo general de la empresa")
    descuento: str | None = Field(description="Porcentaje")
    comprobante: str | None = Field(description="FACTURA o REMITO")
    empresa_archivada: bool


class ClienteResumen(BaseModel):
    cliente_id: int
    cliente: str
    archivado: bool
    provincia: str | None
    forma_pago_habitual: str | None
    empresas: list[str] = Field(description="Empresas con las que trabaja hoy")
    trabajaba: list[str] = Field(description="Empresas con las que ya no trabaja")
    a_incorporar: list[str] = Field(description="Empresas que falta incorporar")
    ultima_compra: str | None


class Clientes(Respuesta):
    clientes: list[ClienteResumen]
    paginado: Paginado


class LugarEntrega(BaseModel):
    nombre: str | None
    provincia: str | None
    horario: str | None
    contacto: str | None
    telefono: str | None
    nota: str | None


class Contacto(BaseModel):
    nombre: str | None
    puesto: str | None
    cumpleanos: str | None = Field(description="DD/MM, sin año")


class Documentos(BaseModel):
    categoria: str | None
    cantidad: int
    ultimo: str | None


class ResumenDeudas(BaseModel):
    abiertas: int
    vencidas: int
    abiertas_sin_monto: int = Field(description="No están sumadas en el saldo")
    saldo_ars: str
    saldo_texto: str


class FichaCliente(Respuesta):
    cliente_id: int
    cliente: str
    razon_social: str | None
    fantasia: str | None
    archivado: bool
    cuit: str | None
    telefono: str | None
    mail: str | None
    provincia: str | None
    direccion: str | None
    fecha_incorporacion: str | None
    forma_pago_habitual: str | None
    transporte: str | None
    transporte_contacto: str | None
    entrega_horario: str | None
    entrega_contacto: str | None
    entrega_telefono: str | None
    empresas: list[EmpresaDelCliente]
    sucursales: list[str]
    lugares_entrega: list[LugarEntrega]
    contactos: list[Contacto]
    documentos: list[Documentos]
    pedidos: int
    ultima_compra: str | None
    deudas: ResumenDeudas


class EstadoCatalogo(BaseModel):
    planilla: str = Field(description="legible, no_legible (cargada, pero no se puede leer desde acá) o no_hay")
    catalogos_en_documentos: int = Field(description="Archivos de catálogo: se ven solo en la app")


class EmpresaResumen(EstadoCatalogo):
    empresa_id: int
    empresa: str
    archivada: bool
    demora_estimada_dias: int | None
    plazo_pago_dias: int | None
    forma_pago: str | None
    clientes_que_trabajan: int
    tiene_catalogo: bool = Field(description="Hay planilla o catálogo en documentos")


class Empresas(Respuesta):
    empresas: list[EmpresaResumen]
    paginado: Paginado


class ClienteDeEmpresa(BaseModel):
    cliente_id: int
    cliente: str
    archivado: bool
    relacion: str | None = Field(
        description="TRABAJA, TRABAJABA o A_INCORPORAR; null: tiene pedidos pero no vínculo cargado"
    )
    plazo_pago_dias: int | None = Field(description="Plazo pactado; null: no cargado")
    descuento: str | None
    pedidos: int = Field(description="0: nunca le compró")
    ultima_compra: str | None


class FichaEmpresa(EstadoCatalogo, Respuesta):
    empresa_id: int
    empresa: str
    archivada: bool
    cuit: str | None
    mail_pedido: str | None
    mail_pago: str | None
    demora_estimada_dias: int | None = Field(description="Días estimados entre la compra y la entrega")
    plazo_pago_dias: int | None
    plazo_usual: str | None = Field(description="Texto libre")
    forma_pago: str | None
    pedido_estandar: str | None
    nota_pedido: str | None
    notas: str | None
    tiene_cuenta_bancaria: bool = Field(description="Los datos de la cuenta se ven solo en la app")
    tiene_catalogo: bool = Field(description="Hay planilla o catálogo en documentos")
    documentos: list[Documentos]
    clientes: list[ClienteDeEmpresa] = Field(description="De la compra más reciente a la más vieja")
    paginado: Paginado = Field(description="Páginas de la lista de clientes")


class Catalogo(EstadoCatalogo, Respuesta):
    empresa_id: int
    empresa: str
    hay_planilla: bool
    archivo: str | None
    subida: str | None = Field(description="Fecha en que se subió la planilla")
    columnas: list[str] = Field(description="Títulos originales del archivo")
    filas: list[list[str]] = Field(description="Cada fila, en el orden de columnas")
    paginado: Paginado


# ---------------------------------------------------------------- clientes


def buscar_clientes(
    conn: Connection, momento: Momento, buscar: str | None, provincia: str | None,
    incluir_archivados: bool, limite: int, desde_fila: int,
) -> Clientes:  # fmt: skip
    validar_pagina(limite, desde_fila)
    datos = {
        f["cliente_id"]: f
        for f in conn.execute(
            "SELECT cliente_id, provincia, forma_pago_habitual FROM mcp.cliente"
        )
    }
    hallados = sorted(
        (
            e for e in leer_clientes(conn)
            if (incluir_archivados or not e.archivada)
            and (not buscar or coincide(buscar, e.nombre))
            and (not provincia or coincide(provincia, datos[e.id]["provincia"]))
        ),
        key=lambda e: (normalizar(e.nombre), e.id),
    )  # fmt: skip
    pagina = hallados[desde_fila : desde_fila + limite]
    ids = [e.id for e in pagina]
    empresas: dict[tuple[int, str], list[str]] = {}
    for f in conn.execute(
        """
        SELECT v.cliente_id, v.relacion, e.empresa, e.marca
        FROM mcp.cliente_empresa v JOIN mcp.empresa e USING (empresa_id)
        WHERE v.cliente_id = ANY(%s) AND NOT e.archivada
        ORDER BY e.empresa
        """,
        [ids],
    ):
        empresas.setdefault((f["cliente_id"], f["relacion"]), []).append(
            nombre_empresa(f["empresa"], f["marca"])
        )
    ultimas = {
        f["cliente_id"]: f["ultima"]
        for f in conn.execute(
            "SELECT cliente_id, max(fecha_pedido) AS ultima FROM mcp.pedido "
            "WHERE cliente_id = ANY(%s) GROUP BY cliente_id",
            [ids],
        )
    }
    filas, paginado = paginar(
        [
            ClienteResumen(
                cliente_id=e.id,
                cliente=e.nombre,
                archivado=e.archivada,
                provincia=texto(datos[e.id]["provincia"]),
                forma_pago_habitual=texto(datos[e.id]["forma_pago_habitual"]),
                empresas=empresas.get((e.id, "TRABAJA"), []),
                trabajaba=empresas.get((e.id, "TRABAJABA"), []),
                a_incorporar=empresas.get((e.id, "A_INCORPORAR"), []),
                ultima_compra=iso(ultimas.get(e.id)),
            )
            for e in pagina
        ],
        len(hallados),
        desde_fila,
    )
    return Clientes(
        **cabecera(momento, None if incluir_archivados else "No incluye clientes archivados."),
        clientes=filas,
        paginado=paginado,
    )


def ficha_cliente(
    conn: Connection, momento: Momento, cliente: str | None, cliente_id: int | None
) -> FichaCliente:
    elegido = exigir(resolver(leer_clientes(conn), "cliente", cliente, cliente_id), "cliente")
    uno = [elegido.id]
    c = conn.execute("SELECT * FROM mcp.cliente WHERE cliente_id = %s", uno).fetchone()
    empresas = conn.execute(
        """
        SELECT v.*, e.empresa, e.marca, e.archivada, e.plazo_pago_dias AS plazo_empresa
        FROM mcp.cliente_empresa v JOIN mcp.empresa e USING (empresa_id)
        WHERE v.cliente_id = %s
        ORDER BY v.relacion <> 'TRABAJA', e.empresa
        """,
        uno,
    ).fetchall()
    sucursales = conn.execute(
        "SELECT nombre FROM mcp.cliente_sucursal WHERE cliente_id = %s ORDER BY nombre", uno
    ).fetchall()
    lugares = conn.execute(
        "SELECT * FROM mcp.cliente_lugar_entrega WHERE cliente_id = %s ORDER BY nombre", uno
    ).fetchall()
    contactos = conn.execute(
        "SELECT * FROM mcp.cliente_contacto WHERE cliente_id = %s ORDER BY nombre, contacto_id", uno
    ).fetchall()
    t = conn.execute(
        f"""
        SELECT count(*) AS pedidos, max(fecha_pedido) AS ultima,
               count(*) FILTER (WHERE abierta) AS abiertas,
               count(*) FILTER (WHERE abierta AND estado = 'ATRASADO') AS vencidas,
               count(*) FILTER (WHERE abierta AND saldo IS NULL) AS sin_monto,
               COALESCE(sum(saldo) FILTER (WHERE abierta), 0) AS saldo
        FROM (SELECT p.*, {ESTADO_COBRANZA} AS estado,
                     fecha_cobro IS NULL AND NOT pagada_sin_registrar AS abierta
              FROM mcp.pedido p WHERE cliente_id = %(id)s) x
        """,
        {**momento.params, "id": elegido.id},
    ).fetchone()
    cortadas = max(len(sucursales), len(lugares), len(contactos)) > MAX_ANIDADOS
    return FichaCliente(
        **cabecera(
            momento,
            AVISO_PLAZO,
            "El cliente está archivado." if elegido.archivada else None,
            f"Se muestran hasta {MAX_ANIDADOS} sucursales, lugares y contactos: hay más en la app."
            if cortadas
            else None,
            f"Deudas abiertas sin monto cargado: {t['sin_monto']}; no están en el saldo."
            if t["sin_monto"]
            else None,
        ),
        cliente_id=elegido.id,
        cliente=elegido.nombre,
        razon_social=texto(c["razon_social"]),
        fantasia=texto(c["fantasia"]),
        archivado=elegido.archivada,
        cuit=texto(c["cuit"]),
        telefono=texto(c["telefono"]),
        mail=texto(c["mail"]),
        provincia=texto(c["provincia"]),
        direccion=texto(c["direccion_principal"]),
        fecha_incorporacion=iso(c["fecha_incorporacion"]),
        forma_pago_habitual=texto(c["forma_pago_habitual"]),
        transporte=texto(c["transporte_recomendado"]),
        transporte_contacto=texto(c["transporte_contacto"]),
        entrega_horario=texto(c["entrega_horario"]),
        entrega_contacto=texto(c["entrega_contacto"]),
        entrega_telefono=texto(c["entrega_telefono"]),
        empresas=[
            EmpresaDelCliente(
                empresa_id=f["empresa_id"],
                empresa=nombre_empresa(f["empresa"], f["marca"]),
                relacion=f["relacion"],
                plazo_pago_dias=f["plazo_pago_dias"],
                plazo_de_la_empresa_dias=f["plazo_empresa"],
                descuento=ars(f["descuento"]),
                comprobante=texto(f["comprobante"]),
                empresa_archivada=f["archivada"],
            )
            for f in empresas
        ],
        sucursales=[limpiar(f["nombre"]) for f in sucursales[:MAX_ANIDADOS]],
        lugares_entrega=[
            LugarEntrega(**{k: texto(f[k]) for k in LugarEntrega.model_fields})
            for f in lugares[:MAX_ANIDADOS]
        ],
        contactos=[
            Contacto(
                nombre=texto(f["nombre"]),
                puesto=texto(f["puesto"]),
                cumpleanos=f"{f['cumple_dia']:02}/{f['cumple_mes']:02}" if f["cumple_mes"] else None,
            )
            for f in contactos[:MAX_ANIDADOS]
        ],
        documentos=_documentos(conn, "mcp.cliente_documento", "cliente_id", elegido.id),
        pedidos=t["pedidos"],
        ultima_compra=iso(t["ultima"]),
        deudas=ResumenDeudas(
            abiertas=t["abiertas"],
            vencidas=t["vencidas"],
            abiertas_sin_monto=t["sin_monto"],
            saldo_ars=ars(t["saldo"]),
            saldo_texto=ars_texto(t["saldo"]),
        ),
    )


def _documentos(conn: Connection, vista: str, columna: str, id_: int) -> list[Documentos]:
    # vista y columna son constantes de este módulo, nunca texto de afuera.
    return [
        Documentos(categoria=texto(f["categoria"]), cantidad=f["cantidad"], ultimo=iso(f["ultimo"]))
        for f in conn.execute(
            f"SELECT categoria, count(*) AS cantidad, max(subido) AS ultimo FROM {vista} "
            f"WHERE {columna} = %s GROUP BY categoria ORDER BY categoria",
            [id_],
        )
    ]


# ---------------------------------------------------------------- empresas


def _catalogos(conn: Connection, empresa_id: int | None = None) -> dict[int, dict]:
    """Por empresa, los campos de EstadoCatalogo y tiene_catalogo.

    No descarga ningún archivo: una planilla dañada figura legible y recién falla al leerla.
    """
    return {
        f["empresa_id"]: {
            "planilla": "no_hay" if f["bytes"] is None
            else "legible" if 0 < f["bytes"] <= MAX_BYTES and formato_legible(f["archivo"])
            else "no_legible",
            "catalogos_en_documentos": f["documentos"],
            "tiene_catalogo": f["bytes"] is not None or f["documentos"] > 0,
        }
        for f in conn.execute(
            """
            SELECT e.empresa_id, k.archivo, k.bytes,
                   (SELECT count(*) FROM mcp.empresa_documento d
                    WHERE d.empresa_id = e.empresa_id AND d.categoria = 'CATALOGO') AS documentos
            FROM mcp.empresa e LEFT JOIN mcp.empresa_catalogo k USING (empresa_id)
            WHERE %(id)s::int IS NULL OR e.empresa_id = %(id)s
            """,
            {"id": empresa_id},
        )
    }  # fmt: skip


def _aviso_documentos(cantidad: int) -> str | None:
    if not cantidad:
        return None
    return (
        f"Tiene {cantidad} catálogo{'s' if cantidad > 1 else ''} como documento: se ve en la app, "
        "desde acá no se puede abrir."
    )


def buscar_empresas(
    conn: Connection, momento: Momento, buscar: str | None, incluir_archivadas: bool,
    limite: int, desde_fila: int,
) -> Empresas:  # fmt: skip
    validar_pagina(limite, desde_fila)
    datos = {
        f["empresa_id"]: f
        for f in conn.execute(
            """
            SELECT e.empresa_id, e.demora_estimada_dias, e.plazo_pago_dias, e.forma_pago,
                   (SELECT count(*) FROM mcp.cliente_empresa v JOIN mcp.cliente c USING (cliente_id)
                    WHERE v.empresa_id = e.empresa_id AND v.relacion = 'TRABAJA'
                      AND NOT c.archivado) AS clientes
            FROM mcp.empresa e
            """
        )
    }
    catalogos = _catalogos(conn)
    hallados = sorted(
        (
            e for e in leer_empresas(conn)
            if (incluir_archivadas or not e.archivada) and (not buscar or coincide(buscar, e.nombre))
        ),
        key=lambda e: (normalizar(e.nombre), e.id),
    )  # fmt: skip
    filas, paginado = paginar(
        [
            EmpresaResumen(
                empresa_id=e.id,
                empresa=e.nombre,
                archivada=e.archivada,
                demora_estimada_dias=datos[e.id]["demora_estimada_dias"],
                plazo_pago_dias=datos[e.id]["plazo_pago_dias"],
                forma_pago=texto(datos[e.id]["forma_pago"]),
                clientes_que_trabajan=datos[e.id]["clientes"],
                **catalogos[e.id],
            )
            for e in hallados[desde_fila : desde_fila + limite]
        ],
        len(hallados),
        desde_fila,
    )
    return Empresas(
        **cabecera(momento, None if incluir_archivadas else "No incluye empresas archivadas."),
        empresas=filas,
        paginado=paginado,
    )


def ficha_empresa(
    conn: Connection, momento: Momento, empresa: str | None, empresa_id: int | None,
    limite: int, desde_fila: int,
) -> FichaEmpresa:  # fmt: skip
    validar_pagina(limite, desde_fila)
    elegida = exigir(resolver(leer_empresas(conn), "empresa", empresa, empresa_id), "empresa")
    e = conn.execute("SELECT * FROM mcp.empresa WHERE empresa_id = %s", [elegida.id]).fetchone()
    nombres = {c.id: c for c in leer_clientes(conn)}
    clientes = conn.execute(
        """
        SELECT cliente_id, v.relacion, v.plazo_pago_dias, v.descuento,
               COALESCE(p.pedidos, 0) AS pedidos, p.ultima
        FROM (SELECT * FROM mcp.cliente_empresa WHERE empresa_id = %(id)s) v
        FULL JOIN (SELECT cliente_id, count(*) AS pedidos, max(fecha_pedido) AS ultima
                   FROM mcp.pedido WHERE empresa_id = %(id)s GROUP BY cliente_id) p USING (cliente_id)
        ORDER BY p.ultima DESC NULLS LAST, cliente_id
        """,
        {"id": elegida.id},
    ).fetchall()
    filas, paginado = paginar(
        [
            ClienteDeEmpresa(
                cliente_id=f["cliente_id"],
                cliente=nombres[f["cliente_id"]].nombre,
                archivado=nombres[f["cliente_id"]].archivada,
                relacion=f["relacion"],
                plazo_pago_dias=f["plazo_pago_dias"],
                descuento=ars(f["descuento"]),
                pedidos=f["pedidos"],
                ultima_compra=iso(f["ultima"]),
            )
            for f in clientes[desde_fila : desde_fila + limite]
        ],
        len(clientes),
        desde_fila,
    )
    return FichaEmpresa(
        **cabecera(
            momento,
            AVISO_PLAZO,
            "La demora es una estimación.",
            "La empresa está archivada." if elegida.archivada else None,
        ),
        empresa_id=elegida.id,
        empresa=elegida.nombre,
        archivada=elegida.archivada,
        cuit=texto(e["cuit"]),
        mail_pedido=texto(e["mail_pedido"]),
        mail_pago=texto(e["mail_pago"]),
        demora_estimada_dias=e["demora_estimada_dias"],
        plazo_pago_dias=e["plazo_pago_dias"],
        plazo_usual=texto(e["plazo_usual"]),
        forma_pago=texto(e["forma_pago"]),
        pedido_estandar=texto(e["pedido_estandar_recomendado"], 2000),
        nota_pedido=texto(e["nota_pedido"], 2000),
        notas=texto(e["notas"], 2000),
        tiene_cuenta_bancaria=e["tiene_cuenta_bancaria"],
        **_catalogos(conn, elegida.id)[elegida.id],
        documentos=_documentos(conn, "mcp.empresa_documento", "empresa_id", elegida.id),
        clientes=filas,
        paginado=paginado,
    )  # fmt: skip


def catalogo_empresa(
    conn: Connection, momento: Momento, empresa: str | None, empresa_id: int | None,
    buscar: str | None, limite: int, desde_fila: int,
) -> Catalogo:  # fmt: skip
    validar_pagina(limite, desde_fila)
    elegida = exigir(resolver(leer_empresas(conn), "empresa", empresa, empresa_id), "empresa")
    estado = _catalogos(conn, elegida.id)[elegida.id]
    en_documentos = _aviso_documentos(estado["catalogos_en_documentos"])
    planilla = conn.execute(
        "SELECT archivo, subido, bytes, CASE WHEN bytes <= %s THEN contenido END AS contenido "
        "FROM mcp.empresa_catalogo WHERE empresa_id = %s",
        [MAX_BYTES, elegida.id],
    ).fetchone()
    columnas, filas, avisos = [], [], []
    if planilla is None:
        avisos.append(
            "Esta empresa no tiene planilla de productos: desde acá no hay productos ni precios para leer."
            if en_documentos
            else "Esta empresa no tiene planilla de productos ni catálogo en documentos: no hay nada cargado."
        )
    elif not planilla["bytes"]:
        avisos.append(
            "La planilla está registrada pero su contenido no está en la base: hay que volver a "
            "subirla en la app."
        )
    elif planilla["contenido"] is None:
        avisos.append("La planilla es demasiado grande para leerla desde acá: hay que verla en la app.")
    else:
        try:
            columnas, filas, recortada = leer_planilla(planilla["archivo"], planilla["contenido"])
        except ErrorDeUso as e:
            raise ErrorDeUso(" ".join(filter(None, (str(e), en_documentos)))) from None
        avisos.append(
            "Las columnas son las del archivo original. Decí de qué fecha es la planilla: los precios "
            "pueden estar desactualizados."
        )
        if recortada:
            avisos.append("La planilla es muy grande y se leyó solo una parte.")
        if buscar:
            filas = [f for f in filas if coincide(buscar, *f)]
    devueltas, paginado = paginar(filas[desde_fila : desde_fila + limite], len(filas), desde_fila)
    return Catalogo(
        **cabecera(momento, *avisos, en_documentos),
        empresa_id=elegida.id,
        empresa=elegida.nombre,
        hay_planilla=planilla is not None,
        planilla=estado["planilla"],
        catalogos_en_documentos=estado["catalogos_en_documentos"],
        archivo=texto(planilla["archivo"]) if planilla else None,
        subida=iso(planilla["subido"]) if planilla else None,
        columnas=columnas,
        filas=devueltas,
        paginado=paginado,
    )
