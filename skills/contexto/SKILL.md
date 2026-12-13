---
name: contexto
description: Arma o actualiza la ficha de contexto de un cliente (qué vende, cómo llega el cliente, quién responde primero —una persona, un bot o un agente de IA—, las reglas de la conversación, los flujos que ya existen, qué cuenta como resultado y las restricciones) para que Claude no recomiende mensajes o flujos a ciegas. Úsala cuando pidan "/vacho:contexto", "arma la ficha del cliente", "anota que el WhatsApp lo atiende un bot", "actualiza el contexto" o cuando otra skill encuentre la ficha vacía. EN: builds or updates a client's context file (what it sells, who answers first —person, bot or AI agent—, conversation rules, existing flows, what counts as a result, restrictions) so Claude never recommends messages or flows blind. Use for "client context", "note that an AI agent answers WhatsApp" or "update the context".
argument-hint: "[cliente]"
---

Responde en el idioma del usuario (español o inglés). Reply in the user's language (Spanish or English).

# Ficha de contexto del cliente

Argumentos: `$ARGUMENTS`. Cliente (si hay varios, pregunta).

Los datos de anuncios y del CRM dicen qué pasó, no cómo responde el negocio. Esta ficha llena ese hueco: vive solo en la PC del usuario (`clients/<cliente>.contexto.md`) y sirve para cualquier negocio.

1. `get_client_context`. Si existe, muestra en 3–6 líneas lo que ya dice y qué secciones faltan (`missing`, con sus `titles`). Empieza por `missing_conversation`: quién responde primero, sus reglas y los flujos que ya existen.
2. Pregunta lo que falta en **tandas cortas de 2 o 3 preguntas**, nunca un formulario entero. Primero:
   - ¿Quién responde el primer mensaje: una persona, un bot o un agente de IA? ¿Cómo se llama y en qué herramienta vive? ¿Cuándo pasa a una persona?
   - ¿Qué reglas sigue: tú o usted, qué pregunta primero, cuántas preguntas por mensaje, qué no se dice?
   - ¿Qué flujos automáticos ya existen (recontactos, asignaciones, etiquetas) y cuáles están en borrador?
   Si el usuario tiene a mano el prompt del agente o la lista de flujos, resúmelos en reglas cortas; no copies el prompt entero.
3. Con las respuestas, redacta cada sección en frases cortas, como hechos y reglas. Muéstrale el borrador sección por sección.
4. Con su "sí", `save_client_context` solo con las secciones aprobadas, palabra por palabra si corrigió algo. Por defecto cambia solo esas secciones; el archivo anterior queda como `.bak`.
5. Si el usuario quiere ejemplos de cómo se ve una ficha, muéstrale los de `docs/CONTEXTO.md` (salud con agente de IA, tienda sin bot, academia), adaptados a su tipo de negocio.
6. Cierra en una línea: qué quedó guardado, qué falta y que puede editar el archivo a mano (`vacho contexto --crear` crea la plantilla si no existe).

Reglas:
- Nunca credenciales (tokens, llaves, contraseñas): si alguien pega una, no la guardes y dile que la revoque.
- Nunca datos personales de clientes finales (nombres, teléfonos, conversaciones). El número de WhatsApp del negocio sí puede ir.
- No inventes: si el usuario no sabe algo, deja la sección vacía.
