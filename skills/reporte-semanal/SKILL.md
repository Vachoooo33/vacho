---
name: reporte-semanal
description: Arma el reporte semanal de un cliente con Vacho (últimos 7 días contra los 7 anteriores) desde la base local, con KPIs, qué se movió y por qué, insight y recomendaciones. Úsala cuando pidan un reporte semanal, un resumen de la semana o "cómo le fue a <cliente>". EN: weekly report of a client (last 7 days vs the previous 7) from the local store, with KPIs, what moved and why, insight and recommendations. Use for "weekly report", "summary of the week" or "how did <client> do".
argument-hint: "[cliente]"
---

Responde en el idioma del usuario (español o inglés). Reply in the user's language (Spanish or English).

**Objetivo de cada campaña (0.40):** en Meta, una campaña que optimiza para ThruPlay, vistas, alcance/impresiones, clics o interacción se mide en esa unidad, no en conversaciones. `get_stored_performance` y `campaigns_quick_view` la traen en `goal` / `result_type` con su costo (impresiones = CPM) y la dejan fuera del costo por resultado de la plataforma (`by_goal` la muestra aparte). Si el SQL de abajo da 0 resultados a una de esas campañas, usa su `goal`, no digas "gasta sin resultados". Nunca sumes unidades distintas. Si sale `resync_hint`, ofrece re-sincronizar Meta para esas fechas.

# Reporte semanal

Cliente: `$ARGUMENTS` (si está vacío, usa `list_clients` y pregunta).

## 1. Datos frescos

1. `data_status` para el cliente. Si el último día guardado es anterior a ayer, corre `sync_data` (incremental, sin `date_range`).
2. Si una plataforma tiene `status: error` en los últimos syncs, dilo al inicio del reporte.

## 2. Números

Periodo actual: los 7 días completos que terminan ayer. Anterior: los 7 días previos. Escribe las fechas exactas.

- `get_stored_performance` con `date_range=last_7d`, `level=campaign`.
- Comparación por campaña con `query_data` (reemplaza CLIENTE y las fechas):

```sql
WITH cur AS (
  SELECT platform, campaign_id, arg_max(campaign_name, date) AS campaign, sum(spend) AS spend,
         sum(impressions) AS impr, sum(clicks) AS clicks, sum(results) AS results
  FROM v_campaign_daily WHERE client = 'CLIENTE' AND date BETWEEN 'INI' AND 'FIN' GROUP BY ALL),
prev AS (
  SELECT platform, campaign_id, sum(spend) AS spend, sum(results) AS results
  FROM v_campaign_daily WHERE client = 'CLIENTE' AND date BETWEEN 'INI_ANT' AND 'FIN_ANT' GROUP BY ALL)
SELECT cur.platform, cur.campaign, round(cur.spend, 2) AS spend, round(prev.spend, 2) AS spend_prev,
       cur.results, prev.results AS results_prev,
       round(cur.spend / nullif(cur.results, 0), 2) AS cpr, round(prev.spend / nullif(prev.results, 0), 2) AS cpr_prev,
       round(100.0 * cur.clicks / nullif(cur.impr, 0), 2) AS ctr_pct,
       round(1000.0 * cur.spend / nullif(cur.impr, 0), 2) AS cpm
FROM cur LEFT JOIN prev USING (platform, campaign_id)
ORDER BY cur.spend DESC
```

- Top y bottom de anuncios: `get_stored_performance` con `level=ad`, `date_range=last_7d`.
- GA4: `SELECT sum(key_events) FROM ga4_daily WHERE client='CLIENTE' AND date BETWEEN ...` en ambos periodos, filtrando `medium` pagados (`cpc`, `paid_social`, `paid`…) para el contraste.

## 3. Estructura del reporte

1. **Resumen en 3 líneas:** inversión, resultados, costo por resultado y su variación.
2. **KPIs por plataforma** (tabla): inversión, resultados, CPR, CTR, CPM, con variación %.
3. **Qué se movió y por qué:** si cambió el CPR, explica con diagnóstico (¿subió el CPM? ¿bajó el CTR? ¿bajó la conversión clic → resultado?).
4. **Anuncios:** los 3 que más aportan y los que gastan sin resultados.
5. **Insight:** una idea accionable, no una lista de números.
6. **Recomendaciones:** 2 o 3, concretas (qué hacer mañana, en qué campaña o anuncio).
7. **Calidad de datos:** días sin data, plataformas con error, GA4 frente a resultados de plataforma.

## Reglas

- Métrica de plataforma ≠ métrica de negocio: los resultados de Meta y Google no son ventas. Usa GA4 como vara común.
- No sumes "resultados" de plataformas distintas como si fueran lo mismo (un chat de WhatsApp no es una conversión de Google).
- El reach no se suma entre días ni anuncios.
- Si el cambio es pequeño o hay poco volumen (menos de ~30 resultados), dilo: no saques conclusiones de ruido.
