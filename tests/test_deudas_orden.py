"""Orden por columnas de /deudas: en el servidor, a través de todas las páginas.

El orden esperado se calcula a partir de lo que MUESTRA el HTML, no de la
expresión SQL: si la columna muestra una cosa y ordena por otra, falla.
"""
import html
import random
import re
from datetime import datetime, time, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest

from tests.base_descartable import cliente_logueado, crear_app, vaciar

CLAVES = ("cliente", "empresa", "fecha_compra", "entrega_efectiva", "monto", "forma_pago",
          "vencimiento", "dias", "cobro_efectivo", "status")
# Status siempre muestra algo; cliente/empresa/fecha de compra también.
CON_VACIOS = ("entrega_efectiva", "monto", "forma_pago", "vencimiento", "dias", "cobro_efectivo")
TOTAL = 47


@pytest.fixture(scope="module")
def entorno():
    app, db = crear_app()
    from backend.models import (AppUser, Client, Collection, CollectionDraft, CollectionPayment, Company,
                                LogisticsStatus, Order, PaymentMethod, hoy_negocio)

    azar = random.Random(20261227)
    hoy = datetime.combine(hoy_negocio(), time())

    def dia(desde, hasta):
        return hoy + timedelta(days=azar.randint(desde, hasta), hours=azar.randint(0, 23))

    with app.app_context():
        vaciar(db)
        usuarios = [AppUser(username=n, password_hash="x", is_admin=a)
                    for n, a in (("JEFE", True), ("VENDE1", False), ("VENDE2", False))]
        clientes = [Client(apellido=a, nombre="Fantasía", forma_pago_habitual=f) for a, f in (
            ("Ñandú SA", None), ("nación srl", "varias"), ("Álvarez", None),
            ("alfa", "TRANSFERENCIA"), ("Zeta", None), ("Beta", ""))]
        empresas = [Company(nombre=n, marca=m, forma_pago_default=f, plazo_pago_promedio_dias=p) for n, m, f, p in (
            ("Óptica Sur", "Zz", None, 30), ("oeste", "Aa", "E-CHEQ", None), ("Acme", None, None, 7))]
        db.session.add_all(usuarios + clientes + empresas)
        db.session.flush()

        for i in range(TOTAL):
            detalle = azar.choice([None, None, "", "CHEQUE_PROPIO", "cheque_terceros", "VALOR_VIEJO"])
            pedido = Order(
                client=azar.choice(clientes), company=azar.choice(empresas),
                owner_user_id=azar.choice([usuarios[1].id, usuarios[2].id, None]),
                created_at=dia(-90, -1), tipo_comprobante=azar.choice(["FACTURA", "REMITO"]),
                plazo_pago_dias=azar.choice([None, 0, 15]),
                forma_pago=azar.choice([None, None, PaymentMethod.CHEQUE, PaymentMethod.NO_SE_SABE]),
            )
            db.session.add(pedido)
            if i % 9:
                db.session.add(LogisticsStatus(
                    order=pedido, fecha_compra=dia(-60, 0),
                    fecha_entrega_estimada=azar.choice([None, dia(1, 20)]),
                    fecha_entrega_efectiva=azar.choice([None, dia(-40, 0)])))
            cobranza = Collection(
                order=pedido, monto=azar.choice([None, 0, 100, 100, 2500.5, 99999, 1000000]),
                forma_pago_detalle=detalle, forma_pago=azar.choice([None, None, PaymentMethod.EFECTIVO]),
                fecha_pago_estimada=azar.choice([None, dia(-30, 30)]),
                fecha_cobro_efectiva=azar.choice([None, None, None, dia(-20, 0)]))
            db.session.add(cobranza)
            db.session.flush()
            if i % 5 == 0:
                db.session.add(CollectionPayment(order_id=pedido.id, kind="PAYMENT", amount=1,
                                                 voided_at=hoy if i % 10 == 0 else None))
            if i % 8 == 0:
                db.session.add(CollectionDraft(client_id=pedido.client_id, company_id=pedido.company_id,
                                               order_id=pedido.id))
            if i % 13 == 0:
                db.session.add(CollectionPayment(order_id=pedido.id, kind="DRAFT", amount=1))
        borrado = Order(client=clientes[0], company=empresas[0], deleted_at=hoy)
        db.session.add_all([borrado, Collection(order=borrado, monto=5)])
        db.session.commit()

        datos = {
            "cobranza_de": dict(db.session.query(Collection.order_id, Collection.id)),
            "dueno_de": dict(db.session.query(Order.id, Order.owner_user_id)),
            "borrado": borrado.id,
            "ids": [u.id for u in usuarios],
        }
    yield app, datos
    with app.app_context():
        vaciar(db)
        db.session.remove()
        db.engine.dispose()


