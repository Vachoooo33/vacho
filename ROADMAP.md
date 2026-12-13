# Roadmap de Vacho

**Qué problema resuelve:** un conector de datos de bajo costo y open source para quien maneja anuncios. Vacho baja la data de Meta, Google Ads y GA4 a tu PC, la ordena en un mismo formato y te deja consultarla desde tu propio Claude. Sin pagar una herramienta tipo Supermetrics y sin que tus tokens o tu data pasen por un servidor de terceros.

Dos formas de usarlo:
1. **Raw data local:** la base DuckDB en tu PC, consultable y exportable (Excel, Power BI).
2. **Dentro de tu Claude:** le preguntas en lenguaje normal y Vacho responde desde la base local, o va a la API si hace falta data fresca.

## Hecho

- **0.2:** servidor MCP de solo lectura para Meta, GA4 y Google Ads; blended summary; auditoría de UTMs; escrituras opt-in en Meta con guardrails.
- **0.3 (fase 2A), almacén local:** `vacho sync` guarda por día los niveles campaña, ad set/ad group/asset group y anuncio, con la raw data de cada API más una versión normalizada. Tools `sync_data`, `data_status`, `get_stored_performance`, `query_data` y `export_data`.

- **0.4 (fase 2B), plugin de Claude Code:** este repo es marketplace y plugin a la vez (`/plugin install vacho@vacho`). El servidor arranca con `uvx`; la carpeta de Vacho (credenciales y base) se pide al instalar y queda fuera del plugin. Skills: setup, reporte semanal, auditoría de UTMs, fatiga creativa y comparar periodos. `vacho schedule install` deja el sync diario en el Programador de tareas o en cron.
- **0.5 (fase 2C), publicar al portal:** `vacho publish` y `publish_report` suben los totales diarios por cuenta (`v_account_daily` + key events de GA4; sin tokens, nombres de campañas ni raw data) al portal de crowbar.pe con una llave por usuario. `vacho sync --publish` y el sync programado publican solos si hay llave. En el portal: roles admin y miembro, y espacios compartidos.

- **0.6, Google Ads sin developer token:** el acceso ahora es del proyecto de Google Cloud; `vacho google-auth` autoriza una vez y guarda las credenciales del MCC en el `.env` raíz sin mostrarlas.
- **0.6 (fase 2E), CRM:** `sync --platform crm` lee contactos de Respond.io (origen del anuncio + lifecycle) y el Google Sheet de agendados (programó cita, acudió). Cruza por teléfono hasheado, sin guardar nombres ni teléfonos. Tool `get_crm_funnel`: costo por lead, por cita y por paciente que asistió, por campaña, conjunto o anuncio.
- **0.6.1:** Windows instala `tzdata` para que las fechas en hora de Lima funcionen.
- **0.7 (fase 2C+), desglose en el portal:** `publish` manda además campaña › conjunto/grupo › anuncio (nombres e ids) en filas dispersas: solo días con actividad, con topes por nivel (300 / 800 / 1.500) y 60 mil filas máximo. El portal lo guarda aparte (`wsd:`) y lo pide solo cuando alguien abre el desglose. `--detail ad|adset|campaign|none` y el dry-run muestran conteos y `payload_kb`.

## Siguiente

- **Orden acordado (2026-12-11), después de cerrar diciembre en Meta:**
  0. **Cuenta sandbox de Meta** como paso fijo antes de cada versión que escribe en Meta (creativo, conjunto, objetivos, nombres contra la API real; sin entrega ni gasto, así que no sirve para tests de performance).
  0b. **Recetas de estructura (imitar campañas) con entrevista al inicio.** Hoy cada estructura nueva (copiar el conjunto del mes, boost en un conjunto, un conjunto por post) es un modo nuevo en el código: no escala a las mil maneras de armar una campaña. Separar el qué del cómo:
     - **Entrevista corta** al empezar un lanzamiento sin receta: ¿qué buscas lograr (conversaciones, vistas, alcance, leads) y con qué KPI? ¿Hay una campaña que quieras imitar?
     - **"Imita esta campaña":** Vacho la lee y la vuelve receta: objetivo y optimización, ABO/CBO, cómo agrupa (todo en un conjunto, uno por post, uno por audiencia), atribución, naming y regla de presupuesto (fijo por conjunto, total repartido, copiado). La muestra en 5 líneas, el usuario corrige y se guarda por cliente (p. ej. "Clínica · AON WhatsApp", "Clínica · Boost ThruPlay").
     - **Lanzar = filas del tracker + receta + mes,** con el mismo dry run y "sí". Si lo pedido no encaja con la receta (pides vistas y la receta optimiza conversaciones), avisa; si ninguna encaja, propone una y explica por qué, en vez de forzar la que conoce.
     - **La seguridad vive en el ejecutor, no en la receta:** todo en pausa, solo la cuenta del cliente, presupuesto contra el plan, dry run, nada se prende.
     - Diseñada desde los dos casos reales (AON WhatsApp y Boost ThruPlay); es la versión madura de la fase 2 del brief.
  0c. **Resultados según la optimización:** la vista rápida y el sync cuentan conversaciones y leads para todo; una campaña ThruPlay (boost) sale con 0. Contar ThruPlay, alcance o vistas según el `optimization_goal` de cada conjunto y mostrar su costo.
  1. **CRM → costo por paciente por conjunto y anuncio:** el cruce Respond.io → agendados → asistió llevado a conjunto/anuncio, visto cada mes antes del brief. Las pausas se deciden por pacientes, no por conversaciones.
  2. **Primeros pasos, antes del primer tester externo:** `/vacho:empezar` (mira qué falta: credenciales, cliente, sync, portal, y da el siguiente paso, uno a la vez), guía "de cero a tu primer reporte" ordenada por tarea, tono parejo en las skills (corto, mismo vocabulario, errores con qué hacer). Terminado = alguien que no es Vacho lo instala y saca su reporte en menos de 30 minutos sin escribirle.
  3. **Free Roam para Meta** (abajo).
  4. **TikTok** (Ads, Shop/GMV Max): lectura y reporte primero.
  5. **Polish visual del portal,** guiado por lo que el cliente realmente abre.

