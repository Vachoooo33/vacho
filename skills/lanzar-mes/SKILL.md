---
name: lanzar-mes
description: Implementa el mes de Meta desde el tracker del cliente (Google Sheet de piezas): revisa copy y links, corrige textos y títulos en una pestaña nueva del mes (todo en Inactivo), copia el conjunto del mes pasado con el nombre del mes y crea los anuncios siempre en pausa con sus textos y botón de WhatsApp. Úsala cuando pidan "implementa diciembre", "sube los anuncios del mes", "revisa el tracker" o "lanza las piezas nuevas". EN: launches the month on Meta from the client's tracker sheet: reviews copy and links, writes fixes to a new tab, copies last month's ad set and creates the ads, always paused. Use for "launch December", "upload this month's ads" or "review the tracker".
argument-hint: "[cliente] [AAAA-MM]"
---

Responde en el idioma del usuario (español o inglés). Reply in the user's language (Spanish or English).

**Antes de recomendar mensajes, flujos o atención (0.44):** llama a `get_client_context`. Di en una línea qué dice la ficha sobre quién responde primero (persona, bot o agente de IA), sus reglas y los flujos que ya existen, y qué no dice. Si `missing_conversation` no está vacío, pregunta antes de proponer textos u ofrece `/vacho:contexto`. Nunca asumas que no hay un bot o una automatización porque los datos no la muestran.

**Antes del brief (0.41):** si el cliente tiene CRM, corre primero `/vacho:costo-real` del mes pasado: qué conjunto copiar, subir o revisar sale de los resultados reales que trajo (ventas, visitas, inscritos…), no de las conversaciones.

# Lanzar el mes desde el tracker

Argumentos: `$ARGUMENTS`. Cliente (si hay varios, pregunta) y mes (por defecto el actual).

Vacho nunca activa anuncios: todo queda en pausa y una persona los prende en Ads Manager después de ver las vistas previas.

**Permisos primero (0.61).** Antes de leer el tracker o subir piezas, `launch_access`. Si no está `ready`, da solo lo que falta: el link y los pasos, uno por uno, y espera. Una página de otro portafolio se comparte, nunca se mueve.

**Reglas y estilo (0.61).** `launch_rules` con el `adset_id` del mes pasado: reglas del cliente, cómo escribían (partes que iban siempre, un texto modelo), títulos usados y el saludo de WhatsApp. Escribe los textos nuevos con esa forma. Si el cliente no tiene reglas, pregunta una sola vez: «¿Hay algo que tus textos siempre deban decir, o nunca? ¿Tu equipo reconoce el anuncio por el título?». Repite lo que entendiste en una línea y guárdalo con su «sí».

**Parar.** Si el usuario dice «para» mientras corre, llama a `launch_stop` enseguida.

