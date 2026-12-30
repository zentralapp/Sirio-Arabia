# Servidor MCP de Sirio Arabia

Conector de solo lectura para Claude Duet: el reporte del día y once herramientas para consultar
clientes, empresas, catálogos, pedidos, deudas y el calendario. Ninguna crea, modifica ni borra.

- **Muestra datos reales** de la base de la app, de todos los vendedores: quien tenga el token ve
  todo. Si la base no responde, devuelve un error; nunca datos inventados.
- Entra con el rol `mcp_reader`, que solo puede leer las vistas del esquema `mcp`.
- No depende del resto del repo: se despliega subiendo esta carpeta sola.
- El log guarda la hora de cada llamada y, si falla, el tipo de error. Nunca nombres, montos ni lo que se buscó.

## Herramientas

| Herramienta | Qué trae | Filtros |
| --- | --- | --- |
| `reporte_del_dia` | Vencidas, vencen hoy, sin comprar y perdidos según su ritmo | |
| `buscar_clientes` | Provincia, forma de pago, empresas (trabaja, trabajaba, a incorporar) y última compra | `buscar`, `provincia`, `incluir_archivados` |
| `ficha_cliente` | Legajo, plazo con cada empresa, contactos, entregas y resumen de deudas | `cliente` o `cliente_id` |
| `buscar_empresas` | Demora, plazo, forma de pago, cantidad de clientes y qué catálogo hay | `buscar`, `incluir_archivadas` |
| `ficha_empresa` | Legajo y sus clientes, con plazo y última compra | `empresa` o `empresa_id` |
| `catalogo_empresa` | Filas de la planilla de productos, con sus columnas originales | `empresa` o `empresa_id`, `buscar` |
| `leer_catalogo` | Catálogos en PDF o imagen, por páginas: el texto, o la página como imagen | `empresa` o `empresa_id`, `catalogo_id`, `buscar`, `ver`, `zona` |
| `listar_pedidos` | Fechas, productos, importe y estado | cliente, empresa, `desde`, `hasta`, `estado_entrega` |
| `detalle_pedido` | Un pedido, el origen de su vencimiento y todos sus pagos | `pedido_id` |
| `listar_deudas` | Monto, saldo, vencimiento y pagos | `situacion`, cliente, empresa, `vence_*`, `cobro_*` |
| `calendario` | Entregas estimadas, vencimientos y cumpleaños | `desde`, `hasta`, `tipo`, cliente, empresa |
| `clientes_sin_compras` | Sin comprar hace 1 a 2, 2 a 3 y 3 meses o más; aparte, los que nunca compraron | `tramo`, `agrupar_por`, empresa |

Las listas se piden con `limite` (25, máximo 100) y `desde_fila`; `paginado` trae el total y el
`siguiente`. Los nombres se buscan sin acentos ni mayúsculas; si hay más de uno, la herramienta no
elige: devuelve los candidatos con su id.

**Lo que el sistema no guarda**, y por eso no aparece:

- Número de factura: hay tipo de comprobante (FACTURA o REMITO) y si tiene adjuntos.
- Productos de un pedido como lista: son texto libre y pueden faltar.
- "Anticipado" como condición de pago.
- Entregas confirmadas: `entrega_real` suele ser una copia de la estimada. Van las dos fechas, y
  `entrega_real_igual_a_estimada`.

**Reglas propias.** `pagadas_sin_marcar` separa las deudas cuyos pagos cubren el importe pero nadie
marcó como cobradas, igual que el reporte. Una deuda cobrada tiene saldo 0 aunque falten pagos. Sin
monto es `null`, nunca 0, y los totales dicen cuántas faltan. Pedidos, deudas y calendario incluyen
clientes y empresas archivados; las búsquedas y `clientes_sin_compras` no. Los eliminados, los
borradores y los pagos anulados no aparecen nunca. Los meses son de calendario: el 31/03, "hace un
mes" es el 28/02.

**Datos personales.** Se ven CUIT, teléfonos, mails, direcciones, contactos y cumpleaños (sin año). No
se exponen usuarios de la app, quién anuló un pago, direcciones de archivos, notas personales de los
contactos ni datos de cuentas bancarias (solo si están cargados).

**Catálogo.** Se lee de `company_product_sheet.data`, donde la app guarda el archivo. Acepta `.xlsx` y
`.csv`; un `.xls` hay que volver a subirlo. Los catálogos en PDF o imagen van por
`leer_catalogo`.

**Catálogo en PDF o imagen.** Sale de la vista `mcp.empresa_catalogo_documento`, que solo tiene la
categoría `CATALOGO` de empresas activas; las demás categorías (constancias, cuentas bancarias) no se
pueden abrir. Cada archivo se abre en un proceso aparte (`lector.py`), sin el token ni la URL de la base.

- Las páginas con texto van como texto, ordenado por renglones como se ve (` | ` separa columnas); los
  escaneos, como imagen reducida (PNG de 8 grises si entra; si no, JPEG). Un folleto, con poco texto y
  algo dibujado, lleva las dos cosas: el nombre del producto suele estar solo en el dibujo. No hay OCR: el número de un
  escaneo lo lee Claude mirando la imagen, y `buscar` no encuentra nada en esas páginas.
