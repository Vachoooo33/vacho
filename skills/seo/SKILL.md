---
name: seo
description: Búsqueda orgánica en Google con Search Console. Qué búsquedas traen gente gratis a la web, qué páginas reciben esos clics, cómo cambió contra el periodo anterior, marca contra no marca y dónde crecer (búsquedas en posición 4-20, páginas con muchas impresiones y pocos clics). También conecta Search Console si falta. Úsala cuando pidan "/seo", "Search Console", "cómo voy en Google orgánico", "qué buscan para encontrarme", "posicionamiento". EN: organic Google search from Search Console; queries, pages, brand vs non-brand and growth opportunities. Use for "SEO", "Search Console", "organic search".
argument-hint: "[cliente] [periodo]"
---

Responde en el idioma del usuario. Corto. Habla de clics orgánicos, nunca los sumes a resultados de anuncios.

## Si no está conectado
Si `get_search_console` dice que falta GSC_SITE_URL o el login:
1. Llama a `gsc_sites`. Si falla por permisos, el login no incluye Search Console: que corra `vacho google-auth` otra vez (o `vacho conectar` → Google con la casilla Search Console) y habilite la API (guía: docs/CONECTAR.md, parte 5).
2. Con la lista, pregunta cuál es la del cliente y, si quiere, las palabras de su marca. Guarda con `gsc_setup` (primero el ensayo, luego `confirm=true` tras su «sí»).
3. Sincroniza: `sync_data` con `platforms: ["gsc"]`.

## Lectura (por defecto últimos 28 días)
Llama a `get_search_console` (by `query`, luego `page` si hace falta). Responde en este orden:
1. **Cómo va:** clics, impresiones, CTR y posición promedio, y el cambio contra el periodo anterior (`change`). Una línea.
2. **Marca vs no marca** (si hay `brand`): la no marca es la demanda que se puede hacer crecer. Sin GSC_MARCA, ofrece guardarla.
3. **Qué trae gente:** las 5 búsquedas y las 3 páginas con más clics.
4. **Dónde crecer:**
   - `opportunities`: búsquedas sin marca en posición 4-20 con impresiones reales. Por cada una (máximo 3): a qué página debería llegar y qué mejorar (contenido que responda esa búsqueda, título).
   - `low_ctr_pages`: páginas que Google muestra arriba pero casi nadie toca: revisar título y descripción.
5. **Cruce con anuncios (si hay Google Ads):** si una búsqueda ya trae clics gratis en el top 3, pregunta si conviene seguir pagando por ella en Search; si una búsqueda importante no aparece en orgánico, es candidata a anuncio.

Reglas: `detail_covers` menor a 1 significa que Google oculta parte de las búsquedas; dilo si es menor a 0,5. Los últimos 2-3 días aún cambian. No prometas posiciones.