- **Lanzamiento, mejoras encontradas en la primera corrida real (cliente piloto, diciembre 2026):**
  - **Ritmo de escritura según el uso de la cuenta:** leer la cabecera `x-business-use-case-usage` de cada respuesta y frenar antes del límite (código 17), en vez de enterarse cuando Meta ya cortó.
  - **Brief con el número de cada conjunto:** el borrador del brief muestra a qué WhatsApp manda el conjunto origen y pregunta por el número antes de crear nada.
  - **Revisión después de crear:** leer cada anuncio creado (estado de revisión, `ad_review_feedback`, mejoras de Advantage+ que quedaron prendidas, como la música) y listar lo que hay que arreglar antes de prender.
  - **Conjuntos reemplazados:** recordar en cada corrida los conjuntos viejos en pausa (`replaced`) hasta que el usuario los borre o los renombre.
  - **Resumen para el equipo:** al terminar, una nota corta en la pestaña de Vacho con los previews y lo pendiente a mano, para mandar al responsable de la cuenta sin copiar del chat.
  - **Prueba contra la API real en una cuenta sandbox:** el creativo de 0.26.2 y la recreación del conjunto solo están probados con simulaciones.

- **Brief de implementación, fase 2: campaña nueva desde cero.** Cuando el brief diga "campaña nueva", Vacho la crea en pausa: objetivo (mensajes, leads, ventas, alcance), ABO o CBO con su presupuesto, conjuntos con segmentación (ubicación, edad, públicos guardados), optimización y evento de conversión (WhatsApp, formulario, píxel), identidades y fechas, siguiendo la convención de nombres del cliente. Todo sale del brief aprobado y se contrasta con el plan del portal. Va después de que la fase 1 lleve un par de meses estable: aquí Vacho decide el setup, no solo lo copia. Requiere guardrails propios (topes de presupuesto por campaña, segmentación mínima, nada activo) y una convención de nombres guardada por cliente (por ejemplo `Social {MES} AON | Wave{n} | … | Q{T}{AAAA} {MES3}`), que también sirve para proponer el nombre de las copias en la fase 1.

- **Free Roam para Meta:** mismo plan de medios y reglas (pacing, CPL objetivo, ±20%) sobre presupuestos de campaña (CBO) o conjunto. Necesita `META_WRITE_ACCESS_TOKEN`. Después: reporte de Free Roam en el portal.
- **Creativos de Meta desde una carpeta ("Vacho sube en pausa"):** el cliente o el equipo deja las piezas en una carpeta con una hoja de copy (archivo, texto, titular, botón, conjunto destino). Vacho valida specs (formato, peso, duración, largo del copy), el naming y el link/UTMs, avisa de copies sensibles en salud (los que aluden a la condición de la persona), sube imagen o video, arma el creativo (página, Instagram, botón de WhatsApp) y crea el anuncio **siempre en pausa** en un conjunto que ya existe. Nunca crea campañas ni conjuntos al inicio. Dry-run por defecto y todo al changelog; se activa a mano en Ads Manager. Va después de Free Roam para Meta. Necesita, en orden: token de lectura, usuario de sistema `vacho-escritura` con `ads_management` y permiso de crear anuncios en la página e Instagram del cliente. El valor está en el naming y el QA (fatiga creativa y desglose limpios) y en lotes de 20+ variantes, no en ahorrar clics.
- **Roles de cliente gestionado y aprobaciones en el portal:** el cliente decide el qué y el cuánto; CROWBAR ejecuta el cómo.
  - **Dueño (cliente):**
    - ve datos y el reporte de Free Roam;
    - aprueba el plan de medios del mes (techo de inversión);
    - aprueba los creativos para que salgan;
    - tiene un botón para pausar Free Roam.
    - Nunca ejecuta cambios en las cuentas.
  - **Operador (CROWBAR):** configura las reglas (CPL objetivo, negativos, modo) y Vacho ejecuta.
  - **Lector:** solo ve.
  - **Cómo viajan las aprobaciones:** quedan guardadas en crowbar.pe y Vacho las recoge en su corrida diaria. El portal nunca habla con Meta ni con Google, y los tokens siguen solo en la PC del operador.
  - **Orden:**
    1. Dueño como lector en el portal (ya se puede, sin desarrollo).
    2. Reporte de Free Roam en el portal (qué cambió, cuándo y por qué).
    3. Token de lectura de Meta y Free Roam para Meta.
    4. Token de escritura de Meta, aprobado por el dueño: creativos en pausa con "Aprobar" en el portal, y Vacho los activa en la siguiente corrida.
    5. Conector de solo lectura para el Claude del cliente (ver "Después").
  - Se apoya en los roles de la fase 3 (organización, admin, lector).