0. **Propuesta del mes (0.54).** Si el usuario aprobó «armar el mes» (`objectives_plan_match` → `save_month_proposal`), llama primero a `launch_meta_structure` (dry run):
   - `ask` → pregúntalo (p. ej. qué línea de Meta arma, si hay varias; o que primero arme el mes). Si no hay propuesta, sigue como siempre (copia).
   - `match: true` → el conjunto del mes pasado ya es lo aprobado: sigue con el paso 1 y el brief en modo copia.
   - `match: false` → muestra `plan` como planner: campaña nueva (objetivo), conjunto (destino, optimización, presupuesto diario × días, segmentación copiada de dónde), y qué dijo Meta en `meta_check` (✓, o el error con su `fix`) y el laboratorio (`proposal.lab`). Si trae `missing`, pide eso primero (número de WhatsApp, píxel o país). Propón nombres de campaña y conjunto siguiendo cómo nombra la cuenta (`campaign_name`, `adset_name`).
   - Pregunta: "¿Creo esta campaña y este conjunto en pausa?". Con el sí: `dry_run=false`, `confirm=true` y una razón. Queda como el conjunto del mes: los pasos de abajo ponen ahí los anuncios, con el botón de su destino (WhatsApp, o la web con `META_LAUNCH_LINK`). Para Messenger, Instagram Direct o formularios, los anuncios se arman por ahora en Ads Manager.
   - **Cliente con historial vs de cero** (`client_kind`). Con historial: muestra `audience_found.en_palabras` («Encontré esta audiencia: Lima +10 km · 25–45 · mujeres · Advantage+ audiencia prendido») y pregunta **«¿Sigue esta o quieres otra?»**, también cuando `match` es verdadero. Si quiere otra, arma la nueva en palabras (abajo) y pásala en `audience`: sale un conjunto nuevo. Si trae `audience_found.vs_saved` (no coincide con el público guardado del negocio), dilo y pregunta cuál manda. De cero con `suggested_audience` (su público guardado): propónlo y úsalo con su «sí». De cero (no hay conjunto que copiar): pregunta a quién le habla, en palabras («mujeres de 25 a 45 en Lima que les interesa el yoga»), y muéstralo con `meta_audience_preview` antes de usarlo: lugares e intereses que encontró Meta (con `alternatives` y `not_found`), edades, género y el tamaño estimado. Con su OK, pásalo como `audience` a `launch_meta_structure`. También sirve para un cliente con historial que quiere otra audiencia a propósito. Nunca por salud, religión, política u orientación.
   - **Advantage+ audiencia.** Di siempre si va prendido o apagado (`audience_used`). Si trae `advantage_ask`, pregunta en dos líneas: prendido, Meta toma edades, género e intereses como sugerencias y puede salir de ahí (buenos números de plataforma con gente fuera del target); apagado, respeta todo al pie de la letra, con menos alcance y a veces más costo. Pasa la respuesta en `advantage_audience`. Si el equipo siempre lo quiere igual para ese cliente, ofrece dejarlo en su perfil (`META_ADVANTAGE_AUDIENCE=false` o `true`, en Bloc de notas) para no preguntar cada mes. Lee los `warnings` (p. ej. edades que con Advantage+ son solo sugerencia).
   - Si la propuesta tiene varias líneas de Meta, se arma una por vez (`line`) y el tracker necesita la columna «Línea» con el número de cada fila (vacía = 1); `launch_meta_month` lleva el mismo `line`.
1. `read_tracker` del mes. Sin Google Sheet, el tracker puede ser un CSV en la PC (`trackers/<cliente>.csv`; `vacho lanzar --client X --ejemplo` crea uno para llenar, y en un perfil de laboratorio viene con dos filas e imágenes de prueba). Muestra una tabla corta: fila, asset, cuántos textos, problemas.
2. Revisa tú el copy de cada fila, además de los avisos de Vacho:
   - erratas y textos repetidos;
   - copy sensible en salud: preguntas que dan a entender que sabes la condición de la persona ("¿Te duele…?", "tu lesión"), antes/después, promesas ("cura", "garantizado"). Propón una versión que hable del tema y no de la persona ("Dolor de hombro al dormir: cuándo revisarlo");
   - filas sin copy o sin pieza: no se pueden subir. Las piezas se buscan por nombre en la biblioteca de medios de la cuenta (lo más rápido: el equipo sube ahí el video con el nombre del tracker), luego en la carpeta local y en Drive.
3. Corrige tú el copy en una pestaña nueva, sin tocar la del equipo:
   - Básate en el texto del equipo: misma idea, tono y emojis. Arregla erratas, quita repetidos y pasa a tercera persona lo sensible.
   - Propón títulos (hasta 5, unos 40 caracteres, sin promesas ni preguntas sobre la condición de la persona).
   - Muestra una tabla corta: fila, texto original, texto corregido y por qué.
   - Llama a `tracker_review_month` con una entrada por fila cambiada (`texts`, `titles`, `why`). Crea la pestaña "<Mes> <AAAA> · Vacho" con todo el mes en "Inactivo"; las filas sin cambios se copian igual. Para rehacerla: `replace=true`.
   - Si el usuario prefiere no crear pestaña, deja las propuestas en "Notas Vacho" con `tracker_note`.
   - Las filas sin copy quedan como están: avisa que el equipo debe escribirlas.
