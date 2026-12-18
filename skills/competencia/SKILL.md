---
name: competencia
description: Análisis de competencia con las bibliotecas de anuncios. Arma la lista de competidores del cliente, da los links a sus anuncios activos (Meta Ad Library, Google Ads Transparency Center), registra lo que se ve en cada página y lo compara con los anuncios propios para proponer pruebas creativas. Úsala cuando pidan "/competencia", "qué está haciendo la competencia", "revisa los anuncios de X", "biblioteca de anuncios", "analiza a nuestros competidores". EN: competitor ad analysis from the ad libraries; links, structured notes and creative tests. Use for "competitor ads", "ad library", "what are competitors running".
argument-hint: "[cliente] [competidor]"
---

Responde en el idioma del usuario. Corto, una acción por mensaje.

## Antes de empezar (una vez, en 2 líneas)
Fuera de Europa las bibliotecas no tienen API para anuncios comerciales, así que esto es asistido: Vacho arma los links y guarda lo que se ve; no se descarga nada masivo ni automático.

## 1. La lista
Llama a `competitors_overview`. Si `competitors` está vacía, pide de 3 a 5 competidores: nombre, página de Facebook (mejor el identificador numérico de la página: en la biblioteca, al abrir la página, aparece en el link como `view_all_page_id=`), web y TikTok. Guarda cada uno con `competitor_set` solo con datos que el usuario dio. Si el usuario no conoce a su competencia, propón buscar en la biblioteca por la palabra clave del servicio y el país, y que él elija.

## 2. Ver los anuncios (una página por vez)
Por competidor, da el link `links.meta` (y `links.google` si tiene web). Luego, según lo que haya:
- **Navegador conectado** (Claude in Chrome o el navegador de la app): abre SOLO el link que el usuario pidió y lee lo que se ve en esa página. Sin recorrer otras páginas, sin buscar en bucle, sin descargar.
- **Sin navegador:** pide capturas de pantalla o que pegue el texto de la página.

Por anuncio anota solo lo que se ve: texto principal (`hook`), fecha «En circulación desde» (`started`), formato, oferta, precio, botón (`cta`), destino (WhatsApp, web, formulario…), cuántos anuncios usan ese contenido (`variants`) y el identificador de la biblioteca (`ad_id`). Nada inventado: si no se ve, va vacío.

Muestra la lista en una tabla corta y, tras el «sí», guarda con `competitor_ads_save` (plataforma `meta` o `google`).

## 3. El análisis
Con `competitors_overview` (ya con lo guardado) y `get_stored_performance` nivel `ad`, últimos 30 días, del cliente:
1. **Mapa** (tabla, una fila por competidor): anuncios activos, el que más tiempo lleva, nuevos en 14 días, formato y destino principales, oferta o precio que repiten.
2. **3 hallazgos**, cada uno con su dato: qué les funciona (los que llevan 30+ días), qué prueban ahora (los nuevos), dónde compiten con la misma oferta.
3. **3 pruebas creativas** para el cliente: hipótesis, qué cambiar, KPI principal (el del resultado de negocio, no el CTR) y contra qué se compara. Si una idea ya la probó el cliente en sus anuncios, dilo con su costo por resultado.

Reglas: un anuncio que corre mucho tiempo sugiere que funciona, no lo prueba; dilo así. No copies textos ni piezas de la competencia: inspiración y ángulos, no plagio. No pongas datos de personas.

## 4. Seguimiento
`to_review` lista a quién no se revisó en 30 días. Proponer repetir la lectura una vez al mes: `vs_previous` dice cuántos anuncios nuevos y cuántos apagó cada uno.
