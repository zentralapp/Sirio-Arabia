"""App completa contra un Postgres DESCARTABLE, para los tests que necesitan la base.

`backend.app` hace create_all/ALTER/seed al importarse, así que estos tests NO
usan la DATABASE_URL del .env: sólo corren si se define SIRIO_TEST_DATABASE_URL,
y se niegan a tocar algo que no sea 127.0.0.1, con puerto propio (no 5432) y una
base cuyo nombre empiece con "sirio_test".

    initdb -D $DIR -U test --auth=trust -E UTF8 --locale=C
    pg_ctl -D $DIR -o "-p 55439 -c listen_addresses=127.0.0.1 -k $DIR" -w start
    createdb -h 127.0.0.1 -p 55439 -U test sirio_test_deudas
    SIRIO_TEST_DATABASE_URL=postgresql://test@127.0.0.1:55439/sirio_test_deudas pytest
"""
import os

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url

VAR_URL = "SIRIO_TEST_DATABASE_URL"
CREDENCIALES = ("GMAIL_USER", "GMAIL_FROM", "GMAIL_PASSWORD", "GMAIL_APP_PASSWORD", "GMAIL_PASS", "SMTP_HOST",
                "SMTP_USER", "SMTP_PASSWORD", "SMTP_PASS", "MAIL_USERNAME", "MAIL_PASSWORD")


def validar_url(url) -> None:
    url = make_url(url)
    assert url.host == "127.0.0.1", f"host no permitido: {url.host}"
    assert url.port and url.port != 5432, f"puerto no permitido: {url.port}"
    assert (url.database or "").startswith("sirio_test"), f"base no permitida: {url.database}"


def crear_app():
    """Devuelve (app, db) sobre la base descartable, o saltea el test."""
    destino = os.environ.get(VAR_URL)
    if not destino:
        pytest.skip(f"{VAR_URL} sin definir")
    validar_url(destino)

    entorno = dict(os.environ)
    # Definidas (aunque vacías) para que load_dotenv() no las pise con el .env.
    os.environ.update({k: "" for k in CREDENCIALES})
    os.environ.update({"DATABASE_URL": destino, "SECRET_KEY": "solo-tests", "MAIL_FAKE": "1",
                       "AUTO_MIGRATE": "0", "FLASK_DEBUG": "0"})
    # Sin AUTO_MIGRATE, si la base ya tiene usuarios create_app() se bloquea a sí
    # misma: la sesión del seed queda abierta y el ALTER siguiente la espera. Con
    # lock_timeout ese ALTER (redundante después de create_all) falla y sigue.
    os.environ["PGOPTIONS"] = f"{entorno.get('PGOPTIONS', '')} -c lock_timeout=2s".strip()
    try:
        from backend.app import app
        from backend.extensions import db
    finally:
        os.environ.clear()
        os.environ.update(entorno)

    pedida = make_url(destino)
    with app.app_context():
        validar_url(db.engine.url)
        base, puerto = db.session.execute(text("select current_database(), inet_server_port()")).one()
        db.session.remove()
    assert (base, puerto) == (pedida.database, pedida.port)
    return app, db


def vaciar(db) -> None:
    validar_url(db.engine.url)
    tablas = ", ".join(f'"{t.name}"' for t in db.metadata.sorted_tables)
    db.session.execute(text(f"truncate {tablas} restart identity cascade"))
    db.session.commit()


def cliente_logueado(app, user_id: int):
    http = app.test_client()
    with http.session_transaction() as sesion:
        sesion["_user_id"] = str(user_id)
        sesion["_fresh"] = True
    return http
