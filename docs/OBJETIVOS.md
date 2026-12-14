# Guía de objetivos de Meta y laboratorio (0.45)

Para elegir bien una campaña hay que separar tres cosas: lo que quiere el **negocio** (más ventas, más consultas que terminen en algo), lo que le pides a **Meta** (objetivo + destino + optimización) y cómo vas a saber si funcionó (**KPI de éxito**, métricas de **diagnóstico** y lo que tiene que confirmar el **negocio** con su CRM o sus ventas). Una conversación barata no es un cliente; un lead barato tampoco, hasta que el negocio lo dice.

Sirve para cualquier negocio: tienda, academia, servicio, clínica. Vacho usa las palabras de la ficha de contexto del cliente (`/vacho:contexto`).

## Cómo se usa

- En Claude: `/vacho:objetivos quiero más consultas por WhatsApp que terminen en venta`. Lee la ficha del cliente, recomienda **una** combinación con su KPI y dice si Meta ya la aceptó en el laboratorio.
- En la terminal: `vacho objetivos --meta "más ventas en la tienda online"` o `vacho objetivos --objetivo leads`.

## Los seis objetivos

| Objetivo (Ads Manager · API) | Para qué | KPI de éxito | Lo confirma el negocio |
|---|---|---|---|
| Reconocimiento · `OUTCOME_AWARENESS` | Que la gente correcta vea la marca y la recuerde | Alcance, frecuencia, costo por 1.000 alcanzados | Búsquedas de la marca, «los vi en…» |
| Tráfico · `OUTCOME_TRAFFIC` | Llevar gente a la web, al perfil o al chat | Visitas a la página, costo por visita | Leads o ventas de esas visitas (GA4, CRM) |
| Interacción · `OUTCOME_ENGAGEMENT` | Conversaciones o interacción con publicaciones y videos | Conversaciones, costo por conversación | Cuántas llegan al paso intermedio y al resultado final |
| Clientes potenciales · `OUTCOME_LEADS` | Datos de contacto: formulario, web o mensajes | Leads, costo por lead | Costo por resultado final (costo real) |
| Ventas · `OUTCOME_SALES` | Compras o acciones de valor (píxel o API de conversiones) | Compras, costo por compra, ROAS | Ingreso y margen reales (MER) |
| Promoción de la app · `OUTCOME_APP_PROMOTION` | Instalaciones y acciones en una app | Instalaciones, costo por instalación | Usuarios activos, compras en la app |

Cada objetivo trae sus combinaciones de destino y optimización (por ejemplo Interacción → `WHATSAPP` → `CONVERSATIONS`) con lo que necesitan (página, número de WhatsApp vinculado, píxel con el evento, URL, app). Los valores salen de los enums del SDK oficial de Meta (v27). **Que Meta acepte cada combinación no se supone:** todas empiezan como `por validar` hasta que el laboratorio las prueba.

## Laboratorio de objetivos

Prueba en Meta cada combinación sobre una **cuenta publicitaria de prueba** y guarda lo que responde: `arranca`, `rechazado` (con el código y el mensaje de Meta), `requiere configuración` (Meta la acepta, pero la página o la cuenta necesita un ajuste de una sola vez; p. ej. aceptar las condiciones de anuncios para clientes potenciales; la guía dice cuál) u `omitido` (falta un dato). La guía muestra esa respuesta con su fecha y la versión de la API.

### Guardas

- Solo corre en un cliente con `META_LAB_ENABLED=true` en **su propio** perfil (`clients/<lab>.env`); en el `.env` raíz no vale.
- Antes de cada corrida lee la cuenta: si gastó alguna vez (`amount_spent` distinto de 0) o tiene medio de pago, se niega.
- Todo se crea **PAUSADO**. No crea anuncios ni creativos, no activa, no borra.
- Modo `validar` (por defecto): Meta revisa cada conjunto y no crea ninguno (`execution_options=validate_only`). Deja una campaña pausada y vacía por objetivo, que la siguiente corrida reutiliza.
- Modo `crear`: crea los conjuntos pausados y lee lo que Meta guardó (si cambió la optimización, lo anota).
- Siempre primero el plan (dry run); ejecutar pide confirmación y un motivo, que van al changelog.
- El sync diario, el publish y `vacho health` sin `--client` saltan los perfiles de laboratorio: la cuenta de prueba nunca llega al portal.
- `vacho lab --archivar` archiva solo lo que creó el laboratorio (anotado en `data/lab/<lab>.json`).

### Comandos

```bash
vacho lab --client lab_meta
```

```bash
vacho lab --client lab_meta --objetivo leads --execute --reason "Probar objetivos de leads"
```

```bash
vacho lab --client lab_meta --objetivo engagement --crear --execute --reason "Ver qué guarda Meta"
```

```bash
vacho lab --client lab_meta --archivar --execute --reason "Limpiar el laboratorio"
```

### Armar la cuenta de prueba

> Estos pasos no se pudieron comprobar contra la documentación de Meta desde donde se escribió esta guía: si una pantalla se ve distinta, sigue lo que diga Meta y avísanos para corregir.

1. En [developers.facebook.com](https://developers.facebook.com), en tu app de Meta (la misma de Vacho o una nueva de tipo Empresa), agrega el producto **Marketing API**.
2. En Marketing API → Herramientas, crea una **cuenta publicitaria de prueba (sandbox)**. No se le puede poner medio de pago: los anuncios nunca se entregan.
3. Genera un token con `ads_management` para esa cuenta y guárdalo **solo** en `clients/lab_meta.env` como `META_WRITE_ACCESS_TOKEN` (y uno de lectura en `META_ACCESS_TOKEN`). Nunca en el chat.
4. En `clients/lab_meta.env`: `META_AD_ACCOUNT_ID` (el de la cuenta de prueba), `META_PAGE_ID`, `META_LAB_ENABLED=true` y, si quieres probar esas combinaciones, `META_LAB_WHATSAPP`, `META_LAB_PIXEL_ID`, `META_LAB_LINK`, `META_IG_USER_ID`.
5. En el `.env` raíz, `VACHO_ENABLE_WRITES=true` y reinicia Claude.
6. `vacho lab --client lab_meta` y revisa la guarda de la cuenta y el plan.

### Qué dice y qué no

El laboratorio dice qué **acepta** Meta con esta versión de la API, no qué **rinde**. Lo que rinde se prueba con presupuesto real, en un cliente real, con su KPI de negocio.
