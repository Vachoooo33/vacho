---
name: notas
description: Propone notas del equipo para el portal del cliente a partir de los quiebres en los datos (costo por resultado x2 o /2, inversión que salta o se corta, campañas que arrancan o se detienen) y del historial de cambios de Google Ads y Meta; el usuario solo aprueba. Úsala cuando pidan "revisa si hay notas nuevas", "qué cambió", "explica este salto en el portal" o notas para un cliente. EN: proposes team notes for the client portal from breaks in the data and the account change history; the user only approves. Use for "any new notes?", "what changed?" or "explain this jump".
argument-hint: "[cliente] [días]"
---

Responde en el idioma del usuario (español o inglés). Reply in the user's language (Spanish or English).

# Notas del equipo

Argumentos: `$ARGUMENTS`. Cliente (si hay varios, pregunta) y días a revisar (por defecto 60).

El objetivo es que el usuario no escriba: tú encuentras el quiebre, buscas la causa y redactas; él solo dice sí, no o "cambia esto".

1. `data_status`: si el último día guardado tiene más de 2 días, ofrece `sync_data` antes.
2. `suggest_notes` con el cliente y los días.
3. Si no hay sugerencias, dilo en una línea y termina.
4. Muestra cada sugerencia, numerada y corta:
   - **Qué pasó**: el borrador con sus números.
   - **Causa probable**: tu lectura de `evidence` en palabras simples (un presupuesto que subió, una acción de conversión que dejó de contar, una campaña nueva…). Si `needs_reason` es true, di que en las cuentas no se ve la causa (`why_no_evidence`) y haz **una** pregunta concreta ("¿el 25/11 pasó algo fuera de las cuentas: promo, cambio en el equipo, en la web?").
   - **Nota propuesta**: la línea final, en el formato `AAAA-MM-DD.. | texto`, con el qué y el porqué en una o dos frases que entienda el cliente. Sin nombres de personas, sin datos personales de clientes finales, sin jerga de API (nada de `update_campaign_budget`).
5. Pregunta cuáles guardar: "¿Guardo la 1 y la 3?". Acepta "todas", "ninguna", números o correcciones.
6. `add_notes` solo con las líneas aprobadas, palabra por palabra. Si el usuario corrigió una, usa su versión.
7. Ofrece publicar: `publish_report` con `dry_run=True`, muestra que `notes` subió y, con su OK, `dry_run=False`.

Reglas:
- Nunca guardes ni publiques una nota sin aprobación explícita en esta conversación.
- Google Ads guarda solo 30 días de historial de cambios: para quiebres más viejos la causa la tiene que dar el usuario.
- Las acciones de conversión se comparan entre syncs: el cambio sale "entre el día X y el Y". Si el quiebre cae en ese tramo, es la causa más probable.
- Si `history` trae un error de permisos de Meta, dilo una vez y sigue con lo demás.
