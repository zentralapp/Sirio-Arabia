# Servidor MCP del reporte del día

Conector de solo lectura para Claude Duet, con una sola herramienta, `reporte_del_dia`: deudas
vencidas, deudas que vencen hoy, clientes que ya deberían haber vuelto a comprar y clientes perdidos.

- **Muestra datos reales** de la base de la app, de todos los vendedores: quien tenga el token ve
  todo. Si la base no responde, devuelve un error; nunca datos inventados.
- Entra con el rol `mcp_reader`, que solo puede leer las dos vistas del esquema `mcp`.
- No depende del resto del repo: se despliega subiendo esta carpeta sola.
- El log guarda la hora de cada llamada y, si falla, el tipo de error. Nunca nombres ni montos.

## Reglas

| Sección | Qué entra |
| --- | --- |
| `vencidas` | Pedidos sin cobrar con vencimiento anterior a hoy (hora argentina). |
| `vencen_hoy` | Los que vencen hoy; de viernes a domingo, hasta el domingo, igual que el PDF de la app. `titulo` y `vence_texto` aclaran el día. |
| `clientes_sin_comprar` | Alerta, por cliente y empresa: pasaron entre 1 y 3 veces su intervalo habitual sin comprarle a esa empresa. |
| `clientes_perdidos` | Igual, pero pasaron más de 3 veces su intervalo, o más de 365 días. El PDF no los muestra. |

El intervalo habitual es la mediana de días entre las últimas compras (hasta 12 intervalos, .5 para
arriba) y hacen falta 3 días de compra distintos. Se calcula para cada par cliente-empresa, con las mismas
reglas que el PDF pero cualquier día, no solo los lunes. Un cliente puede aparecer una vez por
empresa: `ultima_compra_otra_empresa` muestra si les sigue comprando a otras (sin contar empresas
archivadas). Las listas van completas, sin recorte, de mayor a menor `veces_su_ritmo` (días sin
comprar / intervalo); cada par suma unos 210 bytes de JSON.

El monto es el saldo: monto base menos pagos y notas de crédito, sin borradores ni anulados. Las
deudas sin monto se listan pero no suman. Lo que queda afuera (sin vencimiento, ya pagado sin
marcar como cobrado, pares sin intervalo calculable) se cuenta en `aviso`.

Las reglas están copiadas de `backend/models.py`, `backend/services/saldos.py` y
`reporte_diario/regularidad.py`. Si cambian allá, hay que cambiarlas acá; `tests/test_base.py`
compara los dos resultados.

## Variables

| Variable | Uso |
| --- | --- |
| `MCP_TOKEN` | Obligatoria, 32 caracteres o más. |
| `MCP_DATABASE_URL` | Obligatoria, con el usuario `mcp_reader`. Con otro usuario no arranca, y no usa `DATABASE_URL`. |
| `PORT` / `HOST` | Por defecto `8000` y `127.0.0.1`. Al desplegar, `HOST=0.0.0.0`. |
| `MCP_ALLOWED_HOSTS` | Dominios públicos permitidos, separados por coma y sin `https://`. Si falta, responde 421. |
| `MCP_ALLOWED_ORIGINS` | Orígenes permitidos, con `https://`. Solo hace falta si el log dice `Invalid Origin header`. |

## Tests

Python 3.10 a 3.12 y PostgreSQL instalado (`initdb`, `pg_ctl` y `psql` en el PATH, o su carpeta en
`MCP_TEST_PG_BIN`). Crean su propia base en `127.0.0.1` y la borran al terminar; no usan
`DATABASE_URL` ni el `.env`. Comparan contra la app de la rama `MCP_APP_REF` (por defecto
`feat/reporte-regularidad`); si esa rama no está, los tests con base se saltean.

```bash
pip install -r requirements-dev.txt
python -m pytest -rs
```

## Puesta en producción

En bash, desde la raíz del repo. `URL_ADMIN` es la URL de la base con el rol dueño de las tablas;
cargala sin escribirla en el comando: `read -rs URL_ADMIN`.

1. **Rol y vistas.** Se puede repetir. Si detecta permisos de más, aborta sin dejar nada.

   ```bash
   psql "$URL_ADMIN" -X -v ON_ERROR_STOP=1 -f mcp_prueba/sql/01_mcp_reader.sql
   ```

2. **Contraseña del rol.** Solo letras y números (`openssl rand -hex 24`), guardada en un gestor de
   contraseñas. `\password` la cifra antes de mandarla.

   ```bash
   psql "$URL_ADMIN" -X -c '\password mcp_reader'
   ```

