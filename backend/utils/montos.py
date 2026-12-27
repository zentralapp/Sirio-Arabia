"""Lectura de importes que llegan en un request. UNICO parser del servidor.

El frontend (static/js/montos.js) manda siempre la forma canonica: sin miles, con
punto decimal y dos decimales ("1250000.50"). Ademas se aceptan los formatos que
no se pueden confundir, para otros clientes de los endpoints:

    1250000  1250000.5  1250000.50        maquina
    12500,50  1.250.000,50  1.250.000     argentino

    3.040  1.234     AMBIGUO (tres mil cuarenta, o 3,04 con un cero de mas): error
    1,234  1,234.56  -5  abc  1e5  nan    error

Nunca adivina: lo que no entiende lanza MontoInvalido, que la app responde con un
400 y un mensaje. Vacio es None; que hacer con un vacio lo decide cada endpoint.
"""
import re

# Las columnas son Numeric(12, 2).
MAXIMO = 9_999_999_999.99

_MAQUINA = re.compile(r"[0-9]+(\.[0-9]{1,2})?")
_ARGENTINO = re.compile(r"([0-9]+|[0-9]{1,3}(\.[0-9]{3})+),[0-9]{1,2}")
_MILES = re.compile(r"[0-9]{1,3}(\.[0-9]{3}){2,}")


class MontoInvalido(ValueError):
    def __init__(self, crudo):
        self.crudo = str(crudo)[:40]
        super().__init__(f"El monto «{self.crudo}» no es válido. Escribilo como 1.250.000,50")


def parse_monto(crudo, con_signo=False):
    """Importe como float, o None si esta vacio. Lanza MontoInvalido si no es inequivoco."""
    s = re.sub(r"[\s$]", "", str(crudo if crudo is not None else ""))
    if not s:
        return None
    signo = 1
    if con_signo and s.startswith("-"):
        signo, s = -1, s[1:]
    if _ARGENTINO.fullmatch(s):
        s = s.replace(".", "").replace(",", ".")
    elif _MILES.fullmatch(s):
        s = s.replace(".", "")
    elif not _MAQUINA.fullmatch(s):
        raise MontoInvalido(crudo)
    valor = float(s)
    if valor > MAXIMO:
        raise MontoInvalido(crudo)
    return signo * valor
