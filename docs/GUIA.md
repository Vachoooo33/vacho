# Vacho

**fun way of running ads**

Vacho es un servidor [MCP](https://modelcontextprotocol.io) que le da a Claude acceso a los datos de anuncios de tus clientes (Meta, GA4 y Google Ads) para analizarlos en lenguaje natural:

> "Dame el blended de Tienda Demo del último mes y dime qué campañas no están llegando a GA4."

Es open source (Apache-2.0) y **local-first**: corre en tu PC, con tus credenciales, y tus datos no pasan por ningún servidor intermedio.

---

## Principios

1. **Local-first.** Claude Desktop o Claude Code lanzan Vacho como un proceso en tu máquina (transporte `stdio`). Los tokens, los perfiles de clientes y el changelog viven en tu disco. Vacho solo se conecta a las APIs oficiales de Meta y Google. Desactivamos el chequeo de actualizaciones y la telemetría de FastMCP.
2. **Solo lectura por defecto.** El cliente HTTP de lectura no tiene método POST. Las consultas a Google Ads son GAQL, que solo admite `SELECT`, y GA4 usa el scope `analytics.readonly`.
3. **Escrituras opt-in y con guardrails** (Fase 2). Se activan con un flag y usan un token separado. Funcionan con dry-run por defecto, exigen confirmación explícita, limitan las subidas de presupuesto a +20% por día (bajar es inmediato; pasar el límite pide un «sí» aparte), no permiten borrar y registran todo en un changelog.
4. **Multi-cliente.** Un perfil por cliente. Las credenciales de un cliente nunca se cargan en el entorno del proceso, así que no se pueden cruzar con las de otro.
5. **Solo APIs oficiales.** Nada de scraping ni de automatizar el navegador.

---

## Arquitectura

```
Claude (Desktop / Code)
   │  MCP over stdio (local)
   ▼
vacho/server.py        FastMCP: expone tools, traduce errores a mensajes claros
vacho/tools.py         lógica de cada tool (testeable sin MCP)
vacho/registry.py      crea y cachea las fuentes por cliente (lazy)
vacho/config.py        .env global + clients/<cliente>.env aislados
   │
   ├── sources/meta.py         Graph API insights   ─┐
   ├── sources/ga4.py          GA4 Data API          ├─► PerfRow (esquema común)
   ├── sources/google_ads.py   GAQL search_stream   ─┘
   │
   ├── analysis.py      blended summary + auditoría de UTMs (funciones puras)
   ├── store/           almacén local DuckDB: sync diario + consultas + exportes
   └── writes/          Meta status/budget con guardrails + changelog CSV (opt-in)
```

**Esquema común** (`PerfRow`): `platform, campaign, date, spend, impressions, clicks, results, cost_per_result`, más `level`, `entity_id`, `entity_name`, `result_type`, `currency` y `extra` (las métricas propias de cada plataforma: reach, frequency, ROAS, channel_type…).

| Plataforma | `results` significa | `spend` |
|---|---|---|
| Meta | conversaciones de mensajería iniciadas + leads (configurable) | sí |
| Google Ads | conversions (solo las acciones marcadas como *primary*) | sí |
| GA4 | key events (antes "conversions") | `null`, porque GA4 no conoce el gasto de Meta |

---

## Setup paso a paso

¿Primera vez? En Claude escribe `/vacho:empezar` (0.39): te explica qué hace Vacho, revisa qué te falta (carpeta, cliente, cuentas conectadas, primer sync, sync diario) y te da el siguiente paso, uno a la vez. Las skills tienen nombre en español, pero entienden pedidos en inglés y responden en tu idioma.

### 1. Instalar

Requisitos: Python 3.11+.

```bash
git clone https://github.com/Vachoooo33/vacho.git
```

```bash
cd vacho
```

```bash
python3 -m venv .venv
```

```bash
source .venv/bin/activate
```

En Windows, el paso anterior es `.venv\Scripts\activate`.

```bash
pip install -e ".[dev]"
```

### 2. Configuración global

```bash
cp .env.example .env
```

Ajusta `VACHO_TIMEZONE` (por defecto `America/Lima`). Ese valor define qué cuenta como "ayer" y cuándo empieza el "día" para el límite de presupuesto.

### 3. Crear un perfil por cliente

```bash
cp clients/_template.env.example clients/tienda_demo.env
```

El nombre del archivo es el nombre del cliente (`client="tienda_demo"` en las tools). Solo se admiten minúsculas, números, `_` y `-`.

Si manejas un solo cliente, puedes poner las credenciales directamente en `.env` y no crear la carpeta `clients/`.

> **Desde la 0.58, pega las claves con `vacho conectar`:** abre una página local en tu navegador donde pegas el token de Meta, el de Respond.io, el archivo de la app de Google y los IDs de GA4 y Google Ads. Vacho prueba cada uno con la plataforma y lo guarda en `clients/<cliente>.env` (Google: en el `.env` raíz, como `google-auth`), sin mostrarlo de vuelta. Rechaza tokens de Meta con `ads_management`. Los pasos de abajo siguen siendo cómo **crear** cada clave.

### 4. Meta Marketing API

1. Entra a [developers.facebook.com](https://developers.facebook.com), crea una app de tipo **Business** y agrega el producto **Marketing API**.
2. En **Business Settings → System Users**, crea un system user, asígnale la cuenta publicitaria del cliente y genera un token con **solo el permiso `ads_read`**. Ese es tu `META_ACCESS_TOKEN`.
3. Copia el **App Secret** (App settings → Basic) en `META_APP_SECRET`. Con él Vacho firma cada llamada (`appsecret_proof`): si alguien roba el token, no le sirve sin el secret.
4. Pon el ID de la cuenta publicitaria en `META_AD_ACCOUNT_ID`, con o sin el prefijo `act_`.
5. `META_API_VERSION` viene en `v24.0`. Meta lanza versiones nuevas varias veces al año y cada una dura unos 2 años: revisa el [changelog](https://developers.facebook.com/docs/graph-api/changelog) y súbela cuando corresponda.
6. Opcional: en `META_RESULT_ACTIONS` defines qué cuenta como "resultado". Para una tienda que vende casi todo en su web sería `omni_purchase` (el total de compras: web, app y tienda). Si vendes de las dos formas, déjalo como está: desde 0.60 las campañas de compra se miden solas en compras y ROAS (ver «Dos formas de vender»).

### 5. GA4 Data API

1. En [Google Cloud Console](https://console.cloud.google.com), crea o elige un proyecto y habilita la **Google Analytics Data API**.
2. Crea una **Service Account** y descarga su clave en JSON, dentro de `secrets/` (ignorada por git).
3. En GA4, ve a **Admin → Property access management** y agrega el email de la service account como **Viewer**.
4. Rellena `GA4_PROPERTY_ID`, que es el ID **numérico** de la propiedad (no el `G-XXXX`), y `GA4_CREDENTIALS_FILE=secrets/<archivo>.json`.
5. Opcional: `GA4_KEY_EVENTS=generate_lead,purchase` desglosa key events específicos.

### 6. Google Ads API

Desde septiembre de 2026 el developer token ya no controla el acceso: el nivel de acceso es del **proyecto de Google Cloud** del cliente OAuth. `GOOGLE_ADS_DEVELOPER_TOKEN` queda opcional.

1. En Google Cloud (el mismo proyecto de GA4), habilita la **Google Ads API** y, en su página *Descripción general*, solicita el nivel **Explorador** (se aprueba en minutos y ya llama a cuentas reales). *Básico* exige verificar la marca del proyecto.
2. En **Google Auth Platform**: público **Externo** y **Publicar aplicación** (en modo prueba el permiso vence a los 7 días). Crea un cliente tipo **App de escritorio** y descarga su JSON a `secrets/google-oauth-client.json`.
3. En la PC, desde tu carpeta de Vacho:

```bash
vacho google-auth --mcc 123-456-7890
```

   Se abre el navegador: entra con el usuario de Google que ve las cuentas (idealmente vía tu MCC) y acepta. Vacho guarda `GOOGLE_ADS_CLIENT_ID`, `GOOGLE_ADS_CLIENT_SECRET`, `GOOGLE_ADS_REFRESH_TOKEN` y `GOOGLE_ADS_LOGIN_CUSTOMER_ID` en el `.env` raíz, **sin imprimirlos**. Un solo login sirve para todos los clientes del MCC.
4. En cada `clients/<cliente>.env` solo pones `GOOGLE_ADS_CUSTOMER_ID` (la cuenta del cliente). Los valores vacíos en un perfil no pisan los del `.env` raíz.
5. Recomendado: que el usuario con el que autorizas tenga acceso **"Solo lectura"**. Google Ads no tiene un scope OAuth de solo lectura, así que esa es la segunda capa de seguridad.

### 7. Conectar con Claude

**Claude Code:**

```bash
claude mcp add ads-readonly --env VACHO_HOME=/ruta/a/vacho -- /ruta/a/vacho/.venv/bin/vacho
```

**Claude Desktop:** edita `claude_desktop_config.json` (en Settings → Developer → Edit Config):

```json
{
  "mcpServers": {
    "ads-readonly": {
      "command": "/ruta/a/vacho/.venv/bin/vacho",
      "env": { "VACHO_HOME": "/ruta/a/vacho" }
    }
  }
}
```

En Windows, el comando es `C:\\ruta\\a\\vacho\\.venv\\Scripts\\vacho.exe`.

`VACHO_HOME` le dice a Vacho dónde están `.env` y `clients/`, porque Claude lo lanza desde otra carpeta. Después de configurarlo, reinicia Claude y pregúntale: *"usa list_clients"*.

---

## Tools

| Tool | Qué hace |
|---|---|
| `list_clients()` | Lista los perfiles configurados y si las escrituras están activas |
| `vacho_first_steps()` | Primeros pasos: qué falta de la instalación (cuentas conectadas por cliente como sí/no, nunca valores) y el siguiente paso. Skill: `/vacho:empezar` |
| `get_meta_performance(date_range, level, client, daily, max_rows)` | Insights por `campaign` / `adset` / `ad` |
| `get_ga4_performance(date_range, dimensions, client, max_rows)` | Sesiones, usuarios y key events por source, medium y campaign (o por las dimensiones que pidas) |
| `get_google_ads_performance(date_range, level, client, daily, max_rows)` | `campaign` / `ad_group` / `ad` / `asset_group`, con PMax y Demand Gen |
| `audit_google_ads(date_range, client, campaign_types, campaign_id, only_enabled, by_campaign, min_spend)` | Auditoría de solo lectura: conversiones principales dudosas, cuota de impresiones perdida por presupuesto o ranking, términos que gastan sin convertir, términos que convierten y no son keyword, Quality Score, calidad de anuncios y grupos de recursos, políticas, y dispositivos, horas o días caros. Cada hallazgo trae evidencia y una acción. Skill: `/vacho:auditoria-google-ads`, que primero pregunta el alcance |
| `get_blended_summary(date_range, client)` | Una tabla por plataforma, más GA4 como métrica común deduplicada |
| `check_utm_consistency(date_range, client)` | Cruza nombres de campaña con `utm_campaign` y marca los gaps, ordenados por gasto en riesgo |

**`date_range`:** `last_7d`, `last_14d`, `last_28d`, `last_30d`, `last_90d`, `today`, `yesterday`, `this_month`, `last_month`, o un rango propio `2026-11-01..2026-11-30`. Los presets `last_Nd` son los N días completos que terminan ayer, porque el día de hoy está incompleto.

### Decisiones de análisis

- **Reach no se suma.** Por defecto, Meta devuelve el periodo completo (`time_increment=all_days`), así reach y frequency vienen deduplicados. Con `daily=True` obtienes la tendencia diaria, pero no sumes el reach de varios días.
- **El blended no suma "results" entre plataformas.** Un chat de WhatsApp en Meta y una conversión primaria en Google son eventos distintos, con usuarios que se solapan. Como vara común se usa el **costo por key event pagado de GA4**: gasto total ÷ key events de tráfico pagado.
- **Fallos parciales.** Si una plataforma falla, el blended sigue y la muestra con `status: error` y el motivo.
- **PMax no tiene ad groups.** Para ver PMax por debajo del nivel de campaña, usa `level="asset_group"`.

### Estados de `check_utm_consistency`

| Estado | Significado |
|---|---|
| `missing_in_ga4` | Hay gasto, pero ninguna sesión en GA4 con ese `utm_campaign`. Es el gasto que no puedes medir on-site. |
| `format_mismatch` | El nombre es el mismo, pero cambian mayúsculas o separadores. GA4 distingue mayúsculas y parte los datos en varias filas. |
| `probable_typo` | Nombres muy parecidos pero no iguales (≥85% de similitud). |
| `non_paid_medium` | La campaña coincide, pero GA4 la ve como orgánica o referral. |
| `orphan_in_ga4` | Hay tráfico pagado en GA4 sin una campaña que le corresponda. |
| `not_set_paid` | Hay tráfico pagado con `utm_campaign` vacío. |

Tip para Meta: en los URL parameters del anuncio usa `utm_source=facebook&utm_medium=paid_social&utm_campaign={{campaign.name}}`.

---

## Actualizar y canales (0.38)

Un solo comando, desde tu carpeta de Vacho:

```bash
vacho update
```

1. **Plugin de Claude Code:** `claude plugin marketplace update` y `claude plugin update`. Si el marketplace sigue otra rama que la del canal, lo quita, lo vuelve a agregar con `Vachoooo33/vacho#<rama>` y reinstala el plugin con la misma carpeta de Vacho. Desde 0.59.1 también deja instaladas sus librerías, para que Claude Code no espere al abrir.
2. **Comando de terminal:** `uv tool install --force "git+https://github.com/Vachoooo33/vacho@<rama>"`.
3. **Tarea diaria:** si hay una, la vuelve a instalar con la misma hora, apuntando a la copia nueva.

En Windows, `vacho.exe` no se puede reemplazar mientras corre: los pasos 2 y 3 siguen en una ventana nueva de PowerShell en cuanto termina el comando, con registro en `data/logs/update.log`. Si no hay `claude` o `uv`, te dice qué hacer a mano. `--dry-run` muestra los pasos sin cambiar nada. Al final, reinicia Claude Code (o `/reload-plugins`).

**Si Vacho no aparece en Claude Code:** escribe `/mcp`, elige vacho y *Reconnect*. Claude Code espera 30 segundos a cada conector y la primera instalación de las librerías puede tardar más.

**Canales:** `estable` (por defecto) es la rama `estable`: lo que ya corrió con cuentas reales sin errores nuevos. `beta` es `main`, donde se desarrolla en vivo. `vacho update --canal beta   # o --channel beta` (o `estable`) cambia de canal y lo guarda como `VACHO_CANAL` en el `.env` de la raíz. **Volver atrás (0.44.2):** si una versión te da problemas, `vacho update --version 0.43.1` instala esa versión exacta (cada una tiene su etiqueta `v0.43.1` en GitHub; desde la 0.38.0). Es solo esa vez: el siguiente `vacho update` vuelve a lo último de tu canal. `vacho --version`, `/vacho:version` y `data_status` avisan cuando hay una versión nueva en tu canal y qué trae (sale de las líneas de este roadmap).

## Almacén local (raw data)

Vacho puede guardar tu data en un archivo **DuckDB en tu PC** (`data/vacho.duckdb`). Así no le preguntas a la API cada vez: Claude consulta la copia local, que es rápida, guarda historia y sirve aunque una plataforma esté caída. Nada de esto sale de tu máquina.

**Tres capas, como un mini warehouse:**

| Tabla | Qué guarda |
|---|---|
| `raw_rows` | Cada registro tal cual lo devolvió la API (JSON), por día |
| `fact_daily` | Lo mismo en un formato común para todas las plataformas, con la jerarquía completa en cada fila: campaña → ad set / ad group → anuncio |
| `ga4_daily` | Sesiones, usuarios y key events por día × source × medium × campaign |
| `sync_runs` | Historial de cada sync, con errores |

Vistas para leer: `v_campaign_daily`, `v_adset_daily`, `v_ad_daily` y `v_account_daily` (totales por cuenta y día, la base del portal de clientes).

**Niveles que se guardan, por día:**

| Plataforma | campaign | adset | ad |
|---|---|---|---|
| Meta | campaña | ad set | anuncio |
| Google Ads | campaña | ad group y asset group (PMax) | anuncio |

Cada nivel se guarda como lo reporta la plataforma, sin sumarlo desde el nivel de abajo: PMax no tiene anuncios y el reach no se suma. Por eso los totales de campaña siempre cuadran.

**Sincronizar:**

```bash
vacho sync --client cliente_demo
```

- La primera vez trae los últimos 180 días (`VACHO_BACKFILL_DAYS`).
- Después es incremental: vuelve a bajar los últimos 7 días guardados (`VACHO_SYNC_LOOKBACK_DAYS`), porque Meta sigue atribuyendo conversiones hasta 7 días después del clic, y sigue hasta ayer.
- Un rango propio reescribe ese rango: `vacho sync --client cliente_demo --range 2026-11-01..2026-11-30`.
- Sin `--client` sincroniza todos los clientes. Las plataformas sin credenciales se saltan.
- `vacho status` muestra qué fechas tienes por cliente, plataforma y nivel.

Para backfills grandes usa la terminal: desde Claude, un sync de 180 días a nivel anuncio puede tardar más de lo que espera la herramienta.

**Tools del almacén:**

| Tool | Qué hace |
|---|---|
| `sync_data(client, date_range, platforms)` | Baja la data a la base local (lee de las plataformas, escribe solo en tu PC) |
| `data_status(client)` | Cobertura de fechas, filas y últimos syncs |
| `get_stored_performance(date_range, level, platform, client)` | Totales por campaña, ad set o anuncio desde la base local |
| `query_data(sql)` | SQL de solo lectura sobre la base (tendencias, fatiga creativa, día de la semana…) |
| `export_data(table, date_range, client, format)` | CSV para Excel o Parquet para Power BI en `data/exports/` |
| `publish_report(client, days, dry_run, detail)` | Publica los totales diarios y el desglose al portal de clientes (ver abajo) |
| `get_sales(date_range, level, client)` | Las dos formas de vender, cada una con sus números: compra directa (compras, costo por compra, valor, ROAS y los pasos vista → carrito → pago → compra) y venta por mensaje (conversaciones y, con tu CRM u hoja, ventas cerradas). Ver «Dos formas de vender» |
| `get_crm_funnel(date_range, level, client)` | Inversión de Meta + leads, paso intermedio (`booked`) y resultado final (`won`), por campaña, conjunto o anuncio (ver CRM) |
| `get_real_cost(month, client, level, horizon_days)` | Costo real por conjunto para los leads de un mes (cohorte: lo que esas personas hicieron hasta 60 días después: paso intermedio y resultado final del negocio), con el mes anterior y una lectura por conjunto contra el promedio de la cuenta; ingreso y ROAS si la hoja trae MONTO. Sirve para cualquier negocio. Skill: `/vacho:costo-real` |

`query_data` abre la base en modo solo lectura y sin acceso externo: no puede escribir, leer otros archivos ni salir a internet.

**Sync diario automático:**

```bash
vacho schedule install --at 07:00
```

Corre desde tu carpeta de Vacho y sincroniza todos los clientes cada día. En Windows crea la tarea "Vacho sync" en el Programador de tareas: corre a esa hora, despierta la PC si está suspendida (no si está apagada) y además corre 10 minutos después de iniciar sesión, por si se perdió la hora (desde 0.47.2). Free Roam corre una sola vez al día por cliente desde la tarea, y avisa los días del mes en que no corrió. En Mac y Linux agrega una línea de cron. Cada corrida deja una línea en `data/logs/sync.log`, con estados y conteos, nunca credenciales. `vacho schedule show` muestra lo que se instalaría y `vacho schedule remove` lo quita, junto con los relojes de los cambios programados (te dice si quedó alguno pendiente). `vacho update` la vuelve a apuntar a la copia nueva y conserva su hora.

Ojo con Google: mientras la app OAuth esté en modo *Testing*, el refresh token vence a los 7 días y el sync de Google Ads se cae. Publica la app (pásala a producción). Mientras Google no la verifique, al autorizar puede aparecer la pantalla de "app no verificada", que puedes aceptar para tus propias cuentas.

**Power BI:** exporta a Parquet con `vacho export --table ad --format parquet` y abre el archivo con *Obtener datos → Parquet*.

## Dos formas de vender (0.60)

Un anuncio puede vender de dos maneras, y no se miden igual:

| | Compra directa | Venta por mensaje |
|---|---|---|
| Qué pasa | El anuncio lleva a la tienda y la compra se cierra ahí | El anuncio abre un chat y la venta la cierra una persona |
| Ejemplo | Tienda online, cursos en la web, reservas con pago | Servicios, clínicas, inmobiliarias, tiendas que atienden por WhatsApp |
| Se mide en | Compras, costo por compra, valor, ROAS | Conversaciones y, sobre todo, ventas cerradas |
| Dónde está la venta | En la plataforma (Meta, Google) y en los pedidos de la tienda | En tu CRM o en tu hoja de seguimiento |

`get_sales` las muestra lado a lado y **nunca suma una conversación con una compra**. Un mismo negocio puede usar las dos. Pregunta normal: *"¿cómo van mis ventas?"* o *"¿qué me sale mejor, WhatsApp o la web?"*.

**Cómo sabe Vacho cuál es cuál:**
- **Meta:** por lo que optimiza cada conjunto. Si busca compras (o carritos, o pagos iniciados) es compra directa; si busca un formulario en la web, es un lead, aunque Meta llame igual a las dos cosas. Meta manda la misma compra con varios nombres (total, píxel, app): Vacho usa el total una sola vez.
- **Google Ads:** por la categoría de cada conversión. Las de *Compra* van aparte de llamadas y formularios. Una campaña cuenta como tienda si es de Shopping o si al menos la mitad de sus conversiones son compras.

**En el portal:** si una cuenta vende de las dos formas sale en dos líneas, «Meta Ads» y «Meta Ads · web» (lo mismo en Google). Así el gasto de la tienda no encarece cada conversación. Por lo mismo, el costo real (`get_real_cost`) deja fuera las campañas que venden en la web: esas ventas no las registra tu equipo, y dirían «sin ventas» sin ser verdad. Si tu equipo recibe por chat a más personas de esa campaña que compras tuvo, sí cuenta.

**Qué tener listo:** el evento de compra con su monto y moneda. Sin monto hay compras pero no ROAS, y Vacho lo avisa. Lo guardado antes de 0.60 tiene las compras de Meta sin su valor: vuelve a sincronizar esas fechas (`vacho sync --client <cliente> --platform meta --platform google_ads --range 2026-11-01..2026-12-31`).

**Ojo al leer:** Meta y Google se atribuyen cada uno sus compras; si las sumas, cuentas pedidos dos veces. El número real son los pedidos de la tienda. Y el ROAS es venta entre inversión, no ganancia: con 30 % de margen recién empatas cerca de 3,3.

`vacho health` avisa si una tienda que vendía todos los días lleva 2 días sin una compra y la campaña sigue gastando.

## CRM: del anuncio al resultado real (Respond.io + Google Sheet)

Las plataformas cuentan conversaciones; al negocio le importa lo que pasa después: una cita que se cumple, una venta, una matrícula. Vacho cruza tres fuentes en tu PC:

1. **Meta:** inversión por campaña, conjunto y anuncio.
2. **Respond.io:** cada contacto con su origen (campos *Campaña origen*, *Conjunto origen*, *Anuncio origen*, que llena un workflow) y su lifecycle.
3. **Google Sheet de resultados:** fecha, teléfono, el paso intermedio (agendó, cotizó, reservó) y el resultado final (asistió, compró, se matriculó). Desde 0.41 Vacho reconoce encabezados de distintos negocios (Programó/Agendó/Cotizó, Acudió/Asistió/Compró, Sede/Sucursal/Tienda, Monto/Importe).

El cruce entre Respond.io y el Sheet se hace por teléfono, pero **el teléfono nunca se guarda**: Vacho lo normaliza (agrega 51 a celulares peruanos de 9 dígitos) y guarda solo un código (HMAC-SHA256 con una llave que se crea en `data/.crm_key` y no sale de tu PC). Tampoco se guardan nombres, emails ni la columna de observaciones.

**Setup (en `clients/<cliente>.env`):**
- `RESPONDIO_API_TOKEN`: token de la API de Respond.io (Settings → Integrations → Developer API). Ojo: ese token da acceso a todo el workspace; Vacho solo usa la lista de contactos.
- **La hoja de seguimiento de cada empresa (0.60, opcional).** Es la hoja donde el negocio anota lo que pasó después: citas, ventas, matrículas. Cada cliente señala la suya. Lo más fácil: dile a Claude *"esta es la hoja de seguimiento de <cliente>"* y pega el link (o pégalo en `vacho conectar`). Vacho mira las pestañas, te muestra en palabras simples qué entendió (cuál tiene los registros, cuál el resultado final, qué columna es cada cosa) y guarda solo con tu «sí». No escribe nada en la hoja. Si el cliente no tiene hoja, todo lo demás funciona igual.
  - Acepta el registro y el resultado en pestañas distintas (p. ej. «Citas» y «Asistencias»).
  - Une a la persona por el ID de contacto del CRM y, si no está, por teléfono: una fila sin teléfono ya no se pierde.
  - Un negocio puede tener hasta 5 hojas: al cambiar de hoja, la anterior queda para su historia.
  - Si la hoja deja de llenarse mucho más de lo normal para ese negocio, `vacho health` lo avisa (o te recuerda que el equipo ya usa otra).
- `CRM_SHEET_ID`: el id largo de la URL del Sheet, o el link completo. Desde 0.13.2 Vacho lo lee con tu login de `vacho google-auth` (permiso de solo lectura de Sheets): ese usuario de Google tiene que poder **ver** el Sheet. Los logins anteriores a 0.13.2 no incluyen Sheets: vuelve a correr `vacho google-auth`. Para usar una cuenta de servicio, pon su JSON en `CRM_SHEET_CREDENTIALS_FILE`.
- Si los encabezados del Sheet son distintos, ajusta `CRM_SHEET_COL_*` (ver la plantilla). Vacho busca la fila de encabezados en las primeras 15 filas e ignora tildes, mayúsculas y saltos de línea.

**Uso:**

```bash
vacho sync --client cliente_demo --platform meta --platform crm
```

Luego, desde Claude: *"¿qué anuncios traen resultados reales?"* → `get_crm_funnel(level="ad")`. Devuelve por origen: inversión, leads, filas de la hoja (`entries`), `booked`, `won`, costo por lead, por paso intermedio y por resultado final, más la calidad de los datos: % de leads sin origen, % de filas que no aparecen en Respond.io, % de resultado final sin llenar, y nombres con gasto que no cruzan con el CRM (anuncios renombrados).

**Costo real por conjunto, cada mes (0.41).** `get_real_cost(month="2026-11")` (skill `/vacho:costo-real`) toma los leads que escribieron ese mes y cuenta lo que **esas mismas personas** hicieron hasta 60 días después, una vez por persona: el paso intermedio (`booked`: agendó, visitó, cotizó) y el resultado final que cuenta el negocio (`won`: asistió, compró, se matriculó). Lo compara con la inversión del mes de cada conjunto, así un mes se compara con otro sin mezclar resultados de leads viejos. Vale para cualquier negocio: ponle sus palabras con `CRM_STAGE_NAMES=Agendó|Asistió` (o `Visitó|Compró`, `Se inscribió|Se matriculó`) en el perfil del cliente; sin eso dice "Agendó" y "Concretó". Cada conjunto sale con una lectura contra el promedio de la cuenta: `better` (20% o más barato), `in_line`, `costlier` (25% o más caro), `no_wins` (gastó lo de 2 resultados promedio sin traer ninguno) y `small_sample` (menos de 3). Es una lectura, no una orden: Vacho propone y tú decides. Mientras no pasen los 60 días, sale `maturing`. Si la hoja tiene las columnas **TIPO** y **MONTO**, suma el ingreso de las filas que no son "no asistió/no compró" y da ROAS por conjunto.

**Sin hoja: resultados por etapa del CRM (0.43).** Si el equipo mueve las etapas en Respond.io (a mano o con un atajo de la bandeja), pon en el perfil del cliente qué etapas cuentan: `CRM_BOOKED_STAGES=Agendado,No asistió` (paso intermedio) y `CRM_WON_STAGES=Asistió,Compró,Cliente activo` (resultado final; también cuenta como paso intermedio). Separadas por comas; mayúsculas y tildes no importan. Si también hay hoja, la hoja manda para los contactos que aparecen en ella y las etapas completan el resto. Ojo: Respond.io solo guarda la etapa actual, no cuándo cambió, así que esos contactos cuentan una vez, en la fecha en que escribieron, y el horizonte de 60 días no se les aplica. `outcome_source` dice si el número salió de la hoja (`sheet`), de las etapas (`stages`) o de las dos (`sheet+stages`).

**Decisiones:**
- El Sheet se relee completo en cada sync: el resultado final se llena días después. Respond.io es incremental de lunes a sábado (lee hasta 30 días antes del último sync bueno, si la API lista lo más nuevo primero) y completo los domingos.
- Respond.io y el Sheet se sincronizan siempre juntos, para que ambos usen la misma llave del código.
- El cruce con la inversión es por **nombre** (sin tildes ni mayúsculas), porque el CRM guarda nombres. Si renombras un anuncio en Meta, el cruce se rompe para ese anuncio; lo ideal es que el workflow guarde también el ID del anuncio.
- En `get_crm_funnel`, leads se cuentan por fecha de creación del contacto y filas por la fecha del Sheet: no es un cohorte (`get_real_cost` sí lo es).
- Desde 0.42, `vacho publish` manda al portal el costo real de los 3 últimos meses completos (solo agregados: inversión, leads, los dos pasos, ingreso y la lectura de cada conjunto) con las palabras de `CRM_STAGE_NAMES`.

### Tiempos de respuesta por agente (0.17)

`vacho atencion --client <cliente> --from 2026-12-01 [--to 2026-12-10]` lee en Respond.io (solo lectura) las conversaciones de los contactos creados en el rango y mide:

- **Derivación:** desde el mensaje de la IA que pasa el caso (`CRM_HANDOFF_TEXT`, por defecto "en breve le brindamos") hasta el primer mensaje de una persona.
- **Respuesta:** cuando el contacto vuelve a escribir después de que una persona ya respondió, hasta la siguiente respuesta de una persona. Si antes contesta la IA o un flujo, no cuenta.

Saca mediana, % en 15 minutos o menos y % sobre 1 h y 3 h por agente, por turno (madrugada 00–07, mañana 07–13, tarde 13–19, noche 19–24) y por día de la semana. También muestra quién atiende cada turno, las esperas sin respuesta (más de 24 h, por agente asignado hoy) y las 15 más largas con su ID de contacto, para abrirlas en Respond.io. El reporte queda en `reports/atencion/` y solo tiene tiempos, IDs y nombres de agentes. El texto de los mensajes se lee en memoria para encontrar la frase de derivación y nunca se guarda. Hace una llamada por conversación: unas 2 mil conversaciones tardan del orden de 10 a 20 minutos.

**Datos sensibles (desde 0.17.2).** Las conversaciones son datos personales y a veces sensibles (por ejemplo, de salud). Vacho no lee ninguna sin una autorización **por escrito** de alguien con autoridad en el negocio del cliente (dueño o gerente), con alcance y fecha de fin. Con esa autorización firmada, agrégala al perfil del cliente:

```
SENSITIVE_DATA_AUTH=Nombre de quien autoriza|2027-01-31
```

Sin esa línea, mal escrita o vencida, `vacho atencion` se detiene antes de leer nada. Con ella, cada vez muestra un aviso con quién autorizó y hasta cuándo, y el mismo aviso queda al inicio del reporte. Desde 14 días antes del vencimiento, recuerda pedir la renovación. Cualquier herramienta futura que lea conversaciones (por ejemplo, la bandeja de una página de Facebook o Instagram) pasa por el mismo control.

**Tablero semanal para el portal (0.33).** `vacho atencion --client <cliente> --semanal` calcula por semana (lunes a domingo, según la fecha de creación del contacto) cinco números del equipo: contactos, % que responde al primer mensaje automático, derivaciones (mediana y % sobre 1 h), silencios de 24 h con seguimiento (un mensaje nuestro 12 h o más después del silencio) y esperas sin respuesta. Solo guarda esos agregados: nada por agente, ni IDs de contacto, ni texto. Con `SENSITIVE_DATA_AUTH` vigente corre solo después de cada `vacho sync` y solo lee las semanas que faltan (la primera vez, 4; la semana más reciente se refresca cada 3 días y queda cerrada a los 8 días de su domingo). El publish lo manda al portal. Ojo: un silencio también puede ser una conversación que terminó bien (cita agendada), así que el % con seguimiento se lee como tendencia, no como nota.

Desde 0.33.1, un «silencio» es un contacto (no una pausa) que dejó de contestar 24 h y **no agendó** según la hoja de agendados; «seguimiento» es el % de esos a los que el equipo volvió a escribir 12 h o más después. La primera corrida tras actualizar recalcula las semanas guardadas (tarda como la primera vez, pero lee de a 4 conversaciones a la vez).

Desde 0.35, el tablero suma **recontactados** (contactos a los que les volvimos a escribir 2 h o más después de nuestro último mensaje, sin que el contacto escribiera entre medio: el «¿sigues ahí?» de una asesora o del bot) y **reactivados** (% de esos que volvió a contestar). Sirve para medir el recontacto del mismo día. Marca el inicio del test con `CRM_MARKERS=2026-12-14=Recontacto mismo día` en el perfil del cliente para verlo en el portal. La primera corrida tras actualizar recalcula las semanas guardadas una vez.

## Portal de clientes (publicar)

El almacén vive en tu PC. Para que tu cliente (o tu socio) vea un dashboard en la web sin tener Vacho, publicas un **resumen diario** al portal de crowbar.pe, que se abre con login de Google.

**Qué sale de tu PC:** por cada cuenta de Meta y Google Ads, la inversión, impresiones, clics y resultados de cada día; por cada propiedad de GA4, los key events de cada día. Con el desglose (por defecto hasta anuncio) también salen esos cuatro números por campaña, conjunto/grupo y anuncio, con sus nombres e IDs, solo en los días con actividad, para que el cliente pueda entrar en el portal. Nunca salen tokens, IDs de cuenta, raw data ni datos del CRM. `--detail none` manda solo totales; `--detail campaign` o `adset` cortan antes. El dry-run muestra cuántas entidades y filas van y el tamaño (`payload_kb`).

**Setup (una vez):**
1. El admin del portal te da de alta y genera tu **llave de publicación** (empieza con `vch_`; se muestra una sola vez).
2. Pégala en el `.env` de tu carpeta de Vacho: `VACHO_PUBLISH_KEY=vch_...`. Solo ahí: no en `clients/*.env`, ni en un chat, Drive o git.
3. Opcional, en cada `clients/<cliente>.env`: `VACHO_CLIENT_NAME=Nombre que se ve en el portal`.

**Publicar:**

```bash
vacho publish --client cliente_demo --dry-run
```

```bash
vacho publish --client cliente_demo
```

- `--dry-run` muestra qué se mandaría (totales por cuenta) sin enviar nada.
- Por defecto manda 180 días (`--days`, máximo 400), terminando en el último día guardado.
- `VACHO_PUBLISH_START=AAAA-MM-DD` en `clients/<cliente>.env` corta el inicio en todo publish, a mano o programado. Úsalo cuando los datos viejos se midieron distinto (p. ej. otra conversión principal) y mostrarlos daría un CPL falso.
- **Un cliente que no va al portal (0.60.1):** `vacho publish --client cliente_demo --off`. Se queda solo en tu PC: ni la tarea diaria ni un publish a mano lo mandan, y sigue sincronizando igual. Córrelo apenas creas el perfil, antes de la próxima tarea diaria. `--on` lo deshace. Lo que ya se había mandado sigue en el portal hasta que borres ese espacio.
- Cada cliente es un espacio en el portal (su id es el nombre del perfil). Republicar lo reemplaza y mantiene con quién está compartido.
- Si una cuenta reporta en otra moneda, se deja fuera y aparece en `skipped`: el portal no mezcla monedas.
- Desde Claude: `publish_report(client, days, dry_run, detail)`, que por defecto es dry-run y con desglose hasta anuncio.
- Además (0.14) van tres bloques agregados, sin datos personales: key events de GA4 por evento (todo y pagado), las alertas de salud que le sirven al cliente (no las de sync) y el embudo del CRM (contactos por etapa y nuevos por día, con o sin origen de anuncio). Opcional en `clients/<cliente>.env`: `GA4_EVENT_LABELS=generate_lead=Formulario,click_whatsapp=WhatsApp` y `CRM_FUNNEL=Contactado,Calificado,Agendado` (etapas en orden; sin esto se ordenan por cantidad).
- Tasa por etapa (0.16): con `CRM_FUNNEL`, el portal calcula qué % de los contactos pasa de cada etapa a la siguiente, marca el cuello de botella y dibuja su evolución por semana de creación. Para ver el antes y el después de un cambio de atención, anota el día en `CRM_MARKERS=2026-12-15=Capacitación asesoras,2027-01-05=Seguimiento 24/72 h` (fecha=etiqueta, máx. 10, solo las que caen en el rango publicado; una fecha mal escrita sale en `skipped`). Las semanas más recientes salen como "en maduración": a esos contactos les falta tiempo para avanzar, no compares con ellas.

**Automático:** con la llave en `.env`, `vacho schedule install` deja la tarea diaria como `vacho sync --publish`: cada cliente se sincroniza y luego se publica. Si el publish falla, el sync queda guardado igual y el error sale en `data/logs/sync.log`. Si ya tenías el sync programado, vuelve a correr `install` después de poner la llave.

**Errores comunes:** 401 = llave revocada o mal copiada (pide una nueva); 503 = el portal aún no tiene su almacenamiento listo.

---

## Fase 2: escrituras con guardrails (Meta)

Vienen **apagadas**. Para activarlas:

1. En `.env` (el global), pon `VACHO_ENABLE_WRITES=true`. Un perfil de cliente no puede activarlas.
2. En el perfil del cliente, agrega `META_WRITE_ACCESS_TOKEN`: un token **distinto** del de lectura, de otro system user con `ads_management`. Desde la 0.60.1 se pega en `vacho conectar` → *Cambios desde Vacho*: Vacho lo prueba y lo guarda.
3. Reinicia Claude. Solo entonces aparecen estas tools:

| Tool | Acciones |
|---|---|
| `meta_set_status(entity_type, entity_id, status, reason, client, dry_run, confirm)` | `ACTIVE` / `PAUSED` en una campaña, ad set o anuncio |
| `meta_set_daily_budget(entity_type, entity_id, new_daily_budget, reason, client, dry_run, confirm)` | Presupuesto diario de una campaña (CBO) o un ad set (ABO). Con `override_limit` pasa el +20% una sola vez, después de mostrarte el riesgo |
| `meta_ramp_budget(entity_type, entity_id, target_daily_budget, …)` (0.61) | Sube de a pasos hasta una meta: 55 → 66 → 79 → 95 → 100, uno por día con la tarea diaria, sin chat abierto |
| `meta_set_schedule(adset_id, end, start, …)` (0.61) | Cambia las fechas de un ad set que ya existe. Meta aplica el fin por su cuenta, aunque tu PC esté apagada |
| `meta_schedule_status(entity_type, entity_ids, status, at, back_at, …)` (0.61) | Prende o pausa a una hora, y si quieres lo revierte después (un feriado) |
| `meta_agenda(client, cancel)` (0.61) | Lo que está pendiente, lo que ya se hizo y cómo cancelarlo. Terminal: `vacho agenda` y `vacho agenda --cancelar ID` |

**Guardrails:**

| Regla | Cómo se aplica |
|---|---|
| Dry-run por defecto | `dry_run=True` muestra el antes y el después sin tocar nada |
| Confirmación explícita | Para ejecutar se necesita `dry_run=False` **y** `confirm=True` **y** un `reason` |
| Subir: +20% por día | Se compara contra el presupuesto **al inicio del día**, sacado del changelog. Dos subidas de +20% el mismo día no pasan. Se configura con `VACHO_MAX_BUDGET_CHANGE_PCT`. |
| Bajar: sin límite (0.61) | Una baja se aplica entera al momento. Volver a subir sí cuenta contra el límite del día. |
| Pasar el +20% (0.61) | Solo con tu «sí» a ese monto exacto. Antes ves el riesgo: medio hasta +50%, alto desde ahí (pide un segundo «sí»). Nunca pasa el plan aprobado del mes, y ningún proceso automático puede usarlo. Queda en el changelog como tal. |
| Activo pero vencido (0.61) | Un ad set prendido con la fecha de fin pasada no gasta. Vacho lo avisa al tocarlo y en el parte diario, y ofrece cambiar la fecha. |
| Cambios con fecha (0.61) | La subida por pasos se detiene sola si alguien cambió ese presupuesto a mano, si un paso rompería el plan, si el mes nuevo no tiene plan guardado o si el conjunto lleva 3 días apagado. Si no puede leer el gasto para comparar con el plan, ese día no sube. Prender y pausar a una hora necesita la PC encendida cerca de esa hora: una pausa atrasada se recupera y se reintenta hasta que Meta la acepte; prender con más de 12 horas de atraso no se hace y te avisa. |
| Feriados (0.61) | La vuelta solo prende lo que Vacho pausó: lo que ya estaba apagado se queda apagado. Si cancelas la pausa, se cancela también su vuelta. Una pausa programada siempre corre, la haya prendido quien la haya prendido. Si dos pausas se cruzan, se queda apagado hasta que termine la última. Si la PC estuvo apagada y tocaban varios cambios, hace uno solo, el que queda al final. |
| Proyección del mes (0.61) | Gastado + todo lo demás que está prendido, cada cosa hasta su propia fecha de fin (también presupuestos totales y campañas con presupuesto compartido) + este cambio. Mover fechas también se compara con el plan, sea cual sea el tipo de presupuesto. |
| Nada de borrar | El cliente de escritura solo acepta los campos `status`, `daily_budget` y las fechas de inicio y fin, y `status` solo puede ser `ACTIVE` o `PAUSED`. No existe un método DELETE. |
| Cuenta correcta | Si la entidad no pertenece a la cuenta publicitaria del cliente, se bloquea |
| Moneda | Se lee la moneda de la cuenta. COP, CLP, PYG y similares no usan centavos, y Vacho lo tiene en cuenta. |
| Verificación | Después de escribir, se vuelve a leer la entidad y se reporta el valor real |
| Changelog | `changelog/vacho_changes.csv`, con timestamp, client, entidad, before, after, reason, status y error. Incluye también los intentos fallidos. Si lo tienes abierto en Excel, la línea espera en `vacho_changes.pendiente.csv` y pasa a su lugar en el siguiente cambio. |

Si se pierde la respuesta de una escritura, Vacho **no la repite a ciegas**: relee el objeto y, si el cambio ya está, lo da por hecho (0.61). Si tampoco puede leerlo, lo anota como `unknown` en el changelog y cuenta para el límite del día. Solo se reintenta cuando hay throttling, ya que en ese caso Meta garantiza que no se aplicó. Los cambios con fecha (0.61) sí se vuelven a intentar, pero antes releen el objeto: si el cambio ya estaba hecho, no lo repiten.

### Google Ads: solo keywords (0.9)

Sirve para aplicar lo que encuentra `audit_google_ads`: agregar términos que convierten como keywords, sumar negativas y pausar keywords que gastan sin convertir.

1. En el `.env` raíz: `VACHO_ENABLE_WRITES=true`.
2. En `clients/<cliente>.env`: `GOOGLE_ADS_ENABLE_WRITES=true`. Esta línea se ignora en el `.env` raíz, así que cada cliente se activa por separado.
3. Reinicia Claude Code.

| Tool | Qué hace |
|---|---|
| `google_ads_add_keywords` | Agrega 1–20 keywords (o negativas) a un grupo de anuncios de Search |
| `google_ads_add_campaign_negatives` | Agrega negativas a nivel de campaña (Search) |
| `google_ads_set_keyword_status` | Pausa o reactiva una keyword (`ENABLED` / `PAUSED`) |

| Guardrail | Cómo funciona |
|---|---|
| Alcance | Solo dos llamadas existen: `mutate_ad_group_criteria` y `mutate_campaign_criteria`. No hay código para presupuestos, pujas, configuración de campaña ni para borrar; los textos de anuncios van aparte (abajo, 0.47). |
| Dry-run real | Por defecto se manda con `validate_only`: Google revisa formato y políticas y no cambia nada. |
| Confirmación | Ejecutar pide `dry_run=False`, `confirm=True` y un `reason`. |
| Objetivo | Se lee antes: el grupo o la campaña deben ser de la cuenta del cliente, de Search y no estar eliminados. |
| Duplicados | Lo que ya existe con el mismo texto y concordancia se salta. |
| Límite | Máximo 20 por llamada y `GOOGLE_ADS_MAX_DAILY_WRITES` (50) por cliente al día, contados del changelog. |
| Changelog | Cada cambio, hecho o fallido, va a `changelog/vacho_changes.csv`. Al pausar se vuelve a leer el estado. |

### Google Ads: títulos y descripciones de Search (0.47)

Con el mismo permiso de escritura de arriba (`GOOGLE_ADS_ENABLE_WRITES=true` en el perfil del cliente). Atajo: `/vacho:titulos`.

| Tool | Qué hace |
|---|---|
| `google_ads_ad_texts` | Solo lectura. Cada anuncio de búsqueda adaptable (RSA) con sus títulos y descripciones, la calificación de Google de cada texto (Mejor, Bueno, Bajo, Aprendiendo), pines, aprobación, fuerza del anuncio, números de 30 días y qué conviene cambiar, incluidas las keywords con más impresiones del grupo que ningún título usa y las de relevancia del anuncio baja. No necesita el permiso de escritura. |
| `google_ads_update_ad_texts` | Cambia los títulos y/o descripciones de un anuncio existente, en el mismo anuncio (conserva su historia). Se manda la lista completa que tendrá. |

| Guardrail | Cómo funciona |
|---|---|
| Alcance | Una sola llamada más: `mutate_ads` (actualizar). No crea, pausa ni borra anuncios. |
| Dry-run real | `validate_only`: Google revisa largos y políticas de anuncios sin cambiar nada. |
| Textos | 3–15 títulos de hasta 30 caracteres, 2–4 descripciones de hasta 90, sin repetidos (ignora tildes, mayúsculas y signos), pines solo en posiciones válidas. Un texto que se queda conserva su pin salvo que se mande otro. |
| Pasos chicos | Máximo 5 títulos y 2 descripciones cambian por llamada. |
| Lo que funciona | Los textos que Google califica «Mejor» o «Bueno» no se quitan salvo `replace_good=True`. |
| Deshacer | El changelog guarda los textos anteriores y la respuesta trae `undo`; después de ejecutar se vuelve a leer el anuncio (`verified_after`). |

La API no califica borradores: la fuerza se calcula después de guardar. La fuerza del anuncio es una guía de variedad de Google, no un resultado: el cambio se juzga en 2–3 semanas por CTR, conversiones y el resultado del negocio.

**API primero.** Las instrucciones de Vacho le piden a Claude no controlar el navegador ni la pantalla cuando una herramienta de Vacho puede hacer lo mismo: por la API intercambia texto, gasta una fracción de los créditos y pasa por las protecciones (dry run, motivo, changelog, deshacer). Si no hay herramienta, Claude lo dice, avisa que controlar el navegador gasta muchos créditos (en planes Free y Pro se acaban rápido) y pregunta antes de empezar; nunca cambia una cuenta publicitaria en vivo desde el navegador sin aprobación de cada cambio.

### Free Roam ***** EXPERIMENTAL, puede cometer errores ***** (0.10)

Una vez al día, después del sync programado, maneja solo los presupuestos y las keywords de Google Ads del cliente **dentro del plan de medios del mes**, y deja un reporte con cada cambio y su motivo.

1. Activa las escrituras de Google Ads (arriba) y agrega `FREE_ROAM_ENABLED=true` en `clients/<cliente>.env`.
2. Carga el plan del mes con `/vacho:free-roam`: por línea, plataforma, tipo de campaña, tope mensual y CPL objetivo (un número o `since_launch`, el promedio desde que se prendió). Se guarda en `plans/<cliente>.json`.
3. Revisa la vista previa (`vacho freeroam google-ads --client <cliente>`; sin plataforma, todas las del plan): Google valida cada cambio y no cambia nada. El reporte dice arriba qué corrió, p. ej. «Free Roam · Google Ads».
4. `vacho schedule install` deja la tarea diaria con `--freeroam`.

| Regla | Cómo funciona |
|---|---|
| Plan = techo | Presupuesto diario ≤ (saldo del plan) / (días que quedan); la mitad en los dos últimos días, porque Google puede gastar hasta 2× el diario. Plan agotado → pausa la campaña; la reactiva solo si la pausó Free Roam y hay plan nuevo. |
| Plan del portal (0.21) | El plan de medios del mes por plataforma se define en el portal (lo editan el administrador y los analistas; los lectores solo lo ven). Free Roam lo lee en cada corrida con tu `VACHO_PUBLISH_KEY` (solo lectura, solo tus espacios) y lo usa como segundo techo: manda la cifra más baja entre el portal y sus líneas; si el portal tiene menos, ajusta las líneas hacia abajo y lo dice; nunca sube por el portal. Sin portal a mano usa la última copia (`plans/<cliente>.portal.json`). `get_media_plan` muestra los dos. |
| Modo | Cada línea del plan elige `deliver` (gastar el plan, por defecto) o `efficiency` (mejor CPL: sube solo con CPL ≤ objetivo y pérdida por presupuesto ≥ 10%, baja con CPL > 1,3 × objetivo; puede no gastar todo el plan y lo avisa, apuntando a la auditoría). |
| Gastar el plan (`deliver`) | Las dos reglas del analista: nunca pasarse y gastar lo aprobado (la eficiencia se discute en planning). El presupuesto sube hacia el ritmo del plan, hasta +20% al día contra el presupuesto al inicio del día. El CPL no recorta gasto: solo frena una subida si algo parece roto (CPL > 2 × objetivo con 5+ conversiones, o 7 días sin conversiones). |
| Proyección | El reporte proyecta el mes al ritmo de los últimos 7 días. Si queda bajo el plan y el presupuesto no es el límite, dice qué explorar (ranking, cobertura, líneas nuevas). |
| Keywords (Search, 30 días) | Negativa exacta si el término gastó ≥ 1,5 × CPL sin convertir; keyword exacta si un término tuvo 2+ conversiones; pausa keywords con gasto ≥ 2 × CPL y 0 conversiones, sin dejar un grupo con menos de 2. Pocas por día. |
| Frenos | 7 días sin conversiones con gasto: no sube nada (posible tracking roto). Presupuestos compartidos, otra moneda o campañas en dos líneas: pregunta, no actúa. |
| Contexto | El plan lleva `context`: `about` (qué vende), `protect` (términos que nunca niega ni pausa) `block` (términos que nunca agrega) y `negative_words` (palabras que niega por intención como negativa de frase en la campaña, aunque hayan gastado poco; solo si una búsqueda con esa palabra apareció en 30 días y nunca si esas búsquedas convirtieron o trajeron contactos en GA4). Sin tildes ni mayúsculas que importen. |
| Negativas sugeridas | El reporte lista hasta 8 palabras repetidas en búsquedas con gasto y sin resultados ("Palabras negativas sugeridas"). Nunca se aplican solas: si no son tu público, súmalas a `negative_words`. |
| Contactos de GA4 (0.13) | `context.contact_events`, ej. `{"whatsapp_click": 0.3}`: eventos clave de GA4 que Google Ads no cuenta, con su peso. Free Roam los lee de GA4 por campaña, keyword y término (necesita GA4 vinculado con Ads). Solo **protegen**: un término o keyword con contactos no se niega ni se pausa (sale como `kept_by_ga4`). El reporte muestra costo por conversión, por contacto ponderado y el piso (todo clic = contacto). Nunca suben presupuestos ni agregan keywords: un clic no es un paciente. No pongas el evento que Ads ya importa. |
| Alertas de salud (0.13) | Una alerta alta de Google Ads o GA4 (ver abajo) frena las subidas de presupuesto del día. |
| Nunca | Borrar, pujas, estrategias de puja, anuncios, campañas fuera del plan. |
| Reporte | `reports/freeroam/<cliente>/<fecha>_<modo>.md` y `.json`, más el changelog. Tool `free_roam_report`. |

Meta: el plan ya acepta líneas de Meta, pero todavía no corren.

Los ids salen de la auditoría: los términos traen `campaign_id` y `ad_group_id`, y las keywords, `criterion_id`.

---

## Niveles: principiante, intermedio, avanzado (0.57)

En primeros pasos Vacho pregunta una vez cuánta experiencia tienes con Meta y Google Ads, y habla según eso. Lo guarda en el `.env` de la carpeta de Vacho (`VACHO_NIVEL`) tras tu «sí» (tool `vacho_level`), y lo cambias cuando quieras («pásame a avanzado»).

| Nivel | Cómo habla |
|---|---|
| Principiante | Antes de cada paso, para qué sirve; la recomendación con su porqué en palabras simples; cada métrica explicada la primera vez. El parte por correo suma «Cómo leerlo» con lo que significa cada término que aparece ese día. |
| Intermedio | La recomendación con una línea de porqué. El parte como siempre. (Si no eligió nivel, habla así.) |
| Avanzado | Solo recomendaciones concisas, en viñetas; explica si se lo pides. El parte trae solo «Ojo hoy» y «Oportunidades». |

El nivel cambia cuánto explica, nunca la seguridad: el ensayo (dry run), tu «sí» y los avisos de riesgo siguen en todos los niveles (en avanzado, en una línea). Con 15 cambios hechos con Vacho (los del changelog), te propone subir de nivel una vez.

## Ficha de contexto del cliente (0.44)

Guía con ejemplos: [docs/CONTEXTO.md](CONTEXTO.md). Los datos de anuncios y del CRM dicen qué pasó, no cómo responde el negocio. Sin eso, Claude rellena el hueco con consejos genéricos ("manda un primer mensaje amable") aunque ya exista un bot o un agente de IA con sus propias reglas. La ficha lo evita.

- Vive solo en tu PC: `clients/<cliente>.contexto.md`, en Markdown, junto al perfil del cliente. No es un perfil: `list_clients` la ignora.
- Secciones: qué vende y a quién, cómo llega el cliente, quién responde primero (persona, bot o agente de IA), reglas de la conversación, flujos que ya existen, qué cuenta como resultado, restricciones y notas. Las líneas que empiezan con `>` son ayudas y no cuentan como contenido.
- Se llena con `/vacho:contexto` (unas preguntas y Claude guarda con tu "sí") o a mano: `vacho contexto --crear` deja la plantilla. `vacho contexto` muestra qué falta.
- `save_client_context` cambia solo las secciones que le pasas y deja la versión anterior como `.bak`. Rechaza textos que parecen credenciales. No pongas datos personales de clientes finales.
- Las skills de lanzar el mes, informe comercial y costo real llaman a `get_client_context` antes de recomendar mensajes, flujos o atención: dicen qué sabe la ficha y qué no, y preguntan si falta quién responde, sus reglas o los flujos.

## Guía de objetivos y laboratorio (0.45)

Guía completa: [docs/OBJETIVOS.md](OBJETIVOS.md). `meta_objectives_guide` (atajo `/vacho:objetivos`, terminal `vacho objetivos`) da los 6 objetivos de Meta con sus destinos y optimizaciones, qué necesita cada uno, el KPI de éxito, el de diagnóstico y lo que tiene que confirmar el negocio, y recomienda una combinación para la meta del cliente leyendo su ficha de contexto.

Cada combinación dice si Meta la aceptó: el laboratorio (`meta_lab_run` / `meta_lab_archive`, terminal `vacho lab`) las prueba en una cuenta publicitaria de prueba marcada `META_LAB_ENABLED=true` en su propio perfil, que nunca gastó y no tiene medio de pago (se revisa en cada corrida). Todo en pausa, sin anuncios; por defecto Meta solo valida los conjuntos y no crea ninguno. Resultados en `data/lab/<cliente>.json`. Desde 0.50, la **prueba en vivo** (`vacho lab --en-vivo`, tools `meta_lab_live` / `meta_lab_live_status`) publica 4 anuncios reales por 24 h bajo el límite de gasto de la cuenta para confirmar revisión, entrega y resultados; guardas y pasos en docs/OBJETIVOS.md. Desde 0.51, el **laboratorio de Google** (`vacho lab --client lab_google`, tools `google_lab_run` / `google_lab_prepare` / `google_lab_archive`) hace lo mismo con tipo de campaña × estrategia de puja en una cuenta de prueba de Google (Google tiene que decir `test_account` en cada corrida). Desde 0.52, `vacho objetivos --google` (tool `google_objectives_guide`) es la guía de Google por objetivo del negocio, y `vacho objetivos --plan` (tool `objectives_plan_match`, paso «Armar el mes» de `/vacho:empezar`) junta el plan del mes, la ficha del cliente y las dos guías en una propuesta por plataforma. Desde 0.53, el plan del mes se puede guardar en tu PC si no usas el portal (tool `save_month_plan`) y la propuesta que apruebes queda guardada para el mes (tool `save_month_proposal`); `/vacho:empezar` los muestra como pasos «Plan del mes» y «Armar el mes».

Desde 0.46 la guía trae de fábrica la **matriz de Vacho**: lo que Meta respondió en la cuenta de prueba de Vacho (sin ids ni datos de clientes). `vacho lab --matriz` muestra qué cambió en tu laboratorio respecto a esa matriz.

## Lanzar el mes en Meta desde el tracker (0.22)

El equipo y el cliente ya trabajan en un Google Sheet de piezas (el "tracker"): una fila por pieza con la campaña del mes ("AON DICIEMBRE"), el nombre del asset tal como se verá en Meta, el link de Drive, hasta 5 textos principales, la fecha de fin, el status y el preview. Vacho lo lee y lanza el mes.

| Paso | Qué hace |
|---|---|
| Revisar | `read_tracker` / skill `lanzar-mes`: copy vacío o repetido, link de Drive que falta, copy sensible en salud (preguntas por la condición de la persona, antes/después, promesas), fecha de fin fuera del mes y anuncios que ya existen en Meta. Claude propone correcciones; con tu sí las escribe en la columna "Notas Vacho". Nunca cambia las columnas del equipo. |
| Pestaña de revisión (0.23) | `tracker_review_month`: Claude corrige los textos a partir de los del equipo (erratas, repetidos, salud en tercera persona) y propone títulos. Vacho copia las filas del mes a una pestaña nueva, "Diciembre 2026 · Vacho", con todo en "Inactivo", el texto original del equipo y el porqué de cada cambio. La pestaña del equipo solo se lee. Se lanza desde ahí con `tab` ("lanza diciembre desde la pestaña de Vacho"). |
| Permisos (0.61) | `launch_access` / `vacho lanzar --permisos`: antes de subir nada, dice si Vacho puede crear anuncios para ese cliente: interruptores del perfil, estado de la cuenta, acceso del usuario de sistema a la página, Instagram y un anuncio de prueba que Meta solo revisa (ahí se ve si la app sigue en modo desarrollo). Cada problema viene con su link y los pasos. También corre solo en el ensayo del mes. |
| Reglas de textos (0.61) | `launch_rules`: «si dice 40% tiene que decir marcas seleccionadas», «nunca digas X» y un solo título por anuncio, sin repetir en el mes ni en los anuncios recientes (para equipos que reconocen el anuncio por su título). Se guardan con tu «sí» en `copy_rules/<cliente>.json` y bloquean solas cualquier anuncio que no cumpla. Con el ad set del mes pasado lee también su estilo y avisa si a un texto nuevo le falta algo que siempre iba: lugar, lista de puntos, hasta cuándo vale, llamado a la acción o condiciones. |
| Ensayo con Meta (0.61) | `launch_meta_month(rehearse=true)` / `vacho lanzar --ensayo`: Meta revisa el ad set y cada creativo por el mismo camino que los crea, sin crear nada, y dice qué pieza falla y por qué. Las piezas que aún no están en la biblioteca de medios no se pueden revisar del todo: te dice cuáles. |
| Brief (0.24) | `launch_brief`: antes de lanzar, Vacho arma el brief prellenado (conjunto a copiar con ABO/CBO, objetivo y presupuesto; plan de Meta del portal vs gastado y cuánto cabe por día; identidades; número de conversión; fechas) y pregunta solo lo que cambia. `launch_brief_save` lo guarda en `launch/<cliente>/<mes>.brief.json` y lo contrasta con el plan: si el mes pasa el plan de Meta en más de 5% pide una razón. El lanzamiento lo sigue: conjunto, nombre, presupuesto diario de la copia, fecha de fin e identidad por fila. Campaña nueva desde cero: desde la propuesta del mes (0.54, fila «Estructura»). |
| Estructura (0.54) | `launch_meta_structure` / `vacho lanzar --estructura`: si aprobaste «armar el mes», compara la línea de Meta de la propuesta (objetivo × destino × optimización) con el conjunto del mes pasado. Si coinciden, se copia como siempre. Si no, arma **campaña y conjunto nuevos** con la combinación aprobada: segmentación copiada del conjunto anterior (o el país, si no hay), el presupuesto de la línea repartido en los días que quedan, presupuesto en el conjunto (ABO). En el ensayo Meta valida la campaña y el conjunto (`validate_only`) sin crear nada; con tu «sí» los crea en pausa y quedan como el conjunto del mes, así los anuncios van ahí con el botón de su destino (WhatsApp, o la web con `META_LAUNCH_LINK`). Varias líneas de Meta: una por vez (`--linea`), con la columna «Línea» en el tracker. **Cliente con historial** (hay conjunto del mes pasado): copia su audiencia. **Cliente de cero**: la audiencia sale de tus palabras (`audience` / tool `meta_audience_preview`: lugares e intereses buscados en Meta, edades, género y tamaño estimado), y la confirmas antes de crear. Con historial, te muestra la audiencia que encontró y pregunta si sigue esa. Advantage+ audiencia prendido o apagado, a tu elección (o fijo por cliente con `META_ADVANTAGE_AUDIENCE`). |
| Tracker local (0.54) | Sin Google Sheet: `trackers/<cliente>.csv` (o `TRACKER_FILE`), mismas columnas; Vacho llena ahí las suyas. `vacho lanzar --client X --ejemplo` crea uno para llenar; en un perfil de laboratorio trae dos filas de prueba con sus imágenes en `creativos/<cliente>/<AAAA-MM>/`, para probar todo el lanzamiento de punta a punta. |
| Conjunto | Copia el conjunto del mes pasado (misma segmentación, optimización y destino WhatsApp), en pausa, con el mes cambiado en el nombre ("AON \| Noviembre" → "AON \| Diciembre") y fechas del mes. Si ya existe uno con el mes, lo usa. Nunca inventa segmentación. |
| Piezas | Por nombre: el archivo se llama igual que "Nombre de Asset" (no importan "?", tildes ni la extensión). Desde 0.26.1 busca primero en la biblioteca de medios de la cuenta publicitaria (si el equipo sube ahí el video con ese nombre, no se descarga ni se sube nada); después en la carpeta local del mes (`creativos/<cliente>/<AAAA-MM>/` o `META_LAUNCH_LOCAL_DIR`), luego en la carpeta de Drive "Videos {Mes}" del usuario de `google-auth` (`META_LAUNCH_DRIVE_FOLDER`) y al final en el link del tracker. Avisa de archivos que no tienen fila y de filas sin archivo. |
| Anuncios | Baja cada pieza de Drive si hace falta, la sube, arma el creativo (página, Instagram, los textos como "opciones de texto", botón de WhatsApp, mejoras de Advantage+ creative apagadas) y crea el anuncio **en pausa** con el nombre del asset. |
| Mensaje de WhatsApp (0.61) | Columnas opcionales «Mensaje prellenado» (lo que el cliente ve escrito al abrir el chat) y «Saludo», por fila. Corre antes el ensayo: es Meta quien confirma el formato. |
| Parar (0.61) | `launch_stop` / `vacho lanzar --parar`: detiene el lanzamiento antes del siguiente cambio, también si quedó vivo tras cerrar la ventana. Lo creado queda en pausa y guardado; al volver a correrlo sigue sin duplicar. Solo corre un lanzamiento por cliente a la vez. |
| Límite de Meta (0.61) | Si Meta limita las llamadas, espera 1, 2 y 4 minutos y sigue; si la cuenta se acerca al tope, baja la velocidad. Si tres piezas seguidas fallan por lo mismo, para y te lo dice. |
| Comparar (0.61) | `launch_compare` / `vacho lanzar --comparar`: el ad set nuevo contra el del mes pasado (audiencia, optimización, destino, puja, atribución, página, Instagram, botón, saludo y mejoras automáticas) y solo lo que cambió. Sale solo al terminar. |
| Audio de los videos (0.62) | `creative_audio` / `vacho audio`: Whisper corre en tu PC y devuelve, por video, lo que se dice, la línea de tiempo, los primeros 3 segundos, las últimas palabras, el ritmo y el idioma, y aplica las reglas de texto del cliente a lo hablado. Solo voz: música y tono no salen. Lee en segundo plano y cada video una sola vez. La primera vez baja el motor y el modelo de voz (unos cientos de MB); los videos no salen de la PC. `--carpeta` para otra carpeta o un solo video, `--modelo rapido|normal|preciso`. Desde 0.63 pone al lado los resultados del mes del anuncio que lleva cada video (los une por el nombre del archivo) y, con 2 o más videos con 5 resultados o más, cuánto más barato o caro salió cada uno frente al promedio; con menos, dice que aún no se puede comparar. |
| Tracker | Llena solo sus columnas: Status "Pausado (Vacho, revisar)", Preview Link, "Nombre en plataforma (Vacho)" y "Notas Vacho" (crea estas dos al final si no existen). |

Guardrails: dry run por defecto (no escribe nada); ejecutar pide `confirm` y razón; `META_LAUNCH_ENABLED=true` solo en el perfil del cliente; el cliente de Meta del lanzamiento solo puede crear conjuntos copiados en pausa, creativos y anuncios en pausa (no activa, no borra); el conjunto origen tiene que ser de la cuenta del cliente; máximo `META_LAUNCH_MAX_ADS` (20) por corrida; todo va al changelog; si se corta (o Meta todavía procesa un video), la siguiente corrida sigue donde quedó, sin duplicar (`launch/<cliente>/<mes>.json`).

**Revisa los anuncios por el link de vista previa o pidiéndoselo a Vacho, no abriéndolos en el editor de Ads Manager:** el editor guarda un borrador encima apenas lo abres, y ese borrador puede publicarse sin querer. Si ya quedó uno, descártalo con *Discard drafts*, junto a *Review and publish*.

Para activarlo en un cliente: `vacho google-auth` otra vez (0.22 pide editar Sheets y leer Drive; como la app de Google es tuya, acepta el aviso de "app no verificada"), y en `clients/<cliente>.env`: `TRACKER_SHEET_ID`, `TRACKER_TAB`, `TRACKER_WRITE=true`, `META_LAUNCH_ENABLED=true`, `META_PAGE_ID`, `META_IG_USER_ID` y el `META_WRITE_ACCESS_TOKEN` del usuario de sistema de escritura (`ads_management`, "Crear anuncios" en la página y el Instagram). Terminal: `vacho lanzar --client X --mes 2026-12` (revisión) y `--execute --reason "Implementación diciembre"`.

## Nombres y cambios en lote (0.26)

| Qué | Cómo |
|---|---|
| Convención de nombres | `naming_suggest` la deduce de los nombres recientes; con tu sí, `naming_save` la guarda en `naming/<cliente>.json`. La usan el lanzamiento (nombre de la copia del mes), la revisión previa y la auditoría. |
| Auditoría | `audit_names` / skill `nombres`: repetidos, dos meses distintos en un nombre, "- Copia", espacios dobles, fuera de convención, con propuesta. |
| Renombrar en lote | `rename_meta_objects`: hasta 200 por vez, dry run con antes → después, al changelog. Solo cambia el nombre. |
| Cambiar títulos o textos | `meta_update_ad_texts` / skill `editar-anuncios`: versión nueva en pausa (recomendado) o cambio de creativo en el mismo anuncio (vuelve a revisión). Desde 0.61, hasta 100 por vez: salta los que ya dicen eso y, si se corta, la misma lista sigue donde quedó. Conserva el botón, su link o formulario y el saludo de WhatsApp. |
| Errores | Cada falla queda en `logs/errors.jsonl` (sin secretos). `/vacho:errores` los resume y avisa si ya están arreglados en una versión más nueva. |

## Parte diario por correo (0.48, 0.49)

Un correo corto al empezar el día con lo que hay que mirar hoy, en todos tus clientes. Lo arma Vacho en tu computadora con los datos de ayer, sin IA (0 tokens). Comando `vacho parte [--client] [--enviar] [--forzar]`: sin `--enviar` lo muestra y lo guarda en `reports/parte/<fecha>.md`.

| Parte | Qué dice |
|---|---|
| Ojo hoy | Las alertas altas de salud, el costo por resultado de ayer disparado (1,5 × el promedio de 30 días, o sobre tu tope), gasto sin resultados y el ritmo del mes cuando la proyección se aleja 10%+ del plan del portal, con cuánto gastar por día para llegar (o bajar) al plan. |
| Oportunidades | Últimos 7 días, dentro de cada plataforma: campañas 25% más baratas que el promedio (5+ resultados), candidatas a más presupuesto, y las que salen 50% más caras con 15%+ de la inversión, por revisar. |
| Lo técnico | Ayer por plataforma (inversión, resultados, costo c/u contra su referencia) y el ritmo del mes contra el plan del portal, con la proyección. |

Cómo se activa (en el `.env` de la carpeta de Vacho, nunca en `clients/`): `PARTE=correo`, `PARTE_PARA`, `PARTE_SMTP_USER` y `PARTE_SMTP_PASSWORD` (en Gmail o Google Workspace, una contraseña de aplicación: https://myaccount.google.com/apppasswords). Sale una vez al día tras el sync programado, de lunes a viernes; `PARTE_FINDE=true` lo manda también sábado y domingo. El tope de costo por resultado es editable por cliente con `PARTE_CPL_MAX` en `clients/<cliente>.env` (`12`, o `meta=2.5,google_ads=20`); vacío, usa el promedio de 30 días de cada plataforma. Nunca compara unidades de plataformas distintas.

**Con Claude (0.49):** `/vacho:parte` lo configura conversando: a quién va, desde qué cuenta, si incluye fines de semana y el tope de cada cliente. Primero te muestra qué cambiaría en cada archivo y solo lo guarda tras tu sí (tools `parte_status`, `parte_setup`, `parte_preview`, `parte_send`). La contraseña nunca pasa por el chat: `vacho parte --clave` en la terminal, desde la carpeta de Vacho, la pide sin mostrarla y la guarda en `.env`.

**Edades fuera del target (0.55):** con `EDADES_OBJETIVO=25-45` en `clients/<cliente>.env`, el sync baja el gasto y los resultados por edad (Meta: desglose por edad; Google: rangos de edad de Búsqueda, Display, Video y Generación de demanda; Máximo rendimiento no los informa) y el parte avisa cuando 20% o más del gasto de los últimos 7 días se fue a edades fuera del rango. Dice cuánto, a qué edades y si ahí cada resultado salió más caro o más barato (si sale más barato, revisa en el CRM si venden antes de cortar), con el arreglo por plataforma: en Meta, Advantage+ audiencia toma las edades como sugerencia; en Google, excluir esos rangos en Demografía. Un rango que cae en parte dentro (45–54 contra 25–45) no cuenta como fuera. Tool `age_breakdown` para verlo cuando quieras.

**Género y ubicaciones fuera del público (0.56):** lo mismo con `GENERO_OBJETIVO` (mujeres, hombres o todos) y `UBICACIONES_OBJETIVO` (ciudades o regiones, separadas por comas). El sync baja el gasto por género (Meta; Google `gender_view`) y por la región donde estaba la gente (Meta; Google `user_location_view`). El arreglo de ubicación dice en Meta qué revisar de la segmentación («personas que viven o estuvieron recientemente») y en Google cambiar «Presencia o interés» por «Presencia». No editas archivos: Claude pregunta a quién le vende el negocio y lo guarda con tu «sí» (tool `save_audience_targets`). Tool `audience_breakdown` (edad, género o región) para verlo cuando quieras, y un cliente de cero arranca con ese público como audiencia propuesta.

**El porqué de cada alerta (0.49):** cuando el costo por resultado se dispara, el parte dice qué lo movió más, descomponiéndolo en costo de mostrar los anuncios (CPM), clics por impresión (CTR) y clic → resultado. Por ejemplo: «Lo que más pesó: menos gente hizo clic (CTR −50%)». Si una plataforma gastó con 10+ clics y ningún resultado, apunta al formulario, al WhatsApp o al tracking.

## Search Console (0.59)

Lo que Google te trae gratis por el buscador: con qué búsquedas apareces, cuántos clics te dan y en qué posición. Solo lectura, con el mismo login de Google Ads y GA4. Cómo conectarlo: [CONECTAR.md](CONECTAR.md), parte 5.

| Qué | Cómo |
|---|---|
| Propiedad del cliente | `GSC_SITE_URL=sc-domain:dominio.com` (o `https://www.dominio.com/`) en `clients/<cliente>.env`, en `vacho conectar` → Google, o «conecta Search Console de <cliente>» en Claude (tools `gsc_sites` y `gsc_setup`). |
| Datos | `vacho sync --client <c> --platform gsc` (y el sync diario). Totales por día en `gsc_totals`; detalle por día, búsqueda, página, país y dispositivo en `gsc_daily`. Google oculta las búsquedas con poco volumen: el detalle suma menos que el total. Los últimos 2-3 días aún cambian; el sync los vuelve a leer. |
| Lectura | `/vacho:seo` o `get_search_console`: clics, impresiones, CTR y posición contra el periodo anterior; por búsqueda, página, país, dispositivo o día. |
| Marca | `GSC_MARCA=marca,otra forma` separa a quien ya te conoce de quien te encuentra por lo que busca (la demanda que se puede hacer crecer). |
| Dónde crecer | Búsquedas sin marca en posición 4-20 con 30+ impresiones, y páginas en el top 10 con muchas impresiones y menos de 1% de clics (título y descripción). |
| Excel / Power BI | `vacho export --table gsc` (o `gsc_totals`). |

## Saldo de cuenta (0.58.6)

Cuánta plata le queda a cada cuenta publicitaria antes de que los anuncios se detengan. No es el plan del mes (eso es el ritmo del parte): es el dinero cargado o el tope de la cuenta.

| Plataforma | Qué lee | Si no hay dato |
|---|---|---|
| Meta | Saldo prepago (el texto «Saldo disponible (…)» de la cuenta) y el límite de gasto de la cuenta (límite − gastado). Si hay los dos, manda el menor. | Sin prepago ni límite: «sin límite» (se cobra a la tarjeta). Prepago sin texto legible: lo muestra tal cual. |
| Google Ads | El presupuesto de la cuenta activo (pedido de presupuesto): límite aprobado o ajustado − lo servido. | Pago por adelantado (pagos manuales): Google no publica ese saldo por API; Vacho lo dice y da el link a Facturación. |

- **Al momento:** `vacho saldo [--client]` en la terminal, o `/vacho:saldo` en Claude (tool `account_funds`). Lee en vivo, no cambia nada y dice para cuántos días alcanza con el gasto promedio de los últimos 7 días.
- **Cada mañana:** el sync guarda la lectura (tabla `account_funds` de la base local) y el parte avisa en «Ojo hoy» cuando alcanza para 3 días o menos o llegó a 0. En «Lo técnico» muestra el saldo y, si hay plan del mes, cuánto falta cargar para terminarlo.
- Los dígitos de una tarjeta nunca se leen como plata ni se guardan.

## Competencia asistida (0.58.7)

Ver qué anuncios corre la competencia y compararlos con los propios. Fuera de Europa las bibliotecas de anuncios no tienen API para anuncios comerciales, y descargarlas de forma automática rompe sus términos: por eso es asistido.

| Paso | Cómo |
|---|---|
| Lista | `clients/<cliente>.competencia.csv` (nombre, facebook, web, tiktok, notas), editable en Excel o con `/vacho:competencia` (tool `competitor_set`). En facebook va mejor el identificador numérico de la página. |
| Links | `vacho competencia` o `competitors_overview`: Meta Ad Library con anuncios activos en el país y Google Ads Transparency Center por dominio. TikTok solo tiene biblioteca para Europa: queda el perfil orgánico. |
| Lectura | Una página por vez: tú, o Claude leyendo la página que pediste en tu navegador. Por anuncio: texto principal, «En circulación desde», formato, oferta, precio, botón y destino. Se guarda con `competitor_ads_save` en la tabla `competitor_ads`; repetir el mismo día reemplaza esa lectura. |
| Resumen | Activos, el que más tiempo lleva (30+ días suele ser uno que les funciona, no lo prueba), nuevos en 14 días, formatos, destinos, ofertas y qué cambió desde la lectura anterior. |
| Análisis | La skill lo cruza con tus anuncios (`get_stored_performance`, nivel anuncio) y propone 3 pruebas creativas con hipótesis y KPI de negocio. Ángulos, no copias. |

## Alertas de salud (0.13)

Después de cada `vacho sync` (también el programado), Vacho revisa el almacén local, sin llamar a ninguna API, y deja `reports/health/<cliente>/<fecha>.md` y `.json`. Tool `health_check`, comando `vacho health [--client]`.

| Alerta | Cuándo |
|---|---|
| `tracking` (alta) | 20+ clics en 2 días y 0 conversiones, cuando los 14 días previos tuvieron 5+. |
| `evento_caido` (alta) | Un evento de `GA4_KEY_EVENTS` no llega en 2 días (5+ en los 14 previos) aunque hay sesiones. |
| `sync_fallo` / `datos_viejos` (alta) | El último sync de una plataforma falló, o el último bueno quedó 2+ días atrás. |
| `gasto_cero` (alta) | Ayer 0 de gasto con un promedio de 5+ al día. |
| `gasto_bajo` / `gasto_alto` (media) | Ayer bajo 30% o sobre 1,8 × el promedio de 14 días. |
| `cpc_alto` (media) | CPC de ayer sobre 1,8 × el de los 14 días previos. |
| `conciliacion` (media) | 7 días: conversiones de Google Ads vs `GA4_ADS_CONVERSION_EVENT` (por defecto el primero de `GA4_KEY_EVENTS`) desde google / cpc, más de 30% de diferencia. |
| `sesiones_bajas` (media) | 2 días con menos de la mitad de las sesiones normales. |

Los umbrales son holgados a propósito: una alerta significa "mira hoy", no ruido.

---

## Rate limits y errores

- **Meta:** reintentos con backoff exponencial ante los códigos 4, 17, 32, 613 y 80000–80014, y ante HTTP 429/5xx. Respeta `Retry-After`. Los errores de token (190, etc.) no se reintentan y traen una pista de qué revisar.
- **GA4 / Google Ads:** reintentos ante `RESOURCE_EXHAUSTED`, `UNAVAILABLE` y `DEADLINE_EXCEEDED`. Los errores de permiso indican exactamente qué acceso falta.
- **Paginación:** Meta sigue `paging.next`, GA4 usa `offset`/`limit` hasta `row_count`, y Google Ads usa `search_stream`, que trae todo en un solo stream.
- **Tamaño de respuesta:** las tools devuelven como máximo `max_rows` filas (200 por defecto), ordenadas por gasto. Los totales se calculan sobre **todas** las filas.

---

## GA4 con tu login de Google (0.12.1)

`vacho google-auth` pide Google Ads y GA4 (solo lectura) en el mismo login. Para GA4 basta con que ese usuario de Google sea **Lector** en la propiedad y que `GA4_CREDENTIALS_FILE` quede vacío en el perfil del cliente. Si `GA4_CREDENTIALS_FILE` apunta a un JSON que existe, se usa la cuenta de servicio. Sirve cuando GA4 rechaza la cuenta de servicio con "no coincide con ninguna cuenta de Google". Los logins anteriores a 0.12.1 solo cubrían Google Ads: vuelve a correr `vacho google-auth`.

## Tests

```bash
pytest -q
```

Son 58 tests con respuestas mockeadas: `responses` intercepta HTTP y hay clientes falsos para GA4 y Google Ads. No hacen ninguna llamada real.

## Limitaciones conocidas

- Para cuentas de Meta muy grandes a nivel de anuncio con rangos largos, conviene usar insights asíncronos (aún no implementado). Mientras tanto, acorta el rango o sube de nivel.
- En Google Ads solo se escriben keywords (agregar, negativas, pausar/activar). Presupuestos, pujas y anuncios se cambian a mano.
- El blended asume que todas las cuentas usan la misma moneda. Si no es así, lo avisa, pero no convierte.

## Licencia

Apache-2.0. Ver [LICENSE](../LICENSE) y [NOTICE](../NOTICE). Meta, Google Ads y GA4 son marcas de sus respectivos dueños; Vacho es un proyecto independiente que usa sus APIs públicas oficiales.

### Tipo de campaña en el portal (0.18)

El portal deja filtrar el reporte por tipo de campaña: en Meta, lo que optimiza cada campaña (conversaciones, ThruPlay, formularios…); en Google Ads, el tipo (Search, Performance Max…). Así se ve aparte, por ejemplo, el costo por conversación de WhatsApp sin el gasto de un boost de video.

- Google Ads ya trae el tipo desde antes: con publicar alcanza.
- Meta lo guarda desde 0.18. Para que el historial lo tenga, vuelve a sincronizar el rango una vez (`vacho sync --client <cliente> --platform meta --from 2025-12-01`) y publica.
- El filtro usa el desglose por campaña, así que hace falta `VACHO_PUBLISH_DETAIL` en `campaign`, `adset` o `ad` (por defecto `ad`).

### Notas del equipo en el portal (0.19)

Para explicar en el reporte un cambio que los números solos no cuentan (se cambió la conversión, empezó una promo, se capacitó al equipo), escribe notas en `notes/<cliente>.txt`, dentro de la carpeta de Vacho (la misma de `clients/`). Cada publish las manda y el portal las muestra como "Notas del equipo" cuando tocan el rango elegido.

Una nota por línea, con `|` entre la fecha y el texto:

```
# las líneas con # no se publican
2026-10-09.. | Google Ads: desde el 9/10 solo cuentan formularios como conversión.
..2026-10-08 | Google Ads: hasta el 8/10 Performance Max contaba clics a WhatsApp como conversión.
2026-11-25 | Capacitación de asesoras en seguimiento 24/72 h.
2026-12-01..2026-12-15 | Promo de fin de año.
* | Nota que se ve en cualquier rango.
```

- Máximo 10 notas de 600 caracteres; solo se publican las que tocan los días publicados. Una línea mal escrita se salta y sale en el resumen del publish.
- El texto lo ve el cliente: nada de nombres ni teléfonos de clientes finales.
- El respaldo semanal guarda `notes/`.

#### Que Vacho proponga las notas (0.20)

No hace falta escribirlas a mano. En el chat con Claude (Vacho app o Claude Code) di **"revisa si hay notas nuevas de cliente_demo"**:

1. Vacho busca en los datos guardados los días en que algo se rompió: el costo por resultado se duplicó o cayó a la mitad, la inversión diaria saltó o se cortó, o arrancó o se detuvo una campaña con el 15% o más de la inversión.
2. Para cada día busca la causa en el historial de cambios de las cuentas, solo lectura: en Google Ads, presupuestos, ofertas, campañas y anuncios (Google guarda solo los últimos 30 días) y las acciones de conversión que dejaron de contar o empezaron a contar (Vacho las compara en cada sync); en Meta, el registro de actividad de la cuenta.
3. Claude te muestra cada caso con su causa probable y la nota propuesta, y te pregunta cuáles guardar. Dices "sí", "solo la 2" o la corriges. Él las guarda en `notes/<cliente>.txt` y te ofrece publicar.

Nunca guarda ni publica una nota sin tu sí. Si en las cuentas no se ve la causa (una promo, un cambio en el equipo), te hace una sola pregunta para completarla.

Desde la terminal: `vacho notes suggest --client cliente_demo` (propuestas, no escribe nada), `vacho notes list --client cliente_demo` y `vacho notes add --client cliente_demo --line "2026-11-25.. | texto"`.

Para leer el registro de actividad de Meta basta el token de lectura (`ads_read`). Si Meta lo rechaza, las propuestas salen igual, sin la causa de Meta.
