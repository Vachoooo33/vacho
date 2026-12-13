---
name: boost-organico
description: Promociona en Meta los posts orgánicos del mes (pestaña "Boost orgánico" del tracker): cada fila es un post o reel ya publicado en la página o en Instagram que se usa tal cual (con sus likes y comentarios) en el conjunto de boost del mes (Video Views), siempre en pausa. Úsala cuando pidan "boost orgánico", "promociona los posts del mes", "jala de muro" o "/boost-organico". EN: boosts the month's organic posts and reels on Meta from the tracker's "Boost orgánico" tab, as they are, always paused. Use for "boost the organic posts", "promote this month's posts" or "organic boost".
argument-hint: "[cliente] [mes AAAA-MM]"
---

Responde en el idioma del usuario (español o inglés). Reply in the user's language (Spanish or English).

# Boost de posts orgánicos

1. `launch_meta_boost` con `dry_run=true` (mes y cliente). Muestra por fila:
   - el post encontrado (Facebook: id del post de la página; Instagram: el reel en la cuenta conectada) o por qué no (link de otra cuenta, link `share/` que no abre: pide el link completo `facebook.com/reel/<número>`);
   - el nombre del anuncio (el de la pestaña; si el mismo nombre está en Facebook e Instagram, se le agrega " - FB" / " - IG");
   - el conjunto: copia del boost del mes pasado con el mes nuevo en el nombre, o uno que ya existe. Si no lo encuentra, ofrece `adset_candidates`.
   Si no encuentra posts, lee `diagnostics`: es el error de Meta (p. ej. falta el permiso `pages_read_engagement` o `instagram_basic` en el token, o la página no está asignada al usuario de Vacho). Explícalo en una línea con qué hacer.
   Si la campaña del mes pasado tiene **un conjunto por post**, usa `per_post=true` con `source_adset_id` de uno de esos conjuntos (ThruPlay): crea un conjunto por fila con `adset_template` (por defecto `Boost {MES} | ThruPlay | {asset} | Q{T}{AAAA} {MES3}`) y `daily_budget` es el total, repartido en partes iguales.
2. Pregunta solo lo que falta: presupuesto diario (`daily_budget`, si no se queda el del conjunto copiado; contrástalo con el plan del portal) y las filas con problema.
3. Con el "sí" del usuario: `dry_run=false, confirm=true, reason`. Todo queda en pausa; Vacho no escribe en la pestaña del equipo.
4. Entrega la tabla de previews y recuerda: revisar los previews, que el objetivo del conjunto sea el de la pestaña (Video Views → ThruPlay) y prender en Ads Manager.

Si Meta corta (límite de llamadas, app en desarrollo), se reintenta igual: Vacho sigue donde quedó sin duplicar.
