---
name: auditoria-utm
description: Audita las UTMs de un cliente con Vacho cruzando campañas de Meta y Google Ads contra GA4, prioriza por gasto en riesgo y entrega la lista de correcciones con una convención de nombres. Úsala cuando pidan revisar UTMs, tracking, atribución o "por qué GA4 no cuadra". EN: audits a client's UTMs by crossing Meta and Google Ads campaigns with GA4, ranked by spend at risk, with fixes and a naming convention. Use for "check my UTMs", "tracking", "attribution" or "why GA4 doesn't match".
argument-hint: "[cliente] [rango, por defecto last_30d]"
---

Responde en el idioma del usuario (español o inglés). Reply in the user's language (Spanish or English).

# Auditoría de UTMs

Argumentos: `$ARGUMENTS` (cliente y rango opcional; por defecto `last_30d`).

1. Corre `check_utm_consistency` con el cliente y el rango.
2. Agrupa los hallazgos por estado y súmales el gasto en riesgo:
   - `missing_in_ga4`: gasto sin ninguna sesión medida. **Prioridad 1.**
   - `not_set_paid` y `orphan_in_ga4`: tráfico pagado que no se puede atribuir a una campaña.
   - `format_mismatch` y `probable_typo`: data partida en varias filas por mayúsculas o errores.
   - `non_paid_medium`: tráfico pagado que GA4 cuenta como orgánico.
3. Entrega una tabla: campaña, plataforma, estado, gasto en riesgo, corrección exacta.
4. Propón la convención para que no vuelva a pasar:
   - Meta (URL parameters del anuncio): `utm_source=facebook&utm_medium=paid_social&utm_campaign={{campaign.name}}&utm_content={{ad.name}}`
   - Google Ads: auto-tagging activado (gclid) y, si usan UTMs manuales, `utm_medium=cpc`.
   - Nombres de campaña en minúsculas y con el mismo separador siempre (por ejemplo `cliente_objetivo_audiencia_mes`).
5. Cierra con el % del gasto total que hoy no se puede medir y cuánto se recupera con las correcciones de prioridad 1.

Si GA4 no está configurado para el cliente, la auditoría no se puede hacer: explica qué falta (GA4_PROPERTY_ID y la service account como Lector).
