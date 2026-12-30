"""Un cliente, una empresa y un admin inventados, para cargar pedidos por las rutas reales.

La base descartable y sus resguardos estan en base_descartable.py.
"""
from datetime import datetime, timedelta

from .base_descartable import cliente_logueado, vaciar

XHR = {"X-Requested-With": "XMLHttpRequest"}


class Mundo:
    def __init__(self, app, db):
        from backend.models import AppUser, Client, Company

        self.app, self.db = app, db
        with app.app_context():
            vaciar(db)
            admin = AppUser(username="JEFE", password_hash="x", is_admin=True)
            cliente = Client(apellido="Ficticio", nombre="Uno")
            empresa = Company(nombre="Empresa Inventada", plazo_pago_promedio_dias=30, demora_despacho_promedio_dias=10)
            db.session.add_all([admin, cliente, empresa])
            db.session.commit()
            self.cliente_id, self.empresa_id = cliente.id, empresa.id
            self.http = cliente_logueado(app, admin.id)

    def leer(self, consulta):
        """Corre `consulta(models)` en una sesion nueva y devuelve su resultado."""
        from backend import models

        with self.app.app_context():
            try:
                return consulta(models)
            finally:
                self.db.session.remove()

    def alta(self, modelo, **campos):
        from backend import models

        with self.app.app_context():
            fila = getattr(models, modelo)(**campos)
            self.db.session.add(fila)
            self.db.session.commit()
            return fila.id

    def pedido_guardado(self, dias=0, monto=1000, cobranza=None, logistica=None, **campos):
        """Un pedido escrito directo en la base. `cobranza`: None = sin fila."""
        oid = self.alta("Order", client_id=self.cliente_id, company_id=self.empresa_id, precio_final=monto,
                        created_at=datetime.utcnow() - timedelta(days=dias), **campos)
        self.alta("LogisticsStatus", order_id=oid, **{"precio": monto, **(logistica or {})})
        if cobranza is not None:
            self.alta("Collection", order_id=oid, **{"monto": monto, **cobranza})
        return oid

    def cargar(self, **extra):
        """POST /pedidos. Devuelve el id del ultimo pedido."""
        datos = {"client_id": self.cliente_id, "company_id": self.empresa_id, "tipo_comprobante": "FACTURA", **extra}
        r = self.http.post("/pedidos", data=datos)
        assert r.status_code == 302, r.status_code
        return self.leer(lambda m: self.db.session.query(self.db.func.max(m.Order.id)).scalar())