- Límites: archivo de 30 MB, 400 páginas, 60 megapíxeles, 1 GB de memoria, 45 segundos por paso y dos
  lecturas a la vez. Si se pasa, está dañado o tiene contraseña, responde con un aviso.
- Por respuesta: unos 60.000 caracteres de texto, o hasta 110.000 de imágenes (de una a tres páginas) y
  25.000 de texto. `siguiente_pagina` dice por dónde seguir.
- No lleva `structuredContent`: ahí no entran imágenes. Claude documenta que admite imágenes en los
  resultados, pero no dice qué hace Duet: hay que probarlo con un escaneo después de publicar.

## Reglas de `reporte_del_dia`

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
y `tests/test_consultas.py` comparan los dos resultados.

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
`DATABASE_URL` ni el `.env`. Comparan contra el backend commiteado en esta rama (`MCP_APP_REF`, por
defecto `HEAD`). El reporte diario de la app todavía no está acá: mientras falte, su cálculo se toma de
`MCP_REPORTE_REF` (por defecto `feat/reporte-regularidad`), y sin esa rama se saltean solo esas
comparaciones. La primera línea de pytest dice qué commits usó.

```bash
pip install -r requirements-dev.txt
python -m pytest -rs
```

## Puesta en producción

En bash, desde la raíz del repo. `URL_ADMIN` es la URL de la base con el rol dueño de las tablas;
cargala sin escribirla en el comando: `read -rs URL_ADMIN`.

**Si ya está andando la versión con solo `reporte_del_dia`**, alcanza con los pasos 1, 4 y 5, en ese
orden (también para sumar `leer_catalogo`): el rol, la contraseña, el token y las variables no cambian. El servidor viejo sigue andando con
las vistas nuevas. Al final, en Claude, actualizar el conector para que vea las herramientas y revisar
que ninguna haya quedado en "Always ask".

1. **Rol y vistas.** Se puede repetir y no toca la contraseña. Si detecta permisos de más, aborta sin
   dejar nada.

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

   Lo mismo con las demás: cambiar `name` y mirar solo `isError` y el total. Con `listar_deudas`:

   ```bash
   curl -sS "https://DOMINIO/mcp" \
     -H @<(printf 'Authorization: Bearer %s' "$MCP_TOKEN") \
     -H 'Accept: application/json, text/event-stream' -H 'Content-Type: application/json' \
     -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"listar_deudas","arguments":{"limite":1}}}' |
     jq '.result | {isError, total: .structuredContent.paginado.total}'
   ```

6. **Actualizar el token** en el conector de Duet. La URL y el nombre de la herramienta no cambian.

**Volver atrás.** Ninguna de las dos toca las tablas de la app ni necesita desplegar:

- `98_volver_a_reporte.sql` quita solo las vistas nuevas. `reporte_del_dia` sigue andando, con la misma
  contraseña; las demás responden con error. Después se puede desplegar el servidor anterior (3cfbb81).
  Si alguna vez se vuelve a correr el `01` de esa versión, antes hay que correr este.
- `99_rollback.sql` corta todo el acceso y borra el rol: para volver hay que poner la contraseña de nuevo.

```bash
psql "$URL_ADMIN" -X -v ON_ERROR_STOP=1 -f mcp_prueba/sql/98_volver_a_reporte.sql
```

## Tamaño de la respuesta

[Claude documenta](https://claude.com/docs/connectors/building) un máximo de unos 150.000 caracteres
por resultado en claude.ai y Desktop; para Duet no publica un valor propio. El reporte viaja dos
veces, como texto y como `structuredContent`, porque la especificación de MCP lo recomienda, y la
documentación no dice si el máximo cuenta una copia o las dos.

Cada deuda ocupa entre 230 y 290 caracteres por copia. El máximo se alcanza con unas 500 a 650
deudas si cuenta solo el texto, o con unas 250 a 300 si cuentan las dos. Nada se recorta: si la base
real se acerca, hay que dividir el reporte en partes.

Las demás herramientas cortan la página a unos 55.000 caracteres por copia, aunque se pida un `limite`
mayor, y `siguiente` dice por dónde seguir. Con datos de prueba, 25 pedidos o deudas ocupan unos 13.000.

La lista de herramientas (`tools/list`) ocupa unos 21.500 caracteres y un test le pone un tope de 22.000:
Claude puede cargarla en cada conversación. Por eso las consultas no publican esquema de salida.

## Migraciones de la app

PostgreSQL no deja cambiar el tipo ni borrar una columna que usa una vista, y la app no arranca si
falla una migración. Agregar columnas no molesta, y ninguna migración actual choca. Antes de una que
cambie el tipo o borre columnas de una tabla que usan las vistas:

- `order`, `client`, `company`, `collection`, `logistics_status` o `collection_payment`: correr
  `99_rollback.sql`, migrar, correr `01_mcp_reader.sql` y volver a poner la contraseña.
- `client_company_link`, `client_branch`, `client_delivery_place`, `client_birthday`,
  `client_document`, `company_document`, `company_product_sheet` u `order_attachment`: alcanza con
  `98_volver_a_reporte.sql`, migrar y `01_mcp_reader.sql`; la contraseña queda.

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
4. Revisar que ninguna herramienta que use una tarea programada esté en "Always ask": la
   tarea podría quedar esperando la aprobación.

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
