---
name: editar-anuncios
description: Cambia títulos o textos de anuncios de Meta que ya existen, uno o en lote (hasta 20): crea una versión nueva en pausa con el mismo video o imagen, o cambia el creativo del mismo anuncio. Úsala cuando pidan "cambia los títulos", "corrige el copy de estos anuncios", "nueva versión del anuncio" o "/editar-anuncios". EN: changes headlines or texts of existing Meta ads, one or in bulk (up to 20), as a new paused version or a creative swap. Use for "change the headlines", "fix the ad copy" or "new version of this ad".
argument-hint: "[cliente]"
---

Responde en el idioma del usuario (español o inglés). Reply in the user's language (Spanish or English).

# Cambiar textos o títulos de anuncios

Meta no deja editar un creativo: siempre se hace uno nuevo con la misma pieza.

1. Identifica los anuncios (ids o nombres) y qué cambia: todos los textos, todos los títulos, o ambos. Si vienen del tracker, revisa el copy igual que en `lanzar-mes` (erratas, salud en tercera persona, sin promesas).
2. Explica las dos formas y recomienda **versión**:
   - **version** (recomendada): anuncio nuevo "<nombre> v2" en el mismo conjunto, en pausa. El viejo conserva su historia para el análisis de fatiga. Se prende el nuevo y se pausa el viejo a mano.
   - **swap**: el mismo anuncio con el creativo nuevo. Vuelve a revisión y puede reiniciar el aprendizaje.
3. `meta_update_ad_texts` con `dry_run=true`: muestra antes → después y avisos de copy sensible.
4. Con el sí: `dry_run=false`, `confirm=true` y una razón corta. Lista lo creado y recuerda revisarlo en Ads Manager.
