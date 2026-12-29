# Guía de objetivos de Meta y laboratorio (0.45, matriz 0.46)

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

### Vender en la tienda o vender por mensaje (0.60)

«Ventas» sirve para dos cosas distintas, y la combinación cambia:

| La venta se cierra… | Combinación en Meta | En Google | KPI de éxito |
|---|---|---|---|
| En tu web | `WEBSITE` → compras (`sales.website.offsite_conversions`) o valor (`sales.website.value`) | Máximo rendimiento con productos, Shopping, Búsqueda por valor | Costo por compra, ROAS |
| En tu web, pero con pocas compras | Igual, aprendiendo con pagos iniciados (`…checkout`) o carritos (`…cart`) | Maximizar conversiones | Compras, mirando los pasos previos |
| En tu web, con catálogo | `…catalog` (cada persona ve los productos que le interesan) | Shopping, Máximo rendimiento con productos | Costo por compra, ROAS |
| Por WhatsApp | `WHATSAPP` → conversaciones (`sales.whatsapp.conversations`) | Búsqueda hacia el chat o la llamada | Costo por venta cerrada (CRM u hoja) |

Las combinaciones nuevas (carritos, pagos iniciados, ROAS mínimo, catálogo, Shopping y Máximo rendimiento con productos) están **listas para el laboratorio y todavía `por validar`**. Para probarlas:

- Meta: `META_LAB_LINK` y `META_LAB_PIXEL_ID`; para catálogo, además `META_LAB_PRODUCT_SET_ID` (el id de un conjunto de productos de un catálogo de prueba).
- Google: `GOOGLE_ADS_LAB_MERCHANT_ID`, el número de un Merchant Center vinculado a la cuenta de prueba. Sin él se omiten y el resto corre igual.

Lanzar catálogo o ROAS mínimo desde la propuesta del mes todavía no: esas se arman en Ads Manager.

## Laboratorio de objetivos

Prueba en Meta cada combinación sobre una **cuenta publicitaria de prueba** y guarda lo que responde: `arranca`, `rechazado` (con el código y el mensaje de Meta), `requiere configuración` (Meta la acepta, pero la página o la cuenta necesita un ajuste de una sola vez; p. ej. aceptar las condiciones de anuncios para clientes potenciales; la guía dice cuál) u `omitido` (falta un dato). La guía muestra esa respuesta con su fecha y la versión de la API.

### Guardas

- Solo corre en un cliente con `META_LAB_ENABLED=true` en **su propio** perfil (`clients/<lab>.env`); en el `.env` raíz no vale.
- Antes de cada corrida lee la cuenta: si gastó alguna vez (`amount_spent` distinto de 0) o tiene medio de pago, se niega. Excepción (0.50): con `META_LAB_LIVE_CAP` en el perfil, también corre en una cuenta con tarjeta cuyo **límite de gasto de Meta** deje como máximo esa cifra por gastar.
- Todo se crea **PAUSADO**. No crea anuncios ni creativos, no activa, no borra (salvo la prueba en vivo, abajo).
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

Probado el 2026-12-14. Las **cuentas sandbox** de Meta (Marketing API → Herramientas) no sirvieron: con dos apps distintas Meta respondió `(#200) Ad account owner has NOT grant ads_management or ads_read permission` y la cuenta nunca apareció en la lista del usuario. Lo que sí funciona es una **cuenta publicitaria normal sin medio de pago**: sin tarjeta, Meta no puede cobrar ni entregar.