- **Fase 2D, dashboard editable:** cada usuario elige KPIs, orden y filtros en su portal; `publish_widget` deja que su Claude agregue o cambie widgets ("agrega el CPL por campaña de Meta"). El análisis profundo vive en su Claude con su raw data; la web muestra lo que quiere mirar seguido.
- **Cerrar el círculo CRM → plataformas:** cuando Respond.io o el Sheet marquen "agendó" o "asistió", Vacho envía `qualify_lead` / `close_convert_lead` a GA4 (Measurement Protocol) y como conversión offline a Google Ads (y CAPI a Meta), para que las pujas aprendan de pacientes que asisten y no de clics. Los eventos ya existen como clave en GA4 en una cuenta real, vacíos. Requiere guardrails de escritura y sin PII (solo IDs/hashes).
- **Origen de los chats de WhatsApp de la web:** el botón de WhatsApp del sitio lleva un código de fuente en el mensaje prellenado (p. ej. `[G]` pago, `[O]` orgánico), para que Respond.io etiquete el origen y Vacho calcule la tasa clic → conversación por fuente. Hoy un `tmwhatsapp_click` de GA4 no dice si hubo conversación.
- **CRM en el portal:** publicar citas y asistencias diarias (solo conteos) para que el cliente vea costo por cita en la web.
- **Fase 3, organizaciones e invitaciones en crowbar.pe:** otros usuarios con su propio Vacho y sus espacios en el portal, sin altas manuales.
  - **Roles:**
    - **Superadmin (CROWBAR)** invita por correo al admin de una organización.
    - **Admin de organización** arma su organización: nombre, llaves de publicación para su Vacho y espacios.
    - **Lector** solo ve los espacios que le comparten. No instala Vacho ni tiene llave: es una invitación a crowbar.pe, no a Vacho.
  - **Invitaciones:**
    - El admin invita lectores por correo a toda la organización o a espacios puntuales.
    - Cada invitación es un enlace de un solo uso que vence en 7 días; solo se guarda su hash.
    - El admin puede revocar invitaciones y accesos.
  - **Login:**
    - Hoy cada correo tiene que estar en la política de Cloudflare Access, y eso es manual.
    - Con fase 3, Access deja entrar a cualquier cuenta de Google (o código por correo) y el Worker decide quién ve qué con lo guardado en KV. El Worker ya falla cerrado: 403 si el correo no está autorizado.
  - **KV:**
    - `org:<id>`: organización con su admin y su plan.
    - `inv:<sha256>`: invitaciones.
    - `idx:<correo>`: espacios por usuario. Es el índice pendiente de "Escala y costos"; va primero.
  - **Planes:** cuántos espacios, lectores y llaves tiene cada organización, para el modelo de precios.

