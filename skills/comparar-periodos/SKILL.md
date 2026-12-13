---
name: comparar-periodos
description: Compara dos periodos de un cliente en la base local de Vacho (por ejemplo noviembre contra octubre, o una campaña antes y después de un cambio) al nivel que pidan (campaña, ad set o anuncio), con variaciones y la explicación del cambio. Úsala cuando pidan comparar meses, semanas, antes y después, o mes contra mes. EN: compares two periods of a client (month vs month, before vs after a change) at campaign, ad set or ad level, with deltas and why. Use for "compare November vs October", "month over month" or "before and after".
argument-hint: "[cliente] [periodo A] [periodo B] [nivel]"
---

Responde en el idioma del usuario (español o inglés). Reply in the user's language (Spanish or English).

**Objetivo de cada campaña (0.40):** en Meta, una campaña que optimiza para ThruPlay, vistas, alcance/impresiones, clics o interacción se mide en esa unidad, no en conversaciones. `get_stored_performance` y `campaigns_quick_view` la traen en `goal` / `result_type` con su costo (impresiones = CPM) y la dejan fuera del costo por resultado de la plataforma (`by_goal` la muestra aparte). Si el SQL de abajo da 0 resultados a una de esas campañas, usa su `goal`, no digas "gasta sin resultados". Nunca sumes unidades distintas. Si sale `resync_hint`, ofrece re-sincronizar Meta para esas fechas.

# Comparar periodos

Argumentos: `$ARGUMENTS`. Si falta algo, pregunta: cliente, periodo A, periodo B (por defecto, el periodo anterior del mismo largo) y nivel (`campaign` por defecto).

1. `data_status`: confirma que ambos periodos están en la base. Si no, `sync_data` con el rango que falte.
2. Consulta (reemplaza CLIENTE, NIVEL y las fechas):

```sql
WITH a AS (
  SELECT platform, entity_id, arg_max(entity_name, date) AS name, sum(spend) AS spend,
         sum(impressions) AS impr, sum(clicks) AS clicks, sum(results) AS results
  FROM fact_daily WHERE client = 'CLIENTE' AND level = 'NIVEL' AND date BETWEEN 'A_INI' AND 'A_FIN'
  GROUP BY ALL),
b AS (
  SELECT platform, entity_id, arg_max(entity_name, date) AS name, sum(spend) AS spend,
         sum(impressions) AS impr, sum(clicks) AS clicks, sum(results) AS results
  FROM fact_daily WHERE client = 'CLIENTE' AND level = 'NIVEL' AND date BETWEEN 'B_INI' AND 'B_FIN'
  GROUP BY ALL)
SELECT coalesce(a.platform, b.platform) AS platform, coalesce(a.name, b.name) AS name,
       round(a.spend, 2) AS spend_a, round(b.spend, 2) AS spend_b,
       a.results AS results_a, b.results AS results_b,
       round(a.spend / nullif(a.results, 0), 2) AS cpr_a, round(b.spend / nullif(b.results, 0), 2) AS cpr_b,
       round(100.0 * a.clicks / nullif(a.impr, 0), 2) AS ctr_a, round(100.0 * b.clicks / nullif(b.impr, 0), 2) AS ctr_b,
       round(1000.0 * a.spend / nullif(a.impr, 0), 2) AS cpm_a, round(1000.0 * b.spend / nullif(b.impr, 0), 2) AS cpm_b
FROM a FULL JOIN b USING (platform, entity_id)
ORDER BY coalesce(a.spend, 0) + coalesce(b.spend, 0) DESC
```

3. Explica el cambio en orden: totales → qué plataformas y entidades explican la mayor parte de la diferencia → diagnóstico (CPM = subasta, CTR = creativo/audiencia, clic → resultado = landing u oferta).
4. Señala entidades nuevas (solo en A) y apagadas (solo en B).
5. Si los periodos tienen distinto número de días, compara también promedios diarios.

No sumes resultados de plataformas distintas como si fueran lo mismo, y no sumes el reach.
