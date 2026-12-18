# Vacho

**fun way of running ads**

Vacho es un servidor [MCP](https://modelcontextprotocol.io) que conecta Claude con las cuentas de anuncios de tus clientes: **Meta Ads, GA4, Google Ads y Search Console**. Le preguntas a Claude en lenguaje normal y él consulta los datos por ti:

- rendimiento por campaña, ad set, anuncio o asset group (PMax y Demand Gen incluidos)
- un resumen cruzado entre plataformas, con GA4 como métrica común
- una auditoría de UTMs que te dice qué parte del gasto no llega a GA4
- un **almacén local** con tu raw data diaria (campaña, ad set y anuncio) que Claude consulta sin volver a la API, y que puedes exportar a Excel o Power BI
- **auditar Google Ads**: te pregunta el alcance y devuelve hallazgos con evidencia y una lista de cambios priorizada; si lo activas por cliente, aplica los de keywords (agregar, negativas, pausar) con dry-run y confirmación, nunca presupuestos ni pujas
- **cruzar con tu CRM** (Respond.io + un Google Sheet de resultados) para ver el costo real por conjunto: por cita, venta o matrícula, lo que cuente tu negocio, no solo por conversación
- **publicar** un resumen diario por cuenta, con desglose por campaña, conjunto y anuncio, a un portal web para tus clientes (`vacho publish`), sin tokens ni raw data

Corre **en tu PC**: tus tokens y datos no pasan por ningún servidor intermedio. Por defecto es **solo lectura**. Si las activas, hay acciones opcionales para pausar o activar y ajustar el presupuesto diario en Meta, con dry-run, confirmación explícita, un límite de ±20% por día y un changelog.

## Instalar como plugin de Claude Code (recomendado)

La forma más fácil es el instalador de [crowbar.pe/vacho](https://crowbar.pe/vacho/): lo puede correr Claude por ti, sin terminal ni cuenta de GitHub. A mano, necesitas [uv](https://docs.astral.sh/uv/) y, en Claude Code:

```bash
/plugin marketplace add Vachoooo33/vacho#estable
```

```bash
/plugin install vacho@vacho
```

Al instalar te pide la **carpeta de Vacho**: donde vivirán `.env`, `clients/` y `data/` en tu PC (por ejemplo `Documentos/vacho`). Después escribe `/vacho:empezar`: te explica qué hace Vacho, revisa qué te falta y te da el siguiente paso. `/vacho:setup` te guía paso a paso: credenciales de solo lectura, primer sync y sync diario automático. Para conectar tus cuentas por primera vez, sigue [docs/CONECTAR.md](docs/CONECTAR.md): Meta, GA4, Google Ads, Respond.io y Search Console, paso a paso y sin experiencia técnica. Al final, arma la ficha de contexto de cada cliente con `/vacho:contexto` ([docs/CONTEXTO.md](docs/CONTEXTO.md)): quién responde los mensajes y con qué reglas, para que Claude no recomiende a ciegas.

Skills incluidas, entre otras: `/vacho:empezar`, `/vacho:como-van`, `/vacho:reporte-semanal`, `/vacho:auditoria-utm`, `/vacho:fatiga-creativa`, `/vacho:comparar-periodos` y `/vacho:setup`. Los nombres están en español, pero puedes pedir todo en inglés ("weekly report", "how are my campaigns doing?"): Claude encuentra la skill y te responde en tu idioma.

**Actualizar:** desde tu carpeta de Vacho, en la terminal:

```bash
vacho update
```

Actualiza el plugin, el comando `vacho` y la tarea diaria de una vez, y te dice qué cambió. Después reinicia Claude Code (o `/reload-plugins`). Hay dos canales: **estable** (por defecto: lo que ya corrió al menos una semana con clientes reales) y **beta** (`main`, donde se desarrolla en vivo): `vacho update --canal beta` o `--canal estable` lo cambia y lo recuerda. Si una versión te da problemas, `vacho update --version 0.43.1` vuelve a esa versión (solo esa vez).

## Instalar en Claude Desktop

Necesitas Python 3.11 o superior.

**1. Clona el repo e instala.** En Windows, usa PowerShell:

```bash
git clone https://github.com/Vachoooo33/vacho.git
```

```bash
cd vacho
```

```bash
python -m venv .venv
```

```bash
.venv\Scripts\pip install -e .
```

En Mac o Linux, el último paso es `.venv/bin/pip install -e .`

**2. Configura las credenciales.** Copia `.env.example` como `.env`. Luego, por cada cliente, copia `clients/_template.env.example` como `clients/<cliente>.env` y rellena sus tokens. Esos archivos nunca se suben a git.

**3. Conecta Vacho a Claude Desktop.** Abre **Settings → Developer → Edit Config** y agrega:

```json
{
  "mcpServers": {
    "ads-readonly": {
      "command": "C:\\ruta\\a\\vacho\\.venv\\Scripts\\vacho.exe",
      "env": { "VACHO_HOME": "C:\\ruta\\a\\vacho" }
    }
  }
}
```

En Mac o Linux, el comando es `/ruta/a/vacho/.venv/bin/vacho`.

**4. Prueba.** Reinicia Claude Desktop y pídele: *"usa list_clients"*.

**5. Guarda tu data en local (opcional).** Con `vacho sync --client <cliente>` bajas los últimos 180 días a `data/vacho.duckdb`. Después, Claude responde desde ahí con `get_stored_performance` y `query_data`. Para que se actualice solo cada mañana: `vacho schedule install --at 07:00`.

Para conectar tus cuentas paso a paso: [docs/CONECTAR.md](docs/CONECTAR.md). La guía completa, con cómo sacar cada token de Meta, GA4 y Google Ads, las tools, los guardrails y las decisiones de diseño, está en [docs/GUIA.md](docs/GUIA.md).

## Tests

```bash
pip install -e ".[dev]"
```

```bash
pytest -q
```

## Licencia

[Apache-2.0](LICENSE). Vacho es un proyecto independiente que usa las APIs públicas oficiales de Meta y Google, y no está afiliado a ellas. Ver [NOTICE](NOTICE).