3. **Variables**, sin desplegar todavía. La URL es
   `postgresql://mcp_reader:CONTRASEÑA@HOST_INTERNO:PUERTO/BASE`, con el host privado de Railway. El
   token nuevo sale de `openssl rand -hex 32`.

   ```bash
   read -rs V && printf %s "$V" | railway variable set MCP_DATABASE_URL --stdin --skip-deploys -s mcp_duet
   read -rs V && printf %s "$V" | railway variable set MCP_TOKEN --stdin --skip-deploys -s mcp_duet
   unset V
   ```

4. **Desplegar.**

   ```bash
   railway up ./mcp_prueba --path-as-root -s mcp_duet
   ```

5. **Verificar** sin mostrar clientes ni montos: solo fecha, aviso y cantidades.

   ```bash
   read -rs MCP_TOKEN
   curl -sS "https://DOMINIO/mcp" \
     -H @<(printf 'Authorization: Bearer %s' "$MCP_TOKEN") \
     -H 'Accept: application/json, text/event-stream' -H 'Content-Type: application/json' \
     -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"reporte_del_dia","arguments":{}}}' |
     jq '.result | {isError} + (.structuredContent // {} | {generated_at, aviso,
       vencidas: .vencidas.cantidad, sin_monto: .vencidas.cantidad_sin_monto,
       vencen_hoy: .vencen_hoy.cantidad, sin_comprar: (.clientes_sin_comprar | length),
       perdidos: (.clientes_perdidos | length)})'
   ```

6. **Actualizar el token** en el conector de Duet. La URL y el nombre de la herramienta no cambian.

**Volver atrás.** `psql "$URL_ADMIN" -X -v ON_ERROR_STOP=1 -f mcp_prueba/sql/99_rollback.sql` corta
el acceso en el momento, sin desplegar: la herramienta pasa a responder con error. No toca las
tablas de la app. No conviene volver a la versión anterior del servidor: devuelve datos inventados.

## Tamaño de la respuesta

[Claude documenta](https://claude.com/docs/connectors/building) un máximo de unos 150.000 caracteres
por resultado en claude.ai y Desktop; para Duet no publica un valor propio. El reporte viaja dos
veces, como texto y como `structuredContent`, porque la especificación de MCP lo recomienda, y la
documentación no dice si el máximo cuenta una copia o las dos.

Cada deuda ocupa entre 230 y 290 caracteres por copia. El máximo se alcanza con unas 500 a 650
deudas si cuenta solo el texto, o con unas 250 a 300 si cuentan las dos. Nada se recorta: si la base
real se acerca, hay que dividir el reporte en partes.

## Migraciones de la app

PostgreSQL no deja cambiar el tipo ni borrar una columna que usa una vista, y la app no arranca si
falla una migración. Agregar columnas no molesta, y ninguna migración actual choca. Antes de una que
cambie el tipo o borre columnas de `order`, `client`, `company`, `collection`, `logistics_status` o
`collection_payment`: correr `99_rollback.sql`, migrar, correr `01_mcp_reader.sql` y volver a poner
la contraseña.

## Límite conocido

Con la contraseña de `mcp_reader`, por fuera de este servidor, se puede apagar el modo solo lectura
de la sesión y crear tablas temporales u objetos grandes: PostgreSQL se lo permite a cualquier rol.
Las tablas de la app siguen sin poder leerse ni modificarse.

## Agregarlo en Claude

Claude se conecta desde la nube de Anthropic: necesita una URL pública con HTTPS en el puerto 443.

1. En Claude, ir a los conectores, "+ Add" y "Add custom connector".
2. Pegar la URL completa, por ejemplo `https://mcp.example.com/mcp`.
3. En "Sign-in method" elegir **API key**, pegar el token y en "Send as" elegir
   **Authorization: Bearer**. No elegir OAuth, aunque aparezca como detectado.
4. Revisar que `reporte_del_dia` no esté en "Always ask": una tarea programada podría quedar
   esperando la aprobación.

## Probar la tarea programada

1. **Chat primero.** Pedirle a Duet: "Usá `reporte_del_dia` y mostrame el `generated_at`".
   En el log del servidor tiene que aparecer una línea con ese mismo valor:

   ```text
   2026-01-15T09:30:00-03:00 tool=reporte_del_dia
   ```

2. **Programar.** Pedirle que haga lo mismo una sola vez, unos 10 minutos más adelante.
3. **Cerrar la app** y no abrirla hasta que pase la hora.
4. **Comparar** el mensaje de Duet con el log:

| Log | Mensaje de Duet | Conclusión |
| --- | --- | --- |
| Línea nueva a la hora programada | Mismo `generated_at` | Funciona. |
| Línea nueva a la hora programada | No llegó, o trae otro valor | Llamó al servidor, pero falló la entrega o usó datos viejos. |
| Sin línea nueva | Trae datos | Respuesta repetida o inventada: no funciona. |
| Sin línea nueva | Pide permiso o da error | Revisar los permisos del conector y repetir. |

Repetir al menos dos veces, en días distintos, antes de darlo por bueno.