- **0.8, auditoría de Google Ads:** `audit_google_ads` y el skill `/vacho:auditoria-google-ads` (pregunta el alcance: cuenta completa, por tipo de campaña o una campaña; campaña por campaña o no). Solo lectura: hallazgos con evidencia y lista de cambios para aplicar a mano. Unas 6 a 10 operaciones de API por auditoría.
- **0.8.1:** la auditoría separa las conversiones por acción (formulario, WhatsApp, acciones locales…) y calcula el CPA real contando solo las que parecen leads.
- **0.10, Free Roam ***** EXPERIMENTAL *****:** plan de medios por cliente y mes (`set_media_plan`); una vez al día maneja presupuestos (pacing para no pasar el plan, ±20% según CPL objetivo) y keywords de Google Ads; pausa al agotar el plan; reporte diario y changelog. Meta queda guardado en el plan pero aún no corre.
- **0.12.1:** GA4 con el login de Google de `vacho google-auth` (scope analytics.readonly), sin cuenta de servicio; la cuenta de servicio sigue funcionando si `GA4_CREDENTIALS_FILE` apunta a un JSON.
- **0.12.2:** `vacho --version` y `vacho --help` responden en vez de arrancar el servidor MCP; opciones desconocidas dan error claro.
- **0.12.3:** `get_ga4_performance` ya no falla: los totales sin impresiones (GA4) dan CTR vacío en vez de romper. Encontrado en vivo por el Vacho local.
- **0.13.0:** contactos de GA4 en Free Roam (`context.contact_events` con peso, por campaña, keyword y término de búsqueda de Google Ads): protegen términos y keywords de negativas y pausas, y el reporte muestra costo por contacto; nunca suben presupuestos. Alertas de salud diarias desde el almacén local (tracking roto, evento de GA4 caído, conciliación Ads vs GA4, gasto cero/bajo/alto, CPC, sync que falla o no corre); `health_check`, `vacho health`, y una alerta alta frena las subidas de Free Roam.
- **0.13.1:** si el presupuesto cambió en los últimos 7 días, Free Roam no concluye "el presupuesto no es el límite" (la proyección usa el ritmo del presupuesto anterior) y lo dice en el reporte. Encontrado en vivo por el Vacho local.
- **0.13.2:** el Sheet de citas del CRM se lee con el login de `vacho google-auth` (scope spreadsheets.readonly), sin cuenta de servicio; `CRM_SHEET_CREDENTIALS_FILE` ya no hereda `GA4_CREDENTIALS_FILE`.
- **0.13.3:** Respond.io reintenta ante 429/5xx (Retry-After o backoff) y el tope sube a 200k contactos: una cuenta real tiene ~42k (≈420 llamadas por sync).
- **0.13.4:** el sync de Respond.io muestra el avance cada 2.000 contactos (en stderr).
- **0.13.5:** Respond.io corta si la API repite un cursor (evita un bucle) y muestra el avance desde la primera página.
- **0.13.6:** VACHO vs DATA: un Pong en ASCII mientras corre `vacho sync` en una terminal interactiva (VACHO nunca pierde); la línea de estado muestra el avance real. Nunca en la tarea programada (`--log`), el MCP ni si stderr no es terminal; `--quiet` o `VACHO_NO_PONG=1` lo apagan.
- **0.13.7:** si el Sheet del CRM falla (p. ej. login sin permiso de Sheets → `invalid_scope`), se marca como error con la pista de rehacer `vacho google-auth` y ya no tumba el sync ni oculta el resultado de Respond.io. Encontrado en vivo.
- **0.13.8:** Respond.io incremental: de lunes a sábado lee hasta 30 días antes del último sync bueno (si la API lista lo más nuevo primero) y actualiza solo esos contactos; los domingos o sin sync previo, lectura completa. Una cuenta real: 44.6k contactos en ~15 min completo.
- **0.14.0 (fase B del portal):** el publish suma tres bloques agregados y opcionales: key events de GA4 por evento (todo el tráfico y pagado; nombres con `GA4_EVENT_LABELS`), alertas de salud que le sirven al cliente (como códigos; las de sync quedan para el operador) y el embudo del CRM (contactos creados en el rango por etapa, en el orden de `CRM_FUNNEL`, y nuevos por día con y sin origen de anuncio). Solo conteos: nunca ids, nombres, teléfonos ni campañas del CRM.
- **0.14.1:** el embudo marca cuántas etapas son el embudo (`CRM_FUNNEL`); las demás (perdidos, recurrentes) van aparte y no entran al acumulado.
- **0.14.2:** `VACHO_PUBLISH_START` por cliente: ningún publish (ni el programado) manda días anteriores. Encontrado en vivo: la tarea diaria volvía a subir meses con otra conversión principal.
- **0.14.3:** el CRM sale `partial` (no `error`) cuando Respond.io funciona y solo falla el Sheet de citas.
- **0.29.1:** boost: si el conjunto de base usa presupuesto total (lifetime), Vacho no lo copia (arrastraría ese total a las fechas nuevas): crea cada conjunto con los mismos ajustes y presupuesto diario, y sin `daily_budget` no ejecuta. Encontrado en vivo.
- **0.29.2:** CRM en Google Sheets: el lector pedía `spreadsheets.readonly` al renovar el login, pero `vacho google-auth` (0.22+) concede `spreadsheets`; Google respondía invalid_scope aunque el login fuera nuevo. Ahora renueva sin pedir alcance. `google-auth` avisa si un `clients/<nombre>.env` tiene su propio refresh token que tapa el nuevo. Encontrado en vivo.
- **0.29.3:** CRM en Google Sheets: ante un 400/404, Vacho dice si falta la hoja (ID o acceso) o la pestaña, con la lista de pestañas y la más parecida, y el mensaje de Google. El rango se envía codificado. Encontrado en vivo (typo en la pestaña).
- **0.29.4:** CRM en Google Sheets: Vacho detecta si la columna de fechas viene en mes/día/año (hoja convertida de .xlsx con región de EE. UU.) o día/mes/año, y lo reporta en `date_order`; `CRM_SHEET_DATE_ORDER` lo fija si la columna es ambigua. Antes se perdían las fechas con día > 12 y las demás se cruzaban. Encontrado en vivo (532 filas sin fecha en el cliente piloto).
- **0.29.5:** el sync del CRM muestra qué pestaña y rango de la hoja leyó (`range`).
- **0.30.0:** CRM en Google Sheets: `CRM_SHEET_RANGE` acepta varias pestañas separadas por `;` (p. ej. un turno por pestaña). Cada una con su encabezado y orden de fechas; una cita repetida (mismo teléfono y fecha) cuenta una vez. El sync muestra filas por pestaña y repetidas descartadas. En el cliente piloto, «AGENDADOS TURNO DÍA» y «SEGUIMIENTO» son pacientes distintos (122 citas de noviembre fuera del embudo).
- **0.31.0:** informe comercial del mes al portal. `vacho informe --file … --month AAAA-MM [--yes]`, la tool `publish_monthly_report` y la skill `informe-comercial`. Prueba en seco por defecto; se rechaza si el HTML trae teléfonos o correos. En el portal sale como desplegable del mes (crowbar-web `POST /api/publish/report`); publicar el mismo mes lo reemplaza.
- **0.31.1:** los errores de sync ya no muestran tokens. Se enmascaran al guardarse en `sync_runs`, al leerse (estado de datos, health) y en los mensajes de las tools; los errores viejos que tenían la URL de Meta con `access_token` se limpian en el próximo sync.
- **0.32.0:** costo por cita por conjunto de Meta, por semana (lunes a domingo, últimas 8), en cada publish (`bookings` en el espacio). Usa el mismo cruce que `get_crm_funnel` (leads por fecha de creación, citas por fecha del registro, origen por nombre); las citas sin origen van aparte. El portal lo muestra con la semana a elegir, 4 semanas acumuladas, cambio contra la semana anterior y aviso de muestra chica (menos de 5 citas).
- **0.33.0:** tablero de atención semanal. `vacho atencion --semanal` (y cada `vacho sync` de un cliente con Respond.io y `SENSITIVE_DATA_AUTH` vigente) calcula, por semana de creación del contacto y solo a nivel equipo: % que responde al primer mensaje automático, derivaciones con mediana y % sobre 1 h, silencios de 24 h con seguimiento (un mensaje nuestro 12 h o más después) y esperas sin respuesta. Guarda solo agregados en `attention_weekly` (sin IDs, agentes ni texto); rellena 4 semanas la primera vez, refresca la semana provisional cada 3 días y la cierra a los 8 días. El publish manda las últimas 8 (`attention`).
- **0.33.1:** costo por cita por conjunto y embudo del CRM: un conjunto renombrado en Meta (p. ej. el «- Copia» de un duplicado) ya no se parte en dos filas; se cruza por el historial de nombres de cada ID y se muestra con su nombre actual. Tablero de atención: «silencios» cuenta contactos (no pausas) que dejaron de contestar 24 h y no agendaron (cruce por teléfono con la hoja), así «seguimiento» mide a cuántos de esos les volvimos a escribir; las semanas calculadas antes se recalculan una vez. Respond.io se lee de a 4 conversaciones a la vez y el avance dice «n de total».
- **0.34.0:** costo por cita agrupable por campaña: el bloque `bookings` lleva `parents` ([conjunto, campaña] según Meta) y las filas siguen de 5 (el portal anterior lo ignora). Si el origen del CRM solo trae campañas, la tabla va por campaña (`level: "campaign"`). `crm_funnel` devuelve `parent` en nivel conjunto o anuncio (`Store.crm_origin_level`).
- **0.35.0:** tablero de atención con recontactos: «recontactados» = contactos a los que les volvimos a escribir 2 h o más después de nuestro último mensaje sin respuesta entre medio (persona o bot); «reactivados» = % de esos que volvió a contestar. Para medir el test de recontacto del mismo día (desde el 14-12-2026). Van en `attention.recontact` aparte de `weeks` (el portal anterior sigue aceptando el bloque); las semanas guardadas sin recontactos se recalculan una vez.
- **0.36.0:** análisis del equipo para la presentación del mes en el portal. `vacho presentacion --file notas.json --month AAAA-MM [--yes]`, la tool `publish_deck_notes` y la skill `presentacion`: 1–2 frases por diapositiva (`numbers`, `daily`, `platforms`, `plan`, `crm`, `attention`, `top`, `next`, máx. 320 caracteres). Prueba en seco por defecto; se rechaza con teléfonos o correos. En el portal (crowbar-web `POST /api/publish/deck`) reemplaza la lectura automática cuando el rango es ese mes completo; notas vacías borran el mes.
- **0.36.1:** guía de conexión para quien conecta por primera vez (`docs/CONECTAR.md`: Meta, GA4, Google Ads y Respond.io, cada clic, errores comunes) y `vacho google-auth --only ga4[,ads,sheets,drive]` para pedirle a Google solo los permisos que se usan (sin `--only`, igual que antes). `/vacho:setup` la sigue; se quitó el developer token de Google Ads (retirado en sept. 2026) y la cuenta de servicio como camino por defecto de GA4. README sin el paso de `gh auth` (el repo ya es público).
- **Pendiente CRM:** «asistidos» desde las pestañas de Admisión (una por sede) cruzando por teléfono, con una regla fija (atención entre el registro y 14 días después de la cita), en vez de un cálculo ad hoc. Hoy la columna «¿PACIENTE ACUDIÓ?» de seguimiento está vacía.
- **Pendiente CRM (cliente piloto):** leer varias pestañas a la vez (p. ej. «AGENDADOS TURNO DÍA» y «SEGUIMIENTO») y quitar duplicados por teléfono, si resultan ser turnos distintos (lo confirma el cliente). Hoja privada en sincronía con solo las columnas que usa Vacho, alimentada desde el archivo del equipo. «CRM» en «¿De qué video vino?» = llegó por Respond.io: el anuncio sale del cruce por teléfono.
- **0.29.0:** vista rápida `campaigns_quick_view` / `/vacho:como-van`: últimos 7, 15 y 30 días lado a lado por campaña, conjunto o anuncio (inversión, resultados, costo por resultado), totales por plataforma y tendencia del costo por resultado (7 días vs 30, ±20%), desde la base local. `last_15d` como rango.
- **0.28.1:** el boost lee la página y su Instagram con el token de la página (Meta no muestra posts ni reels al token de la cuenta publicitaria); los reels de Facebook se convierten de id de video a post (campo del video, `<página>_<id>`, y si no, buscando en los reels y posts recientes de la página). Cuando no encuentra un post, `diagnostics` trae el error de Meta (p. ej. falta `pages_read_engagement`). `per_post=true`: un conjunto por fila, copia de un conjunto ThruPlay (`source_adset_id`), con nombre `Boost {MES} | ThruPlay | {asset} | Q{T}{AAAA} {MES3}` y el presupuesto total repartido en partes iguales. Encontrado en vivo.
- **0.28.0, boost de posts orgánicos:** `launch_meta_boost` / skill `boost-organico` lee la pestaña "Boost orgánico" del tracker (Mes, Objetivo, Nombre de Asset, Red social, Link post), encuentra cada post o reel ya publicado (Facebook: post de la página; Instagram: el reel en las cuentas conectadas, por su código) y crea anuncios que lo usan tal cual (se quedan los likes y comentarios) en el conjunto de boost del mes: copia del boost del mes pasado (ThruPlay/Video Views) con el mes nuevo en el nombre, o uno que se indique. Presupuesto opcional, siempre en pausa, changelog, retoma sin duplicar y no escribe en la pestaña del equipo.
- **0.27.2:** el creativo ya no manda `standard_enhancements` (el paquete de mejoras estándar de Advantage+, obsoleto: Meta rechaza el creativo entero); apaga cada mejora por separado. También se limpia al reusar un creativo viejo. Encontrado en vivo.
- **0.27.1:** si Meta rechaza los anuncios porque la app está en modo desarrollo (subcode 1885183), el lanzamiento para en la primera fila con los pasos para pasarla a Live (privacidad: crowbar.pe/privacidad). Al reintentar, Vacho rehace los creativos que se hicieron en modo desarrollo (Meta no los acepta nunca) y usa el mismo conjunto. El aviso de atribución dice qué pasará cuando el conjunto se crea por el número de WhatsApp. Encontrado en vivo.
- **0.27.0:** el número de WhatsApp se pone **al crear** el conjunto (Meta lo bloquea después, en Ads Manager y en la API). Si el brief pide otro número que el del conjunto origen, Vacho crea el conjunto en vez de copiarlo: misma segmentación, optimización, destino y puja, el número del brief y atribución de 1 día si la del origen ya no se acepta. Si el conjunto del mes ya existe con otro número, la revisión previa da error y `new_adset=true` crea uno nuevo (con la siguiente Wave libre); el viejo queda en pausa para borrarlo a mano y no se vuelve a crear otro al reintentar. Si Meta limita las llamadas a mitad del lanzamiento, para en vez de seguir intentando. Los conjuntos de la cuenta se leen una vez por corrida. Encontrado en vivo.
- **0.26.3:** el lanzamiento no ejecuta si no pudo leer los anuncios que ya hay en Meta (no puede comprobar duplicados); con el límite de llamadas de Meta (código 17) dice cuánto esperar.
- **0.26.2:** el creativo lleva el anuncio completo en `object_story_spec` (video o imagen, primer texto y título, botón de WhatsApp con link `api.whatsapp.com/send`) y las variantes de texto y título en `asset_feed_spec` (opciones de texto). Antes Meta lo rechazaba con "link obligatorio" (subcode 2061015).
- **0.26.1:** piezas desde la biblioteca de medios de la cuenta publicitaria (video o imagen con el mismo nombre que el asset): no se descarga ni se sube nada, va primero que la carpeta local y Drive. Si Meta rechaza una mejora de Advantage+ creative que Vacho apaga (p. ej. `music`), usa el nombre en mayúsculas si Meta lo lista o la saca y reintenta, y avisa cuáles revisar a mano.
- **0.26.0, automejora (aprobada):**
  - **Convención de nombres por cliente:** `naming_suggest` la deduce de los nombres recientes (`Social {MES} AON | Wave{n} | … | Q{T}{AAAA} {MES3}`), `naming_save` la guarda al aprobarla. El nombre de la copia del mes sale solo: mes, trimestre y la siguiente Wave libre.
  - **Revisión previa (`preflight`)** en el dry run del lanzamiento: peso y formato de piezas, atribución del conjunto origen, identidad conectada, número de WhatsApp (tracker, brief y conjunto), brief vs plan, nombres repetidos y fuera de convención. Los errores bloquean la ejecución.
  - **Renombrar en lote** (`rename_meta_objects`) y **auditoría de nombres** (`audit_names`): repetidos, dos meses en un nombre, "- Copia", espacios, fuera de convención; con propuesta de arreglo. Skill `nombres`.
  - **Cambiar títulos o textos de anuncios existentes** (`meta_update_ad_texts`): versión nueva en pausa "<nombre> v2" (recomendado) o cambio de creativo en el mismo anuncio. Skill `editar-anuncios`.
  - **Errores ya arreglados:** `/vacho:errores` dice "ya arreglado en X, actualiza" cuando el error es de una versión anterior al arreglo.
  - **WhatsApp en el brief** (`whatsapp_number`): se pone en el conjunto nuevo cuando la API muestra el número en ese conjunto; si no, avisa que es a mano.