@pytest.fixture
def jefe(entorno):
    app, datos = entorno
    return cliente_logueado(app, datos["ids"][0])


def _uno(patron, texto):
    m = re.search(patron, texto, re.S)
    return html.unescape(m.group(1)).strip() if m else ""


def _dias(texto):
    if not texto or texto == "-":
        return None
    if texto in ("Llega hoy", "Vence hoy", "En término"):
        return 0
    palabra, numero = re.match(r"(Faltan|Antes|Atraso|Demorado) (\d+) día\(s\)$", texto).groups()
    return int(numero) if palabra in ("Faltan", "Antes") else -int(numero)


def _status(badges):
    if "COBRADO" in badges:
        return 4
    if "ATRASADO" in badges:
        return 0
    if "PARCIAL" in badges:
        return 1
    return {"A COBRAR": 2, "EN CAMINO": 3}[badges[0]]


def _texto(valor):
    return valor.lower().translate(str.maketrans("áéíóúüñ", "aeiouun")) or None


def filas(pagina):
    """Filas de la tabla con el valor VISIBLE de cada columna, listo para comparar."""
    salida = []
    for trozo in pagina.split('<tr data-cliente="')[1:]:
        celdas = re.split(r"<td\b", trozo)
        fecha = _uno(r'col-orderdate">([^<]*)', trozo)
        forma = _uno(r'<option value="[^"]*" selected>([^<]*)', celdas[6])
        monto = _uno(r'data-raw="([^"]*)"', trozo)
        salida.append({
            "id": int(_uno(r'id="upd(\d+)"', trozo)),
            "cliente": _texto(_uno(r'col-client col-nombre">([^<]*)', trozo)),
            "empresa": _texto(_uno(r'col-company col-nombre">([^<]*)', trozo)),
            "fecha_compra": datetime.strptime(fecha, "%d/%m/%Y") if fecha else None,
            "entrega_efectiva": _uno(r'value="([^"]*)"', celdas[4]) or None,
            "monto": float(monto) if monto else None,
            "forma_pago": forma.lower() or None,
            "vencimiento": _uno(r'value="([^"]*)"', celdas[7]) or None,
            "dias": _dias(_uno(r"<span[^>]*>([^<]*)", celdas[8])),
            "cobro_efectivo": _uno(r'value="([^"]*)"', celdas[9]) or None,
            "status": _status(re.findall(r'<span class="badge[^>]*>([^<]*)', celdas[10])),
        })
    return salida


def pedir(http, **params):
    r = http.get("/deudas", query_string=params)
    assert r.status_code == 200
    return r.get_data(as_text=True)


def todas(http, **params):
    """Recorre TODAS las páginas y devuelve las filas en el orden mostrado."""
    salida, pagina = [], 1
    while True:
        nuevas = filas(pedir(http, page=pagina, per_page=10, **params))
        salida += nuevas
        if len(nuevas) < 10:
            return salida
        pagina += 1


def esperado(rows, clave, direccion, cobranza_de):
    por_id = sorted(rows, key=lambda f: -cobranza_de[f["id"]])
    con = [f for f in por_id if f[clave] is not None]
    # Agrupar por valor y mantener el desempate por id desc en las DOS direcciones.
    valores = sorted({f[clave] for f in con}, reverse=direccion == "desc")
    return [f["id"] for v in valores for f in con if f[clave] == v] + [f["id"] for f in por_id if f[clave] is None]


@pytest.mark.parametrize("direccion", ["asc", "desc"])
@pytest.mark.parametrize("clave", CLAVES)
def test_ordena_por_lo_visible_en_todas_las_paginas(jefe, entorno, clave, direccion):
    rows = todas(jefe, sort=clave, direction=direccion)
    assert len(rows) == len({f["id"] for f in rows}) == TOTAL
    vacios = [f[clave] is None for f in rows]
    assert any(vacios) == (clave in CON_VACIOS)
    assert len({f[clave] for f in rows}) > 2
    assert [f["id"] for f in rows] == esperado(rows, clave, direccion, entorno[1]["cobranza_de"])


