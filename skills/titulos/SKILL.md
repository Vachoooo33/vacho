---
name: titulos
description: Revisa y mejora los títulos y descripciones de los anuncios de búsqueda (RSA) de Google Ads por la API, sin controlar el navegador: lee la calificación de Google de cada texto (Mejor, Bueno, Bajo), propone reemplazos solo donde hace falta, los valida con Google en un dry run y los cambia con el "sí" del usuario, con deshacer. Úsala cuando pidan "/vacho:titulos", "mejora los títulos", "sube la fuerza del anuncio a Excelente", "cambia las descripciones" o "revisa los anuncios de Search". EN: reviews and improves Google Ads responsive search ad headlines and descriptions through the API, not the browser: Google's rating per text, replacements only where needed, a dry run Google validates, change on the user's yes, with undo. Use for "improve the headlines", "get ad strength to Excellent" or "review the Search ads".
argument-hint: "[cliente] [campaña o grupo]"
---

Responde en el idioma del usuario (español o inglés). Reply in the user's language (Spanish or English).

# Títulos y descripciones de Search (RSA)

Argumentos: `$ARGUMENTS`. Cliente: si hay varios, pregunta. Todo va por las herramientas de Vacho: **no abras Google Ads en el navegador ni controles la pantalla** para esto (cuesta muchos más créditos y se salta las protecciones).

1. **Contexto.** `get_client_context` del cliente: qué vende, a quién, qué cuenta como resultado, palabras que no se usan. Si es salud, finanzas u otro sector regulado, ten presentes sus políticas de anuncios (sin promesas de cura ni garantías, sin datos personales).
2. **Leer.** `google_ads_ad_texts` (toda la cuenta, una campaña o un grupo). Resume en 3–5 líneas: cuántos anuncios, su fuerza, cuáles tienen más impresiones, y para cada uno lo que dice `advice`: textos «Bajo», repetidos, espacios libres, limitados por políticas, **keywords del grupo que no aparecen en ningún título**, keywords con relevancia del anuncio «por debajo del promedio» y lo que Google pide agregar. La fuerza del anuncio es una guía de variedad, **no un resultado**: dilo si el usuario pide "Excelente" como meta.
3. **Proponer**, empezando por el anuncio con más impresiones:
   - reemplaza solo los textos «Bajo», los repetidos o casi iguales y los limitados por políticas; llena espacios libres (hasta 15 títulos y 4 descripciones);
   - usa las keywords con más impresiones que ningún título menciona (`keywords_missing_in_headlines`): es lo que más mueve la fuerza y la relevancia del anuncio;
   - **conserva los «Mejor» y «Bueno»**; «Aprendiendo» todavía no tiene veredicto: no lo toques salvo que esté repetido;
   - títulos de hasta 30 caracteres, descripciones de hasta 90; variedad real (servicio, beneficio, prueba, llamada a la acción, ubicación, marca), no el mismo título con otras palabras;
   - fija (pin) solo lo obligatorio (marca, aviso legal);
   - máximo 5 títulos y 2 descripciones por anuncio en cada paso.
   Muestra una tabla **antes → después** con el motivo de cada cambio.
4. **Dry run.** `google_ads_update_ad_texts` con la lista completa que tendrá el anuncio y `dry_run=true`: Google valida largos y políticas sin cambiar nada. Si Google rechaza un texto, reescríbelo y repite.
5. **Ejecutar** solo con su "sí": `dry_run=false`, `confirm=true` y un motivo corto. Se ejecutan **exactamente** los textos aprobados: si quieres cambiar algo, aunque sea una palabra, muestra la tabla otra vez y pide un nuevo "sí". La API no califica borradores: la fuerza se calcula después de guardar, así que no prometas «Excelente» antes. Muestra lo que quedó (`verified_after`) y guarda el `undo` en tu respuesta: para volver atrás se usa la misma herramienta con esos textos.
6. **Cierre.** Google revisa el anuncio otra vez (unas horas) y recalcula la fuerza solo. Propón revisar en 2–3 semanas con `google_ads_ad_texts` y juzgar por CTR, conversiones y el resultado del negocio (contactos, citas, ventas), no por la etiqueta de fuerza.

Si la herramienta de escritura no aparece, el cliente no tiene `GOOGLE_ADS_ENABLE_WRITES=true` en su perfil: entrega la tabla para aplicarla a mano y dilo.