- **0.25.2:** el dry run reconoce el conjunto que ya creó un lanzamiento anterior (archivo de estado del mes) o uno con el nombre planeado, y lo usa en vez de proponer otra copia: muestra lo mismo que hará la ejecución.
- **0.25.1:** los videos se suben por partes a graph-video (como Ads Manager): archivos de 100+ MB ya no dan HTTP 413. Tope 4 GB.
- **0.25.0:** registro local de errores: toda falla de una tool queda en `logs/errors.jsonl` (sin tokens, correos, teléfonos ni valores de argumentos salvo cliente, mes, ids y modos). `vacho_errors` / `/vacho:errores` los agrupa en un bloque para pegar en el chat de desarrollo o en un issue. Copia con ajustes: si Meta rechaza copiar el conjunto por su ventana de atribución, Vacho lo recrea en pausa en la misma campaña con la misma segmentación, optimización, destino y puja, atribución de 1 día después del clic, el nombre y el presupuesto del brief.
- **0.24.3:** si Meta rechaza copiar el conjunto (ajustes que ya no acepta en conjuntos nuevos, como una ventana de atribución vieja), el error dice cómo seguir: duplicar en Ads Manager y guardar el brief con `mode='target'`. La copia se guarda en el estado antes de renombrarla, para no copiar dos veces si algo falla después.
- **0.24.2:** "lo que corre" en el brief son los presupuestos diarios de lo que está prendido ahora (conjuntos ABO activos + campañas CBO activas), no el gasto de la última semana: una pausa de hoy baja la proyección al instante. El gasto de 7 días queda como referencia.
- **0.24.1:** la proyección del brief cuenta lo que la cuenta ya gasta por día (últimos 7 días), no solo el conjunto que se copia; sugiere cuánto cabe con el anterior activo y pausado. Con plan, el tope es el plan (el 3x del origen solo aplica sin plan). Un brief guardado con 0.24.0 no se ejecuta: hay que rehacerlo.
- **0.24.0, brief de implementación (fase 1):** antes de lanzar, `launch_brief` arma un brief prellenado: conjunto que se copiaría (ABO/CBO, objetivo, optimización, presupuesto, si sigue activo; si no lo encuentra por nombre, propone el activo más nuevo), plan de Meta del portal vs gastado en el mes y cuánto cabe por día, identidades de Instagram de la cuenta, números de conversión del tracker y fechas. Pregunta solo lo que cambia. `launch_brief_save` valida (conjunto del cliente, presupuesto solo en copias ABO y hasta 3x el origen, identidades conectadas) y contrasta con el plan: si el mes pasa el plan de Meta en más de 5% no lo guarda sin `over_plan_reason`. `launch_meta_month` sigue el brief: copia ese conjunto con ese nombre, le pone el presupuesto diario (en pausa), usa la fecha de fin y la identidad por fila, y recuerda pausar el conjunto anterior si así se decidió.
- **0.23.2:** el conjunto del lanzamiento se puede elegir: si Vacho no encuentra el del mes pasado por su nombre, lista los 5 más recientes (`adset_candidates`) y se le pasa `source_adset_id` + `adset_name` (copiar ese, con el nombre que use la cuenta) o `target_adset_id` (poner los anuncios en uno que ya existe). Ambos se validan contra la cuenta del cliente.
- **0.23.1:** `/vacho:version` (skill `version` + tool `vacho_version`): versión instalada y si hay una más nueva en GitHub, en una línea. `vacho --version` también lo dice.
- **0.23.0:** `tracker_review_month`: Vacho corrige textos y propone títulos en una pestaña nueva del tracker ("Diciembre 2026 · Vacho") con todo el mes en "Inactivo", el texto original del equipo y el porqué de cada cambio; la pestaña del equipo solo se lee. `read_tracker`, `tracker_note` y `launch_meta_month` aceptan `tab`. Los títulos se suben a Meta como opciones de título. 0.22.3: detecta más copys de salud que preguntan por síntomas.
- **0.22.2:** el tracker ya no pide scopes al renovar el login de Google (evita `invalid_scope`); si falta un permiso, lo dice claro.
- **0.22.1:** las piezas se buscan por nombre (archivo = "Nombre de Asset", sin importar "?" ni tildes): carpeta local del mes, luego la carpeta de Drive "Videos {Mes}" del usuario de google-auth, luego el link del tracker. Avisa de archivos sin fila.
- **0.22.0:** lanzar el mes en Meta desde el tracker del cliente: `read_tracker` revisa copy y links y propone correcciones en "Notas Vacho" (`tracker_note`); `launch_meta_month` / `vacho lanzar` copia el conjunto del mes pasado con el mes en el nombre, baja las piezas de Drive, crea los anuncios siempre en pausa (textos como opciones de texto, botón de WhatsApp, Advantage+ creative apagado) y llena Status, Preview Link y sus columnas en el tracker. `google-auth` pide además editar Sheets y leer Drive. Skill `lanzar-mes`. Probado con simulaciones: la primera corrida real se hace en dry run.
- **0.21.0:** el plan de medios vive en el portal (lo editan el administrador y los analistas; los lectores solo lo ven). Free Roam lo lee en cada corrida con la llave de publicación (`GET /api/publish/plan`, solo lectura) y lo usa como techo por plataforma: manda la cifra más baja; nunca sube por el portal; sin portal usa la última copia. `get_media_plan` muestra los dos. Requiere el portal con `/api/publish/plan` (sin él, Free Roam sigue con sus líneas y lo avisa).
- **0.20.2:** Meta con mensajes y formularios se publica como `messages_leads` ("mensajes y formularios" en el portal) en vez de "resultados". Requiere el portal de 2026-12 (antes lo lee como "resultados").
- **0.20.1:** el borrador de una nota nunca lleva el nombre de la campaña (puede traer nombres de personas): dice su tipo; el nombre queda solo para el operador. La evidencia muestra primero los cambios de la misma campaña. Encontrado en vivo.
- **0.20.0:** notas propuestas: `suggest_notes` / `vacho notes suggest` encuentra quiebres (costo por resultado x2 o /2, inversión que salta o se corta, campañas que arrancan o se detienen con 15%+ de la inversión) y busca la causa en el historial de cambios (Google Ads `change_event`, 30 días; acciones de conversión comparadas en cada sync; actividad de la cuenta de Meta). El usuario aprueba en el chat y `add_notes` las guarda. Skill `notas`. Nunca pide quién hizo el cambio.
- **0.19.1:** las notas aceptan archivos guardados con BOM (Bloc de notas de Windows).
- **0.19.0:** notas del equipo: `notes/<cliente>.txt` (`DESDE..HASTA | texto`, máx. 10 de 600 caracteres) se publican con el espacio y el portal las muestra cuando tocan el rango. Entran al respaldo semanal.
- **0.18.3:** publica `complete_to` (ayer, en la zona horaria del cliente) cuando el último día guardado todavía corre: el portal lo marca como día en curso y lo deja fuera de los rangos rápidos.
- **0.18.2:** la alerta de datos viejos mira el día más lejano que alcanzó un sync bueno: rellenar fechas antiguas ya no parece que la tarea diaria se cortó.
- **0.18.1:** el tipo de campaña ignora valores que no son código (Meta devuelve "Unknown Optimization Goal" a nivel campaña en ABO; manda el del conjunto).
- **0.18.0:** tipo de campaña para el filtro del portal: Meta pide `objective` y `optimization_goal` (si la API los rechaza, el sync sigue sin ellos) y el desglose manda por campaña la optimización con más inversión (CONVERSATIONS, THRUPLAY…) o el objetivo; Google Ads manda el tipo (SEARCH, PERFORMANCE_MAX…). Para el historial de Meta hay que volver a sincronizar el rango.
- **0.17.4:** `vacho sync` acepta también `--from AAAA-MM-DD [--to AAAA-MM-DD]`, igual que `vacho atencion` (equivale a `--range A..B`).
- **0.17.3:** imprimir la configuración ya no muestra credenciales (solo `<set>`); el MCP y el skill de setup prohíben hacer `cat` de un `.env` o mostrar valores de tokens para verificar.
- **0.17.2:** datos sensibles: leer conversaciones exige `SENSITIVE_DATA_AUTH=Quién|AAAA-MM-DD` (autorización escrita del negocio, con fecha de fin). Sin ella o vencida, se detiene antes de leer; con ella, aviso en pantalla y al inicio del reporte, y recordatorio de renovación a 14 días. Toda herramienta futura de bandeja (Messenger/Instagram) usa el mismo control.
- **0.17.1:** `VACHO_PUBLISH_DAYS` y `VACHO_PUBLISH_DETAIL` por cliente: el publish programado usa la misma ventana que el manual (antes volvía a 180 días y cortaba una vista anual).
- **0.17.0:** `vacho atencion`: tiempos de respuesta en Respond.io por agente, turno y día (derivación de la IA → persona, y respuestas posteriores), esperas sin respuesta y las 15 más largas con ID de contacto. Solo lectura; no guarda el texto de los mensajes. Reporte en `reports/atencion/`.
- **0.16.1:** arreglo: publicar pasada la medianoche, antes del sync del día, daba "ayer no hubo inversión" (y sesiones bajas en GA4) porque un día aún no sincronizado contaba como cero. Los chequeos del día corren solo si un sync ya cubrió ayer; si el sync no corre, avisa `datos_viejos`.
- **0.16.0:** `CRM_MARKERS` (días en que cambió el workflow de atención) viaja con el embudo del CRM; el portal muestra la tasa de paso entre etapas, el cuello de botella y su evolución semanal con esas marcas.
- **0.15.0:** Free Roam niega por intención: `negative_words` en el contexto del plan (frase, a nivel campaña, aunque haya gastado poco; nunca si convirtió o trajo contactos en GA4, nunca una palabra protegida) y el reporte sugiere palabras nuevas sin aplicarlas.
- **0.12:** `vacho backup`: zip semanal (domingo 23:00, segunda tarea de `schedule install`) de planes, changelog y reportes, sin credenciales ni base; guarda los últimos 8 en `VACHO_BACKUP_DIR` (una carpeta sincronizada, p. ej. Google Drive).
- **0.11.3:** `vacho freeroam` faltaba en los comandos de terminal (abría el servidor). Test que compara los comandos del CLI con los que despacha `vacho`.
- **0.11.2:** arreglo de fondo: los enums de Google Ads (estado, tipo de campaña, estado del término, categoría de conversión…) llegaban como números a la auditoría y a Free Roam, que los comparaban con texto. Free Roam no veía campañas activas y la auditoría no reconocía términos ya agregados. Test nuevo con filas reales de Google.
- **0.11.1:** modo por línea del plan: `deliver` (gastar el plan) o `efficiency` (mejor CPL, puede no gastarlo todo y lo avisa, con la auditoría para aprovechar el saldo).
- **0.11:** Free Roam gasta el plan (sube hacia el ritmo del plan; el CPL solo frena si algo parece roto) y proyecta el mes; si el presupuesto no es el límite, dice qué explorar. La auditoría agrega hallazgos de escala y siempre propone pruebas para crecer, medidas en citas.
- **0.10.1:** arreglo: Free Roam fallaba con CPL objetivo `since_launch` (leía mal el almacén local). Test nuevo con DuckDB real.
- **0.9, escrituras de keywords en Google Ads:** agregar keywords, negativas (grupo y campaña) y pausar/activar, solo en Search. Opt-in por cliente (`GOOGLE_ADS_ENABLE_WRITES`), dry-run con `validate_only`, confirmación con motivo, 20 por llamada y 50 al día, changelog. Sin presupuestos, pujas ni borrados.

