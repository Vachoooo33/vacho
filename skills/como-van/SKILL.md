---
name: como-van
description: Vista rápida de cómo van las campañas de un cliente hoy: últimos 7, 15 y 30 días lado a lado (inversión, resultados, costo por resultado) y la tendencia. Úsala cuando pregunten "cómo van mis campañas", "cómo vamos", "quick view", "últimos 7 días" o "/como-van". EN: quick view of how a client's campaigns are doing: last 7, 15 and 30 days side by side and the trend. Use for "how are my campaigns doing", "how are we doing", "quick view" or "last 7 days".
argument-hint: "[cliente] [campaign|adset|ad]"
---

Responde en el idioma del usuario (español o inglés). Reply in the user's language (Spanish or English).

# Cómo van las campañas

1. `campaigns_quick_view` (nivel `campaign` por defecto). Si `data_until` es anterior a ayer, avisa en una línea y ofrece `sync_data` antes de leer los números.
2. Muestra una tabla corta por plataforma: nombre, inversión 7d / 15d / 30d, resultados 7d / 30d, costo por resultado 7d vs 30d y tendencia. Cada fila va en su unidad (`result_type`): una campaña de Meta que optimiza para ThruPlay sale en ThruPlays y costo por ThruPlay; una de alcance, en impresiones y CPM. Dilo en el encabezado de la fila y una campaña de compra (Meta o Google) sale en compras, con valor y ROAS. Nunca sumes unidades distintas; el total de la plataforma compara solo conversaciones y leads, y `by_goal` va en una línea aparte. Máximo 10 filas, ordenadas por inversión; el resto en una línea.
3. Debajo, solo lo que mueve la aguja (3 líneas como máximo): qué empeora (costo por resultado +20% o más), qué gasta sin resultados, qué mejora. Métrica de plataforma ≠ negocio: si hay CRM, ofrece `get_real_cost` para ver el costo por resultado real del negocio.
   Si el negocio vende por mensaje y también directo en su web, ofrece `get_sales`: las dos formas lado a lado, sin mezclarlas.
4. Nada de cambios desde aquí: si algo pide acción, propónla y espera el "sí".
