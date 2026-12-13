---
name: informe-comercial
description: Arma el informe comercial del mes de un cliente (análisis completo en HTML con la marca CROWBAR) y lo publica en su espacio del portal, donde sale como desplegable del mes. Úsala cuando pidan "el informe del mes", "informe comercial", "sube el informe de noviembre al portal" o "publica el análisis del mes". EN: builds the client's monthly business report (full HTML analysis) and publishes it to their portal space. Use for "monthly report", "business report" or "publish the November report".
argument-hint: "[cliente] [AAAA-MM]"
---

Responde en el idioma del usuario (español o inglés). Reply in the user's language (Spanish or English).

**Antes de recomendar mensajes, flujos o atención (0.44):** llama a `get_client_context`. Di en una línea qué dice la ficha sobre quién responde primero (persona, bot o agente de IA), sus reglas y los flujos que ya existen, y qué no dice. Si `missing_conversation` no está vacío, pregunta antes de proponer textos u ofrece `/vacho:contexto`. Nunca asumas que no hay un bot o una automatización porque los datos no la muestran.

# Informe comercial del mes

Argumentos: `$ARGUMENTS`. Cliente (si hay varios, pregunta) y mes `AAAA-MM` (por defecto, el mes pasado).

1. Si ya existe un análisis del mes aprobado por el usuario (un artifact o un HTML suyo), úsalo tal cual: no lo reescribas.
2. Si no existe: `data_status` (si el último día tiene más de 2 días, ofrece `sync_data`), luego arma el análisis con los datos guardados (inversión, resultados, embudo del CRM, costo por agendado y por paciente, hallazgos y acciones). Marca CROWBAR: papel #F2EFE8, tinta #0F0F0F, oliva #4D6040, Barlow Condensed para títulos, Inter para el texto y JetBrains Mono para los datos. Cada cifra con su fuente y su n.
3. Guárdalo como **un solo archivo** `informes/<cliente>_<AAAA-MM>.html` en la carpeta de Vacho: debe empezar con `<!DOCTYPE html>`, pesar menos de 3 MB y no cargar nada externo salvo Google Fonts (en el portal todo lo demás se bloquea).
4. `publish_monthly_report` con `dry_run=True`. Muestra el resumen: mes, título, tamaño y avisos.
5. Si salen `errors` (teléfonos, correos, no es HTML completo), corrige el archivo y vuelve al paso 4. Nunca los saltes.
6. Con el OK explícito del usuario: `publish_monthly_report` con `dry_run=False` y `confirm=True`. Dile que ya está en su espacio del portal, en la casilla "Informe comercial", como desplegable del mes.

Reglas:
- Solo agregados. Nunca nombres, teléfonos ni correos de clientes finales, ni el texto de conversaciones.
- Un informe por mes: volver a publicar el mismo mes reemplaza el anterior. Avísalo antes.
- El espacio del cliente tiene que estar publicado (`publish_report`) antes de subir el informe.
- CLI equivalente: `vacho informe --client <cliente> --month AAAA-MM --file informes/<archivo>.html` (revisa) y luego lo mismo con `--yes` (envía).
