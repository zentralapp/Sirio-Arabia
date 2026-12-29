"""PostgreSQL descartable en 127.0.0.1, con el esquema real de la app y el rol mcp_reader.

Nunca usa DATABASE_URL ni variables PG*: crea su propio cluster en un directorio temporal, con
puerto y contraseñas al azar, y lo borra al terminar. Antes de escribir comprueba que está
conectado a ese cluster y no a otro.

El esquema y las reglas de referencia salen del código de la app en MCP_APP_REF: por defecto HEAD, lo
último commiteado en esta rama. El PDF del reporte diario todavía no está acá, así que si falta
backend/services se toman solo esa carpeta y utils/formato.py de MCP_REPORTE_REF (por defecto,
feat/reporte-regularidad); los modelos y las reglas siguen siendo los de MCP_APP_REF.
No se importa backend.app: migra y escribe al importarse.
"""

import io
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tarfile
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

CARPETA = Path(__file__).parents[1]
SQL = CARPETA / "sql"
sys.path.insert(0, str(CARPETA))

APP_REF = os.environ.get("MCP_APP_REF", "HEAD")
REPORTE_REF = os.environ.get("MCP_REPORTE_REF", "feat/reporte-regularidad")
PG_BIN = os.environ.get("MCP_TEST_PG_BIN", "")  # vacío: el del PATH
BASE = "mcp_descartable"

D = Decimal
HOY = date(2026, 10, 29)  # jueves

for _variable in [v for v in os.environ if v.startswith("PG") or v == "DATABASE_URL"]:
    del os.environ[_variable]
os.environ["LC_ALL"] = "C.UTF-8" if sys.platform != "darwin" else "en_US.UTF-8"  # macOS lo exige


def dt(dia: date, hora=0) -> datetime:
    return datetime(dia.year, dia.month, dia.day, hora)


def hace(dias: int) -> datetime:
    return dt(HOY - timedelta(days=dias))


def puerto_libre() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def pg(programa: str) -> str:
    ruta = shutil.which(programa, path=PG_BIN or None)
    if ruta is None:
        pytest.skip(f"no está {programa}: los tests con base necesitan PostgreSQL instalado")
    return ruta


class Cluster:
    def __init__(self, datos: Path, puerto: int, clave: str):
        self.datos, self.puerto, self.clave = datos, puerto, clave
        self.clave_lector = secrets.token_urlsafe(24)

    def url(self, usuario="dueno", clave=None, base=BASE) -> str:
        return f"postgresql://{usuario}:{clave or self.clave}@127.0.0.1:{self.puerto}/{base}"

    @property
    def url_lector(self) -> str:
        return self.url("mcp_reader", self.clave_lector)

    def conectar(self, base=BASE):
        """Conexión de administrador, después de comprobar que es el cluster descartable."""
        import psycopg

        conn = psycopg.connect(self.url(base=base), autocommit=True)
        real = conn.execute(
            "SELECT host(inet_server_addr()), inet_server_port(), current_database(), "
            "current_setting('data_directory')"
        ).fetchone()
        assert real[:3] == ("127.0.0.1", self.puerto, base)
        assert Path(real[3]).resolve() == self.datos.resolve()
        return conn

    def correr_sql(self, archivo: str | Path) -> subprocess.CompletedProcess:
        self.conectar().close()
        return subprocess.run(
            [pg("psql"), self.url(), "-X", "-q", "-v", "ON_ERROR_STOP=1", "-f", str(SQL / archivo)],
            capture_output=True,
            text=True,
        )

    def instalar(self):
        r = self.correr_sql("01_mcp_reader.sql")
        assert r.returncode == 0, r.stderr
        with self.conectar() as conn:
            conn.execute(f"ALTER ROLE mcp_reader PASSWORD '{self.clave_lector}'")


@pytest.fixture(scope="session")
def cluster_vacio(tmp_path_factory):
    raiz = tmp_path_factory.mktemp("pg")
    clave, archivo_clave = secrets.token_urlsafe(24), raiz / "clave"
    archivo_clave.write_text(clave)
    c = Cluster(raiz / "datos", puerto_libre(), clave)
    subprocess.run(
        [pg("initdb"), "-D", c.datos, "-U", "dueno", "-A", "scram-sha-256",
         f"--pwfile={archivo_clave}", "-E", "UTF8", "--locale=C"],
        check=True, capture_output=True,
    )  # fmt: skip
    opciones = f"-c listen_addresses=127.0.0.1 -c port={c.puerto} -c unix_socket_directories="
    try:
        subprocess.run(
            [pg("pg_ctl"), "-D", c.datos, "-w", "-l", raiz / "pg.log", "-o", opciones, "start"],
            check=True, stdout=subprocess.DEVNULL,
        )  # fmt: skip
        with c.conectar(base="postgres") as conn:
            conn.execute(f"CREATE DATABASE {BASE}")
        yield c
    finally:
        if (c.datos / "postmaster.pid").exists():
            subprocess.run(
                [pg("pg_ctl"), "-D", c.datos, "-w", "-m", "immediate", "stop"],
                check=True, stdout=subprocess.DEVNULL,
            )  # fmt: skip
        shutil.rmtree(raiz)


