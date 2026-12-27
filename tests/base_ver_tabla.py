"""Datos inventados para los tests de la tabla del boton "Ver".

La base descartable y sus resguardos estan en base_descartable.py.
"""
from datetime import datetime, timedelta
from types import SimpleNamespace

from .base_descartable import crear_app, vaciar  # noqa: F401  (crear_app se reexporta)

CLAVE = "clave-de-prueba"
XSS = '<img src=x onerror="window.__xss=1">'


def sembrar(db) -> SimpleNamespace:
    """Vacia la base y carga los datos inventados. Devuelve los ids."""
    from backend.models import (
        AppUser, Client, ClientAlertState, Collection, CollectionPayment, Company, LogisticsStatus, Order,
        hoy_negocio,
    )

    vaciar(db)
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