## Antes del primer tester externo: versiones y actualizaciones

Hoy `main` cambia varias veces al día porque desarrollamos en vivo con clientes reales. Un usuario no debería vivir eso.

1. **Dos canales:** `main` = beta (nosotros); rama `estable` = lo que funcionó al menos una semana con clientes reales. El marketplace de los usuarios apunta a `estable`.
2. **Actualización automática:** en la guía de instalación, activar la actualización automática del marketplace `vacho` en `/plugin` → Marketplaces (en marketplaces de terceros viene apagada) y reiniciar Claude al ver el aviso.
3. **Aviso de versión nueva:** `data_status` compara la versión instalada con la última de `estable` y dice "corre /plugin update".
4. **Notas de versión** cortas en español (`CHANGELOG.md`): qué cambió y si hay que hacer algo.
5. **Cuota de Google Ads:** pedir acceso Basic (15 mil operaciones al día) o que cada usuario use su propio proyecto de Google Cloud. Con 10 usuarios en el proyecto de CROWBAR, Explorer (2.880) queda justo.
6. **Verificación de la app de Google (OAuth):** sin ella, los usuarios externos ven "app no verificada".

## Escala y costos (que nada explote)

En orden de urgencia:

1. **Hecho (crowbar-web main b408704):** índice por usuario en KV (`idx:<correo>` con sus espacios). Hoy cada visita al portal lista y lee todos los espacios; con cientos de clientes eso choca con el límite diario de lecturas y listados.
2. **Hecho:** desglose aparte, disperso, con topes y caché de 5 minutos en el navegador.
3. Alertas en Cloudflare al 80 % de cualquier límite diario.
4. Si los desgloses crecen: moverlos a R2 (archivos) y dejar KV solo para índices y llaves.
5. Tokens de Claude: las tools responden con agregados y límites de filas; los skills leen la base local, no la API.
6. Cuotas de API: modelo self-host (cada usuario con su proyecto de Google Cloud y su app de Meta) para que las cuotas no se sumen en una sola cuenta. Si CROWBAR conecta por otros: Google Ads Basic (15 mil operaciones al día) y App Review de Meta.