4. **Brief de implementación.** `launch_brief` del mes (con `tab` si hay pestaña de Vacho). Muéstralo corto, como un planner:
   - estructura: conjunto que se copia (ABO/CBO, objetivo, optimización, presupuesto, si sigue activo) y nombre nuevo propuesto siguiendo cómo nombra la cuenta;
   - presupuesto: plan de Meta del portal, gastado en el mes, lo que cabe por día y el sugerido; la proyección si se copia igual;
   - identidades (cuentas de Instagram) y número de conversión del tracker; fechas.
   Haz **solo** las preguntas de `questions` (3 o 4), nunca un formulario. Si el usuario da un número de WhatsApp de destino, va en `whatsapp_number`: Meta bloquea el número una vez creado el conjunto, así que Vacho lo pone al crearlo (lo crea en vez de copiarlo si el origen manda a otro número). Si el conjunto del mes ya existe con otro número, `preflight` da error: ofrece `new_adset=true` (crea uno nuevo; el viejo queda en pausa para que el usuario lo borre en Ads Manager). Con las respuestas, `launch_brief_save`. Si dice que pasa el plan, ofrece bajar el presupuesto o pausar el conjunto anterior; `over_plan_reason` solo si el usuario decide pasarse y dice por qué.
   Campaña nueva desde cero: sale de la propuesta del mes (paso 0). Si no hay propuesta, se arma en Ads Manager y Vacho sube los anuncios con `target_adset_id`.
5. `launch_meta_month` con `dry_run=true`. Lee primero `preflight` (pieza, atribución, identidad, WhatsApp, plan, nombres): los `error` bloquean la ejecución; explica los `warn` en una línea cada uno y `tab="<pestaña de Vacho>"` si se creó. Muestra:
   - el conjunto que se copia y su nombre nuevo (o el que ya existe);
   - los anuncios que se crearán y los que se saltan (ya existen en Meta, sin copy, sin link).
   - Si no hay brief y no encontró el conjunto del mes pasado, muestra `adset_candidates` y pregunta cuál copiar. Propón un nombre nuevo siguiendo cómo nombra la cuenta (mes, ola o "Wave", trimestre) y vuelve a correr con `source_adset_id` + `adset_name`. Si el equipo ya armó el conjunto del mes, usa `target_adset_id`.
   - Si `last_month_style` o los avisos dicen que a un texto le falta algo que siempre iba (sede, vigencia, condiciones…), propón la línea que falta antes de seguir.
   - **Ensayo con Meta (0.61):** vuelve a llamar con `rehearse=true`. Meta revisa el conjunto y cada creativo sin crear nada. Di en una línea qué pasó, qué falla (con su arreglo) y qué no pudo revisar (`not_covered`: piezas sin subir). No pidas el «sí» con fallas abiertas.
6. Pregunta: "¿Creo estos N anuncios en pausa en «nombre del conjunto»?". Con el sí, llama con `dry_run=false`, `confirm=true` y una razón corta ("Implementación diciembre").
7. Al terminar: lista de anuncios creados con su vista previa, lo que falta (video aún procesándose: vuelve a correr en unos minutos; filas con errores) y recuerda que hay que revisarlos y activarlos en Ads Manager. Muestra `comparison` en una línea («misma configuración que el mes pasado», o solo lo que cambió). Si trae `stopped`, di cuántos faltan y que al repetirlo sigue donde quedó. Para revisar: la vista previa o preguntarte a ti, no el editor de Ads Manager (crea un borrador encima). Si hay fechas para prender o pausar, ofrece `meta_schedule_status`. Di que el tracker ya tiene Status, Preview Link y las notas.
