"""Base descartable y datos inventados para los tests de la tabla del boton "Ver".

`backend.app` crea tablas y usuarios al importarse, asi que estos tests NO usan la
DATABASE_URL del .env: solo corren si se define SIRIO_TEST_DATABASE_URL, y se
niegan a escribir si no es 127.0.0.1, con puerto propio (no 5432) y una base que
empiece con "sirio_test".

    initdb -D $DIR -U test --auth=trust -E UTF8 --locale=C
    pg_ctl -D $DIR -o "-p 55441 -c listen_addresses=127.0.0.1 -k ''" -w start
    createdb -h 127.0.0.1 -p 55441 -U test sirio_test_ver
    SIRIO_TEST_DATABASE_URL=postgresql://test@127.0.0.1:55441/sirio_test_ver pytest
"""
import os
import sys
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

VAR_URL = "SIRIO_TEST_DATABASE_URL"
CREDENCIALES = ("GMAIL_USER", "GMAIL_FROM", "GMAIL_APP_PASSWORD", "GMAIL_PASS", "SMTP_HOST",
                "SMTP_USER", "SMTP_PASSWORD", "SMTP_PASS", "MAIL_USERNAME", "MAIL_PASSWORD")
CLAVE = "clave-de-prueba"
XSS = '<img src=x onerror="window.__xss=1">'


def validar_url(url) -> None:
    url = make_url(url)
    assert url.host == "127.0.0.1", f"host no permitido: {url.host}"
    assert url.port and url.port != 5432, f"puerto no permitido: {url.port}"
    assert (url.database or "").startswith("sirio_test"), f"base no permitida: {url.database}"


def _vaciar_esquema(destino) -> None:
    """Deja la base sin tablas antes del primer import de backend.app.

    Con AUTO_MIGRATE apagado y usuarios ya cargados, el arranque se bloquea solo:
    cuenta los usuarios en una transaccion que queda abierta y despues hace ALTER
    TABLE app_user por otra conexion.
    """
    motor = create_engine(make_url(destino).set(drivername="postgresql+psycopg"))
    validar_url(motor.url)
    with motor.begin() as con:
        con.execute(text("drop schema public cascade"))
        con.execute(text("create schema public"))
    motor.dispose()


def crear_app():
    """(app, db) sobre la base descartable; saltea el test si no esta definida."""
    destino = os.environ.get(VAR_URL)
    if not destino:
        pytest.skip(f"{VAR_URL} sin definir")
    validar_url(destino)
    if "backend.app" not in sys.modules:
        _vaciar_esquema(destino)
    entorno = dict(os.environ)
    # Definidas aunque vacias, para que load_dotenv() no las complete con el .env.
    os.environ.update({k: "" for k in CREDENCIALES})
    os.environ.update(DATABASE_URL=destino, SECRET_KEY="solo-tests", AUTO_MIGRATE="0", FLASK_DEBUG="0")
    try:
        from backend.app import app
        from backend.extensions import db
    finally:
        os.environ.clear()
        os.environ.update(entorno)
    pedida = make_url(destino)
    with app.app_context():
        validar_url(db.engine.url)
        host, puerto, base = db.session.execute(
            text("select host(inet_server_addr()), inet_server_port(), current_database()")).one()
        db.session.remove()
    assert (host, puerto, base) == ("127.0.0.1", pedida.port, pedida.database)
    return app, db


