---
name: presentacion
description: Escribe el análisis del equipo para la presentación del mes de un cliente en el portal de CROWBAR (1–2 frases por diapositiva) y lo publica. Úsala cuando pidan "el análisis de la presentación", "las frases de las diapositivas", "próximos pasos del mes" o "sube el análisis de noviembre a la presentación". EN: writes the team's analysis for the client's monthly presentation in the portal (1–2 sentences per slide) and publishes it. Use for "presentation analysis", "slide notes" or "next steps for the month".
argument-hint: "[cliente] [AAAA-MM]"
---

Responde en el idioma del usuario (español o inglés). Reply in the user's language (Spanish or English).

# Análisis de la presentación del mes

Argumentos: `$ARGUMENTS`. Cliente (si hay varios, pregunta) y mes `AAAA-MM` (por defecto, el mes pasado).

El portal arma la presentación solo y pone una «Lectura automática» por diapositiva. Esto la reemplaza por el criterio del equipo cuando el cliente abre ese mes calendario completo.

1. `data_status` (si el último día tiene más de 2 días, ofrece `sync_data`). Lee el mes con los datos guardados: inversión, resultados y costo por plataforma contra el mes anterior, días, plan, `crm_funnel` (cuello de botella), `get_real_cost` del mes (costo por resultado final de cada conjunto), atención, campañas con más inversión y anuncios con mejor y peor costo por resultado.
2. Escribe 1–2 frases simples por diapositiva, solo las que tengan algo que decir. Claves:
   - `numbers`: el periodo en 3 números (qué pasó y por qué).
   - `daily`: resultados por día (picos, caídas, cambios).
   - `platforms`: qué aportó cada plataforma, en su propia unidad.
   - `plan`: ritmo contra el plan del mes.
   - `crm`: dónde se pierden los contactos.
   - `real`: costo real por conjunto (con las palabras del negocio de `stage_names`): cuál convierte mejor, cuál gastó sin resultados, y si el mes todavía madura.
   - `attention`: cómo respondió el equipo.
   - `top`: campañas con más inversión.
   - `ads`: qué anuncios funcionaron y cuáles revisar (la diapositiva trae un recuadro para pegar cada pieza).
   - `next`: próximos pasos (salen en la diapositiva de cierre, «Lo que pasó y lo que sigue»).
   Máximo 320 caracteres cada una. Lenguaje para el cliente: causa y efecto, sin jerga, cada cifra de los datos guardados.
3. Muestra el texto al usuario y ajusta lo que pida.
4. `publish_deck_notes` con `dry_run=True`. Si salen `errors` (teléfonos, correos, textos largos, claves desconocidas), corrige y repite. Nunca los saltes.
5. Con el OK explícito del usuario: `publish_deck_notes` con `dry_run=False` y `confirm=True`. Dile que en el portal, con el rango «Mes pasado» (o ese mes con fechas personalizadas), «Presentación» ya muestra «Análisis del equipo».

Reglas:
- Solo agregados. Nunca nombres, teléfonos ni correos de clientes finales, ni nombres de personas del equipo.
- Uno por mes: volver a publicar el mismo mes lo reemplaza. Avísalo antes. `notes` vacío borra el análisis de ese mes.
- El espacio del cliente tiene que estar publicado (`publish_report`) antes.
- CLI equivalente: guarda las frases en `presentacion/<cliente>_<AAAA-MM>.json` y corre `vacho presentacion --client <cliente> --month AAAA-MM --file presentacion/<archivo>.json` (revisa) y luego lo mismo con `--yes` (envía).
