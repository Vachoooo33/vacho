---
name: fatiga-creativa
description: Detecta fatiga creativa en los anuncios de Meta de un cliente con la data diaria a nivel anuncio de la base local de Vacho (caída de CTR, frecuencia en alza y costo por resultado subiendo). Úsala cuando pregunten por fatiga, qué anuncios rotar, creativos cansados o rendimiento de creativos. EN: detects creative fatigue in a client's Meta ads (CTR falling, frequency rising, cost per result going up). Use for "creative fatigue", "which ads should I rotate", "tired creatives" or "creative performance".
argument-hint: "[cliente]"
---

Responde en el idioma del usuario (español o inglés). Reply in the user's language (Spanish or English).

**Objetivo de cada campaña (0.40):** en Meta, una campaña que optimiza para ThruPlay, vistas, alcance/impresiones, clics o interacción se mide en esa unidad, no en conversaciones. `get_stored_performance` y `campaigns_quick_view` la traen en `goal` / `result_type` con su costo (impresiones = CPM) y la dejan fuera del costo por resultado de la plataforma (`by_goal` la muestra aparte). Si el SQL de abajo da 0 resultados a una de esas campañas, usa su `goal`, no digas "gasta sin resultados". Nunca sumes unidades distintas. Si sale `resync_hint`, ofrece re-sincronizar Meta para esas fechas.

# Fatiga creativa (Meta, nivel anuncio)

Cliente: `$ARGUMENTS`.

1. `data_status`: hace falta data a nivel `ad` de Meta de al menos 14 días. Si falta, sugiere `sync_data`.
2. Compara los primeros 7 días de vida de cada anuncio con sus últimos 7 (reemplaza CLIENTE y DESDE, por ejemplo hace 60 días):

```sql
WITH d AS (
  SELECT ad_id, arg_max(ad_name, date) AS ad_name, arg_max(campaign_name, date) AS campaign, date,
         sum(spend) AS spend, sum(impressions) AS impr, sum(clicks) AS clicks, sum(results) AS results,
         avg(TRY_CAST(extra->>'frequency' AS DOUBLE)) AS freq
  FROM v_ad_daily WHERE client = 'CLIENTE' AND platform = 'meta' AND date >= 'DESDE'
  GROUP BY ad_id, date),
r AS (SELECT *, row_number() OVER (PARTITION BY ad_id ORDER BY date) AS n,
             count(*) OVER (PARTITION BY ad_id) AS total FROM d),
w AS (
  SELECT ad_id, arg_max(ad_name, date) AS ad_name, arg_max(campaign, date) AS campaign, max(total) AS days,
         sum(clicks) FILTER (WHERE n <= 7) AS c1, sum(impr) FILTER (WHERE n <= 7) AS i1,
         sum(spend) FILTER (WHERE n <= 7) AS s1, sum(results) FILTER (WHERE n <= 7) AS r1,
         avg(freq) FILTER (WHERE n <= 7) AS f1,
         sum(clicks) FILTER (WHERE n > total - 7) AS c2, sum(impr) FILTER (WHERE n > total - 7) AS i2,
         sum(spend) FILTER (WHERE n > total - 7) AS s2, sum(results) FILTER (WHERE n > total - 7) AS r2,
         avg(freq) FILTER (WHERE n > total - 7) AS f2
  FROM r GROUP BY ad_id)
SELECT ad_name, campaign, days,
       round(100.0 * c1 / nullif(i1, 0), 2) AS ctr_first7, round(100.0 * c2 / nullif(i2, 0), 2) AS ctr_last7,
       round(f1, 2) AS freq_first7, round(f2, 2) AS freq_last7,
       round(s1 / nullif(r1, 0), 2) AS cpr_first7, round(s2 / nullif(r2, 0), 2) AS cpr_last7,
       round(s2, 2) AS spend_last7
FROM w WHERE days >= 14
ORDER BY spend_last7 DESC NULLS LAST
```

3. Marca **fatigado** si se cumplen al menos dos: CTR cae más de 25%, frecuencia diaria sube más de 30%, CPR sube más de 30%. Ignora anuncios con menos de ~10 resultados en ambos tramos (ruido).
4. Entrega: tabla de anuncios fatigados ordenada por gasto de los últimos 7 días, cuánto gasto se va en ellos y qué hacer (rotar creativo, ampliar audiencia, bajar presupuesto). Señala también los anuncios que **mejoran** con el tiempo: son candidatos a escalar.

La frecuencia aquí es la diaria de cada anuncio: sirve como señal de saturación, no como frecuencia del periodo.