def commit(ref: str) -> str:
    r = subprocess.run(["git", "-C", CARPETA.parent, "rev-parse", "--short", ref + "^{commit}"],
                       capture_output=True, text=True)  # fmt: skip
    return r.stdout.strip() or "no está"


def pytest_report_header():
    return (f"app de referencia: {APP_REF} ({commit(APP_REF)}); "
            f"reporte diario, si falta ahí: {REPORTE_REF} ({commit(REPORTE_REF)})")  # fmt: skip


def extraer(destino: Path, ref: str, *rutas: str) -> bool:
    archivo = subprocess.run(["git", "-C", CARPETA.parent, "archive", ref, *rutas], capture_output=True)
    if archivo.returncode:
        return False
    with tarfile.open(fileobj=io.BytesIO(archivo.stdout)) as tar:
        tar.extractall(destino, filter="data")
    return True


@pytest.fixture(scope="session")
def reporte_app(app):
    """El cálculo del reporte diario de la app; se saltea si no está en ninguna de las dos ramas."""
    import backend

    if not (Path(backend.__file__).parent / "services" / "reporte_diario").exists():
        pytest.skip(f"el reporte diario no está en {APP_REF} ni en {REPORTE_REF}")
    from backend.services.reporte_diario import datos

    return datos


@pytest.fixture(scope="session")
def app(cluster_vacio, tmp_path_factory):
    """App Flask mínima con los modelos reales y el esquema que sale de ellos."""
    codigo = tmp_path_factory.mktemp("app")
    if not extraer(codigo, APP_REF, "backend", "migrations"):
        pytest.skip(f"no está {APP_REF} (MCP_APP_REF): sin eso no hay esquema real")
    if not (codigo / "backend" / "services").exists():
        extraer(codigo, REPORTE_REF, "backend/services", "backend/utils/formato.py")
    sys.path.insert(0, str(codigo))

    from flask import Flask
    from flask_migrate import stamp

    from backend import models  # noqa: F401
    from backend.extensions import db, migrate

    cluster_vacio.conectar().close()
    app = Flask("esquema")
    app.config["SQLALCHEMY_DATABASE_URI"] = cluster_vacio.url().replace(
        "postgresql://", "postgresql+psycopg://"
    )
    db.init_app(app)
    migrate.init_app(app, db, directory=str(codigo / "migrations"))
    with app.app_context():
        # Las migraciones no sirven para una base vacía: 5f0bb2797381 modifica una columna,
        # comprobante_tipo, que ninguna migración crea.
        db.create_all()
        stamp()
        yield app
        db.session.remove()
        db.engine.dispose()
    assert "backend.app" not in sys.modules


@pytest.fixture(scope="session")
def cluster(cluster_vacio, app):
    cluster_vacio.instalar()
    return cluster_vacio


@pytest.fixture
def sesion(cluster, app):
    """Sesión de administrador sobre una base sin datos de negocio."""
    from sqlalchemy import text

    from backend.extensions import db

    cluster.conectar().close()
    db.session.execute(text('TRUNCATE client, company, "order" RESTART IDENTITY CASCADE'))
    db.session.commit()
    yield db.session
    db.session.rollback()


@pytest.fixture
def cargar(sesion):
    """Fábrica de clientes, empresas y pedidos con los modelos reales de la app."""
    from backend.models import Client, Collection, CollectionPayment, Company, LogisticsStatus, Order

    class Cargar:
        def cliente(self, razon="Razón", fantasia="", archivado=False):
            return self._guardar(Client(apellido=razon, nombre=fantasia, archived=archivado))

        def empresa(self, nombre="Empresa", marca=None, plazo=30, archivada=False):
            return self._guardar(
                Company(nombre=nombre, marca=marca, plazo_pago_promedio_dias=plazo, archived=archivada)
            )

        def pedido(self, cliente, empresa, *, coll=None, log=None, pagos=(), **campos):
            pedido = self._guardar(Order(client_id=cliente.id, company_id=empresa.id, **campos))
            if coll is not None:
                sesion.add(Collection(order_id=pedido.id, **coll))
            if log is not None:
                sesion.add(LogisticsStatus(order_id=pedido.id, **log))
            for kind, monto, anulado in pagos:
                sesion.add(
                    CollectionPayment(
                        order_id=pedido.id,
                        kind=kind,
                        amount=D(monto),
                        voided_at=dt(HOY) if anulado else None,
                    )
                )
            sesion.flush()
            return pedido

        def _guardar(self, fila):
            sesion.add(fila)
            sesion.flush()
            return fila

    return Cargar()