1. Usa **tu propio portafolio** (el de tu agencia o negocio), nunca el de un cliente. Revisa arriba a la izquierda en business.facebook.com/settings qué portafolio está abierto antes de crear nada.
2. En [developers.facebook.com](https://developers.facebook.com), crea una app propia para el laboratorio con el caso de uso **"Crear y administrar anuncios con la API de marketing"**, conectada a tu portafolio. Que no sea la app de un cliente.
3. En tu portafolio: Cuentas → Cuentas publicitarias → Agregar → **crear una cuenta nueva** (moneda y zona horaria de tu país; la moneda no se puede cambiar después). Asígnate control total. **No agregues medio de pago.**
4. En la app: Casos de uso → Personalizar → Herramientas → **Obtener token** con `ads_management` y `ads_read`. Para los formularios instantáneos, agrega también `pages_show_list`, `pages_read_engagement`, `pages_manage_ads` y `leads_retrieval`, y elige la página de prueba al autorizar. Y en Configuración de la app → Básica, la **clave secreta**.
5. Solo en `clients/lab_meta.env` (nunca en el chat): `META_LAB_ENABLED=true`, `META_AD_ACCOUNT_ID` (la cuenta nueva), `META_PAGE_ID` (una página de prueba tuya), `META_WRITE_ACCESS_TOKEN` (el token) y `META_APP_SECRET` (la clave de esta app; le gana a la del `.env` raíz). Opcionales, para más combinaciones: `META_LAB_WHATSAPP`, `META_LAB_PIXEL_ID`, `META_LAB_LINK`, `META_IG_USER_ID`, `META_LAB_COUNTRY`.
6. En el `.env` raíz, `VACHO_ENABLE_WRITES=true`.
7. `vacho lab --client lab_meta`: la guarda tiene que decir `"ok": true` (nombre, moneda, gasto 0, sin medio de pago).
8. Para los formularios instantáneos, la página tiene que aceptar una vez las condiciones de anuncios para clientes potenciales (facebook.com/ads/leadgen/tos). Si no, el laboratorio los marca «requiere configuración». Cuando el plan incluye formularios, el laboratorio muestra en `lead_terms` lo que la API misma ve (`leadgen_tos_accepted`, leído con el token del laboratorio o con el de la página): puede decir que no aunque el Administrador de anuncios las muestre aceptadas.

### Prueba en vivo (0.50)

`validar` confirma que Meta acepta la configuración; la prueba en vivo confirma lo que falta: que el anuncio pase la revisión, que salga al aire, que los resultados se cuenten y que Vacho los lea. Corre 4 combinaciones, una por familia: alcance, tráfico web, conversación por Messenger y leads web (estos dos últimos necesitan `META_LAB_LINK` y `META_LAB_PIXEL_ID`).

Gasta dinero de verdad, por eso tiene sus propias guardas:

- `META_LAB_LIVE_CAP` en `clients/<lab>.env`: lo máximo que puede gastar, en la moneda de la cuenta (p. ej. `50`).
- La cuenta necesita medio de pago y un **límite de gasto de la cuenta** en Meta (Facturación → Límite de gasto de la cuenta) que deje como máximo esa cifra. Lo cobra Meta: aunque Vacho fallara, no se pasa.
- Cada conjunto lleva **presupuesto total** y se apaga solo a las 24 h; la suma de los presupuestos tiene que caber en lo que deja el límite.
- Arma todo en pausa (campaña, conjunto, imagen, creativo y anuncio) y solo enciende las combinaciones completas, con los ids que creó esa corrida. Una prueba a la vez.
- Imagen: la primera de la biblioteca de la cuenta o, si no hay, un cuadrado liso con los colores de la marca, sin texto.
- `--estado` lee la revisión, la entrega (impresiones, alcance, clics, gasto) y los resultados, y deja el veredicto por combinación: `entregó`, `rechazado en revisión`, `en revisión` o `sin entrega`. `vacho lab --matriz` lo incluye (solo el veredicto y la fecha).
- `vacho lab --archivar` archiva también los anuncios (primero los anuncios, luego conjuntos y campañas), aunque el límite ya se haya usado.

Usa una tarjeta con saldo: si un cobro falla, Meta deja la cuenta con deuda y puede restringirla, y eso puede alcanzar al portafolio.

```bash
vacho lab --client lab_meta --en-vivo
```

```bash
vacho lab --client lab_meta --en-vivo --execute --reason "Prueba en vivo"
```

```bash
vacho lab --client lab_meta --en-vivo --estado
```

### Matriz de Vacho (0.46)

Lo que respondió Meta en la cuenta de prueba de Vacho viaja con cada versión (`vacho/meta_matrix.py`), así la guía empieza con respuestas probadas en vez de «por validar». Cada combinación dice de dónde viene su respuesta: «matriz de Vacho» o «tu laboratorio». Si corres el laboratorio en tu PC, tu respuesta más nueva gana; una combinación que tu PC omitió (le falta un dato) no tapa la de la matriz.

Solo guarda datos de Meta: la combinación, la respuesta, la fecha, la versión de la API y el modo. Nada de ids de cuentas, páginas o campañas, ni nada de clientes.

Para actualizarla: `vacho lab --matriz` imprime las respuestas de tu PC con esa misma forma, sin ids, y lista qué cambió respecto a la matriz de tu versión. No toca Meta.

### Ajustes de una sola vez que encontró el laboratorio

| Lo que dice Meta | Arreglo |
|---|---|
| Condiciones de anuncios para clientes potenciales no aceptadas (subcódigo 1815089) | La página acepta las condiciones en facebook.com/ads/leadgen/tos |
| El WhatsApp de la página es una cuenta personal (2446885) | Vincular a la página un número de WhatsApp Business (app o plataforma) |
| Optimizar por valor no disponible en un portafolio nuevo (2446146) | Esperar unas semanas sin problemas de políticas o verificar el negocio |
| Número de WhatsApp no vinculado a la cuenta (1487246) | Volver a vincular el número a la página (Configuración → Cuentas vinculadas → WhatsApp) |

### Qué dice y qué no

El laboratorio dice qué **acepta** Meta con esta versión de la API, no qué **rinde**. Lo que rinde se prueba con presupuesto real, en un cliente real, con su KPI de negocio.

## Laboratorio de Google (0.51)

Lo mismo para Google Ads: prueba cada **tipo de campaña × estrategia de puja** (Búsqueda, Display, Máximo rendimiento, Generación de demanda, Video y, desde 0.60, Shopping y Máximo rendimiento con productos; 38 combinaciones) en una **cuenta de prueba de Google** y guarda lo que Google responde.

### Guardas

- Solo un perfil marcado `GOOGLE_ADS_LAB_ENABLED=true` en su propio `clients/<cliente>.env` (nunca en el `.env` raíz).
- Google tiene que decir que la cuenta es de prueba (`customer.test_account`) y que no es un administrador: se revisa en cada corrida. Las cuentas de prueba nunca publican ni gastan.
- Por defecto Google solo **valida** presupuesto + campaña (`validate_only`) y no crea nada. `--crear` las crea **en pausa**, sin grupos de anuncios ni anuncios, y lee lo que Google guardó; `--archivar` elimina solo las que creó el laboratorio.
- El sync diario, el portal, la salud y el parte ignoran los perfiles de laboratorio.

### Armar la cuenta de prueba

1. Con la cuenta de Google que Vacho ya usa, crea un **administrador de prueba** desde https://ads.google.com/nav/selectaccount?sf=mt (formulario «Confirma la información de tu empresa»; arriba sale «Cuenta de prueba»). Desde la página normal sale una cuenta real: esa no sirve.
2. Dentro, **Cuentas → + → Crear cuenta nueva**, sin facturación.
3. `clients/lab_google.env`:

```
GOOGLE_ADS_LAB_ENABLED=true
GOOGLE_ADS_CUSTOMER_ID=<subcuenta de prueba>
GOOGLE_ADS_LOGIN_CUSTOMER_ID=<administrador de prueba>
```

Las credenciales de OAuth vienen del `.env` raíz. Una cuenta de prueba no puede vivir dentro de un administrador real, por eso va su propio `GOOGLE_ADS_LOGIN_CUSTOMER_ID`.

### Comandos

```
vacho lab --client lab_google                       # plan y guarda, sin tocar nada
vacho lab --client lab_google --preparar --execute --reason "…"   # una vez: acción de conversión de prueba
vacho lab --client lab_google --execute --reason "…"   # Google valida las 38 (6 piden Merchant Center)
vacho lab --client lab_google --tipo search --crear --execute --reason "…"
vacho lab --client lab_google --matriz              # respuestas para la matriz de Vacho (vacho/gads_matrix.py)
vacho lab --client lab_google --archivar --execute --reason "…"
```

Tools: `google_lab_run`, `google_lab_prepare`, `google_lab_archive`. Resultados en `data/lab/google/<cliente>.json`.

### Matriz de Google (0.51.2)

Con una acción de conversión de prueba en la cuenta (`--preparar`), API v26, solo validar: **21 de 27 arrancan**.

- Arrancan: las 7 de Búsqueda (CPC manual, maximizar clics, conversiones y valor, CPA y ROAS objetivo, cuota de impresiones); en Display, CPC y CPM manual, maximizar clics, conversiones y valor, ROAS dentro de maximizar valor y CPA objetivo como estrategia propia; las 4 de Máximo rendimiento; en Generación de demanda, maximizar clics y conversiones y CPA objetivo como estrategia propia.
- Sin ninguna acción de conversión, Google rechaza toda puja por conversiones o valor fuera de Máximo rendimiento (salvo maximizar conversiones en Display): `CONVERSION_TRACKING_NOT_ENABLED`. Es el primer chequeo antes de pujar por resultado en un cliente real.
- Requieren historial de conversiones con valor (`NOT_ENOUGH_CONVERSIONS`): ROAS objetivo como estrategia propia en Display, y maximizar valor y ROAS en Generación de demanda. Una cuenta de prueba nunca lo junta; en una real se habilita con el tiempo.
- Rechazadas por la forma, no por el tipo (`OPERATION_NOT_PERMITTED_FOR_CONTEXT`): en Display y Generación de demanda el CPA objetivo va como estrategia propia (`target_cpa`), no dentro de maximizar conversiones; en Generación de demanda lo mismo con el ROAS. La guía dice cuál usar en su lugar.

## Guía de Google y el mes armado (0.52)

- `vacho objetivos --google [--meta "lo que busca el negocio"]` (tool `google_objectives_guide`): por objetivo del negocio (reconocimiento, aparecer primero en búsquedas, tráfico, clientes potenciales, ventas), el tipo de campaña × estrategia de puja en orden de preferencia, qué necesita (p. ej. una acción de conversión), el KPI que dice que funcionó y el del negocio, con la respuesta del laboratorio de Google.
- `vacho objetivos --plan [--client X] [--meta "…"] [--mes AAAA-MM]` (tool `objectives_plan_match`, y el paso «Armar el mes» de `/vacho:empezar`): junta el plan del mes del portal (presupuesto por plataforma), lo que cuenta como resultado en la ficha de contexto y las dos guías. Por plataforma conectada: presupuesto y % del plan, la recomendación de Meta (objetivo → destino → optimización) y la de Google (tipo → estrategia) con lo que vieron los laboratorios, y qué revisar antes de lanzar. Solo lee: lanzar es otro paso, con su «sí».

## Plan del mes y propuesta guardada (0.53)

- **Plan del mes sin portal:** `save_month_plan` guarda el presupuesto del mes por plataforma en `plans/<cliente>.mes.json` (con su «sí», desde la conversación). `objectives_plan_match` usa el plan del portal si tiene ese mes y, si no, este. No cambia el tope de Free Roam (que sigue con su archivo y el portal).
- **Propuesta aprobada:** `save_month_proposal` guarda en `plans/<cliente>.propuesta.json` qué correr cada mes: una línea por plataforma con la combinación (`suggestions[].id` del match), su presupuesto y una nota. Solo acepta combinaciones que conocen los laboratorios y rechaza textos que parecen credenciales. No crea nada en las cuentas.
- **Primeros pasos:** «Plan del mes» y «Armar el mes» en `/vacho:empezar` se marcan con esos archivos (o la copia del portal) y vuelven a pedirse al empezar cada mes.

## De la propuesta al lanzamiento (0.54)

`/vacho:lanzar-mes` empieza por la propuesta aprobada del mes (`launch_meta_structure`, terminal `vacho lanzar --estructura`):

- Si el conjunto del mes pasado ya es la combinación aprobada, se copia como siempre.
- Si no, arma campaña y conjunto nuevos con esa combinación, con las mismas reglas que probó el laboratorio (página, número de WhatsApp, píxel con su evento). La segmentación se copia del conjunto anterior.
- El ensayo le pregunta a Meta (`validate_only`): la campaña siempre, y el conjunto contra una campaña del mismo objetivo que ya exista en la cuenta (si no hay, vale la respuesta del laboratorio). Si Meta pide una configuración, sale con su arreglo antes de crear nada.
- Con el «sí», todo se crea en pausa y los anuncios del tracker van ahí. Anuncios con destino WhatsApp, web (`META_LAUNCH_LINK`) o sin destino (reconocimiento); Messenger, Instagram Direct y formularios, por ahora en Ads Manager.
- En un perfil de laboratorio, los nombres llevan «VACHO LAB» y `vacho lab --archivar` también los archiva.
- **Con historial o de cero:** si hay conjunto del mes pasado, su audiencia se copia tal cual. Si el cliente empieza de cero (o quieres otra audiencia), la audiencia sale de tus palabras: `meta_audience_preview` busca en Meta los lugares e intereses (te muestra el que eligió y las alternativas), suma edades y género, y da el tamaño estimado. No crea públicos en la cuenta: arma la segmentación del conjunto, y Meta la valida otra vez antes de crear.
- **Prueba de punta a punta en el laboratorio:** `vacho lanzar --client lab_meta --ejemplo` crea un tracker local con dos filas e imágenes de prueba; luego la estructura y los anuncios se crean en pausa y `vacho lab --archivar` los limpia (campaña, conjunto y anuncios).
- **¿Esta audiencia u otra?** Con historial, Vacho muestra la audiencia que encontró en palabras (lugares, edades, género, intereses, públicos propios y si Advantage+ audiencia está prendido) y pregunta si sigue esa. Si quieres otra, arma un conjunto nuevo con la que digas.
- **Advantage+ audiencia, a elección:** prendido, Meta toma edades máximas, género e intereses como sugerencias y puede salir de ahí; apagado, respeta todo al pie de la letra. Vacho dice cuál va, avisa si pediste edades o intereses con Advantage+ prendido, y pregunta si no está definido. Para no repetirlo cada mes: `META_ADVANTAGE_AUDIENCE=false` (o `true`) en el perfil del cliente. Si el conjunto del mes pasado lo tiene distinto a esa preferencia, arma uno nuevo en vez de copiarlo.