@pytest.mark.parametrize("clave", CLAVES)
@pytest.mark.parametrize("filtros", [
    {"client_q": "a", "company_q": "o"},
    {"status": "ATRASADO", "tipo": "FACTURA"},
    {"status": "PARCIAL"},
    {"status": "COBRADO", "client_q": "nandu"},
    {"from": "2000-01-01", "to": "2100-01-01"},
], ids=["busquedas", "atrasado-factura", "parcial", "cobrado-cliente", "fechas"])
def test_ordena_con_filtros(jefe, entorno, clave, filtros):
    sin_orden = todas(jefe, **filtros)
    rows = todas(jefe, sort=clave, direction="desc", **filtros)
    assert 0 < len(rows) < TOTAL
    assert {f["id"] for f in rows} == {f["id"] for f in sin_orden}
    assert [f["id"] for f in rows] == esperado(rows, clave, "desc", entorno[1]["cobranza_de"])


@pytest.mark.parametrize("clave", CLAVES)
def test_respeta_el_dueno(entorno, clave):
    app, datos = entorno
    vendedor = datos["ids"][1]
    rows = todas(cliente_logueado(app, vendedor), sort=clave)
    visibles = {o for o, d in datos["dueno_de"].items() if d in (vendedor, None) and o != datos["borrado"]}
    assert 0 < len(visibles) < TOTAL
    assert {f["id"] for f in rows} == visibles
    assert [f["id"] for f in rows] == esperado(rows, clave, "asc", datos["cobranza_de"])


@pytest.mark.parametrize("params", [
    {},
    {"sort": ""},
    {"sort": "acciones"},
    {"sort": "id; drop table collection"},
    {"sort": "__class__", "direction": "desc"},
])
def test_sin_orden_valido_queda_el_de_siempre(jefe, entorno, params):
    """Id desc entre páginas y, dentro de cada una, ATRASADO/PARCIAL arriba y COBRADO abajo."""
    cobranza_de = entorno[1]["cobranza_de"]
    grupo = {0: 0, 1: 0, 2: 1, 3: 1, 4: 2}
    ids = sorted((c for o, c in cobranza_de.items() if o != entorno[1]["borrado"]), reverse=True)
    for pagina in range(1, 6):
        cuerpo = pedir(jefe, page=pagina, per_page=10, **params)
        rows = filas(cuerpo)
        assert {cobranza_de[f["id"]] for f in rows} == set(ids[(pagina - 1) * 10: pagina * 10])
        claves = [(grupo[f["status"]], -cobranza_de[f["id"]]) for f in rows]
        assert claves == sorted(claves)
        assert 'aria-sort="ascending"' not in cuerpo and 'aria-sort="descending"' not in cuerpo


def test_sin_acentos_ni_mayusculas_en_cualquier_locale(entorno):
    """COLLATE "C" reproduce una base con LC_CTYPE C aunque la de prueba no lo sea."""
    from sqlalchemy import literal, select

    from backend.extensions import db
    from backend.utils.search import normalize_term, unaccent_lower

    texto = "ÑANDÚ Álvarez ÜBER"
    with entorno[0].app_context():
        obtenido = db.session.execute(select(unaccent_lower(literal(texto).collate("C")))).scalar_one()
        db.session.remove()
    assert obtenido == normalize_term(texto) == "nandu alvarez uber"


def test_direccion_invalida_es_ascendente(jefe):
    assert todas(jefe, sort="monto", direction="desc;--") == todas(jefe, sort="monto", direction="asc")


def _encabezados(cuerpo):
    thead = cuerpo[cuerpo.index("<thead"):cuerpo.index("</thead>")]
    return {
        clave: (aria, parse_qs(urlsplit(html.unescape(href)).query))
        for aria, href, clave in re.findall(
            r'<th [^>]*aria-sort="(\w+)">\s*<a [^>]*href="([^"]*)" data-sort-key="(\w+)"', thead)
    }


def test_encabezados_alternan_y_conservan_filtros(jefe):
    filtros = {"status": "ATRASADO", "tipo": ["FACTURA", "REMITO"], "from": "2000-01-01", "to": "2100-01-01",
               "client_q": "a", "company_q": "o", "per_page": "50"}
    cuerpo = pedir(jefe, sort="monto", direction="asc", page=1, **filtros)
    enc = _encabezados(cuerpo)
    assert tuple(enc) == CLAVES  # todas menos Acciones
    assert enc["monto"][0] == "ascending"
    assert {a for c, (a, _) in enc.items() if c != "monto"} == {"none"}
    for clave, (_, qs) in enc.items():
        assert qs["sort"] == [clave] and qs["page"] == ["1"]
        assert qs["direction"] == ["desc" if clave == "monto" else "asc"]
        for k, v in filtros.items():
            assert qs[k] == (v if isinstance(v, list) else [v])

    desc = _encabezados(pedir(jefe, sort="monto", direction="desc", page=3))
    assert desc["monto"][0] == "descending"
    assert desc["monto"][1]["direction"] == ["asc"] and desc["monto"][1]["page"] == ["1"]