def sembrar(db) -> SimpleNamespace:
    """Vacia la base y carga los datos inventados. Devuelve los ids."""
    from backend.models import (
        AppUser, Client, ClientAlertState, Collection, CollectionPayment, Company, LogisticsStatus, Order,
        hoy_negocio,
    )

    validar_url(db.engine.url)
    tablas = ", ".join(f'"{t.name}"' for t in db.metadata.sorted_tables)
    db.session.execute(text(f"truncate {tablas} restart identity cascade"))
    hoy = datetime.combine(hoy_negocio(), datetime.min.time())
    hace = lambda dias: hoy - timedelta(days=dias)  # noqa: E731

    def alta(obj):
        db.session.add(obj)
        db.session.flush()
        return obj

    def usuario(nombre, admin=False, permisos=None):
        u = AppUser(username=nombre, is_admin=admin, permissions_json=permisos)
        u.set_password(CLAVE)
        return alta(u).id

    ids = SimpleNamespace(
        admin=usuario("JEFA", admin=True), ana=usuario("ANA"), beto=usuario("BETO"),
        sin_permiso=usuario("CARLA", permisos='{"clientes": false, "empresas": false}'))
    ids.uno = alta(Client(apellido="Cliente Ficticio Uno", nombre="Uno", provincia="Salta", owner_user_id=ids.ana)).id
    ids.dos = alta(Client(apellido="Cliente Ficticio Dos", nombre="Dos", provincia="Jujuy", owner_user_id=ids.beto)).id
    ids.tres = alta(Client(apellido="Cliente Ficticio Tres", nombre="Tres", provincia="Salta", owner_user_id=ids.ana)).id
    ids.raro = alta(Client(apellido=XSS, nombre="Raro", owner_user_id=ids.ana)).id
    ids.emp_a = alta(Company(nombre="Empresa Inventada A", marca="Marca A", plazo_pago_promedio_dias=30)).id
    ids.emp_b = alta(Company(nombre="Empresa Inventada B", marca="Marca B", plazo_pago_promedio_dias=30)).id

    def deuda(cliente, empresa, duenio, vence=None, entrega=None, estimada=None, monto=None, **extra):
        o = alta(Order(client_id=cliente, company_id=empresa, owner_user_id=duenio, precio_final=monto,
                       deleted_at=extra.get("borrado")))
        alta(LogisticsStatus(order_id=o.id, fecha_entrega_efectiva=entrega, fecha_entrega_estimada=estimada, precio=monto))
        alta(Collection(order_id=o.id, owner_user_id=duenio, monto=monto, fecha_entrega_efectiva=entrega,
                        fecha_pago_estimada=vence, fecha_cobro_efectiva=extra.get("cobrado")))
        return o.id

    def pago(order_id, importe, anulado=None):
        alta(CollectionPayment(order_id=order_id, kind="PAYMENT", amount=importe, voided_at=anulado))

    def alerta(order_id, **estado):
        alta(ClientAlertState(client_id=ids.uno, order_id=order_id, owner_user_id=ids.ana,
                              kind="COBRANZA_ATRASADA", **estado))

    A, B, uno, ana = ids.emp_a, ids.emp_b, ids.uno, ids.ana
    base = dict(vence=hace(5), entrega=hace(35), monto=1000)
    # Las que el panel muestra
    ids.guardada = deuda(uno, A, ana, vence=hace(45), entrega=hace(75), monto="1250000.50")
    ids.calculada = deuda(uno, B, ana, entrega=hace(40), monto="384999.99")
    ids.sin_entrega = deuda(uno, A, ana, estimada=hace(33))
    ids.parcial = deuda(uno, B, ana, **base)
    pago(ids.parcial, 400)
    ids.pospuesta_vencida = deuda(uno, A, ana, **base)
    alerta(ids.pospuesta_vencida, snoozed_until=datetime.utcnow() - timedelta(hours=1))
    ids.pago_anulado = deuda(uno, A, ana, **base)
    pago(ids.pago_anulado, 1000, anulado=hace(1))
    ids.visibles = [ids.guardada, ids.calculada, ids.parcial, ids.pospuesta_vencida, ids.pago_anulado, ids.sin_entrega]
    # Las que no
    deuda(uno, A, ana, vence=hace(-10), entrega=hace(20), monto=1000)
    deuda(uno, A, ana, borrado=hace(1), **base)
    deuda(uno, A, ana, cobrado=hace(1), **base)
    pago(deuda(uno, A, ana, **base), 1000)
    alerta(deuda(uno, A, ana, **base), dismissed_at=hace(1))
    alerta(deuda(uno, A, ana, **base), snoozed_until=datetime.utcnow() + timedelta(days=3))
    # Las de otro vendedor (una sobre un cliente de Ana)
    ids.de_beto = deuda(ids.dos, A, ids.beto, **base)
    ids.de_beto_en_uno = deuda(uno, A, ids.beto, **base)
    ids.rara = deuda(ids.raro, B, ana, **base)
    db.session.commit()
    db.session.remove()
    return ids
