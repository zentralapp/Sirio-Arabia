# Servidor MCP de prueba

Prueba descartable para responder una pregunta: ¿Claude Duet puede usar un conector propio
desde el chat y, sobre todo, desde una **tarea programada**?

- Una sola herramienta de solo lectura, `reporte_del_dia`: deudas vencidas, deudas que vencen
  hoy y clientes que hace tiempo no compran.
- **Todos los datos son inventados.** No usa el backend, ni una base de datos, ni archivos `.env`.
- **Despliegue: pendiente de decisión.** Por ahora corre solo en local.

## Correrlo en local

Python 3.10 a 3.12. Desde esta carpeta, con un entorno virtual creado fuera del repo:

```bash
pip install -r requirements.txt
export MCP_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
python servidor.py
curl http://127.0.0.1:8000/healthz   # ok (desde otra terminal)
```

| Variable | Uso |
| --- | --- |
| `MCP_TOKEN` | Obligatoria, 32 caracteres o más. Sin ella el servidor no arranca. No la subas al repo. |
| `PORT` / `HOST` | Por defecto `8000` y `127.0.0.1`. Al desplegar, `HOST=0.0.0.0`. |
| `MCP_ALLOWED_HOSTS` | Dominios públicos permitidos, separados por coma y sin `https://`. Si falta, responde 421. |
| `MCP_ALLOWED_ORIGINS` | Orígenes permitidos, con `https://`. Solo hace falta si el log dice `Invalid Origin header`. |

## Correr los tests

```bash
pip install -r requirements-dev.txt
python -m pytest
```

## Agregarlo en Claude

Claude se conecta desde la nube de Anthropic: necesita una URL pública con HTTPS en el puerto
443, así que **este paso requiere el despliegue pendiente**.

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