## Pulido (después de lo técnico)

Primero que todo funcione; después, que se vea bien y sea fácil:

- Abrir Vacho sin PowerShell (pestaña Code de la app de escritorio, o un acceso directo).
- Extensión de Claude Desktop (.mcpb) para instalar sin terminal.
- Ícono del plugin (PNG cuadrado de 512 px en `.claude-plugin/icon.png`) y del acceso directo.
- Guía de instalación con capturas y un video corto.
- Mensajes de error con el paso exacto para resolverlos, en español.

## Después
- Conversiones de WhatsApp a Google Ads (camino A): la web guarda el gclid/wbraid del clic, el botón de WhatsApp abre el chat con un código corto (ref) en el mensaje prellenado, un workflow de Respond.io lo guarda en un campo del contacto y, cuando pasa a Agendado, Vacho sube la conversión offline «Cita agendada» a Google Ads (dry run y «sí»). Complemento: enhanced conversions for leads con teléfono en hash (match más débil). Antes: autorización del cliente, Ley 29733 y políticas de salud de Google; conversión genérica, sin especialidad ni sede.
- CRM universal: conector por hoja de cálculo o CSV con mapeo de columnas a `crm_contacts` / `crm_appointments` (cualquier CRM que exporte a Sheets o Excel). Plantilla estándar de agendados (una sola hoja en el Drive del cliente, solo lectura para nosotros). Agregar `monto` al estándar para ROAS real. Conectores nativos (Kommo, HubSpot, GoHighLevel) solo cuando un cliente lo pida.
- CRM universal: conector por hoja de cálculo o CSV con mapeo de columnas a `crm_contacts` / `crm_appointments` (cualquier CRM que exporte a Sheets o Excel). Plantilla estándar de agendados (idea del responsable de la cuenta: una sola hoja en el Drive del cliente, solo lectura para nosotros). Agregar `monto` al estándar para ROAS real. Conectores nativos (Kommo, HubSpot, GoHighLevel) solo cuando un cliente lo pida.

- **Conector MCP alojado de solo lectura (con 3–5 clientes):** la cuenta del portal en crowbar.pe es también la llave para que el Claude del cliente consulte, sin instalar nada, los datos que ya publicamos (conciliados: Ads, GA4, CRM). Solo lectura, sin credenciales de sus plataformas ni escrituras, con los mismos permisos por espacio del portal. Para clientes con equipo in-house que ya usan Claude: obtienen el análisis libre sin perder la "versión oficial" de los números, que sigue viviendo en CROWBAR.
- **Vacho siempre prendido:** si Free Roam maneja 3+ clientes, depender de que la PC esté prendida a las 7am es frágil. Opciones: mini PC siempre prendida o servidor pequeño (los tokens dejarían la PC: discutir antes). Mientras tanto, cada campaña con Free Roam lleva una regla automática de Google Ads que la pausa al llegar al plan del mes (red de seguridad que no depende de la PC).
- Un solo comando para actualizar plugin + comando de terminal + tarea programada (hoy son tres pasos).
- Google Ads por API más allá de keywords (presupuesto con tope ±20%, pujas): solo si hace falta, con los mismos guardrails.
- Definición de lead por cliente (qué acciones cuentan) configurable en su perfil.
- TikTok Ads como cuarta fuente.
- Plantilla de Power BI sobre los exportes.
- Solo si 2 o 3 usuarios lo piden después de usarlo: conexión alojada tipo Metricool ("Conectar con Meta" en la web), que exige App Review de Meta, verificación de Google y guardar tokens de terceros.
