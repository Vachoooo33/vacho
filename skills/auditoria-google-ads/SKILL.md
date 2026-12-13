---
name: auditoria-google-ads
description: Audita una cuenta de Google Ads con Vacho (solo lectura) y entrega hallazgos con evidencia y una lista de cambios priorizada para aplicar a mano. Primero pregunta el alcance (cuenta completa, por tipo de campaña o una campaña; campaña por campaña o en una sola vista), el periodo y el objetivo de negocio. Úsala cuando pidan auditar, optimizar o revisar Google Ads. EN: read-only Google Ads audit with evidence and a prioritised list of changes to apply by hand; asks scope, period and business goal first. Use for "audit my Google Ads", "optimise Google Ads" or "review the account".
argument-hint: "[cliente]"
---

Responde en el idioma del usuario (español o inglés). Reply in the user's language (Spanish or English).

# Auditoría de Google Ads

Cliente: `$ARGUMENTS` (si está vacío, usa `list_clients` y pregunta).

Esta auditoría **no cambia nada en la cuenta**. Termina en una lista de cambios que la persona aplica en Google Ads.

## 1. Pregunta el alcance antes de correr nada

Pregunta lo que falte, en un solo mensaje y con opciones cortas:

1. **Alcance:**
   - a) Cuenta completa, en una sola vista.
   - b) Cuenta completa, campaña por campaña.
   - c) Solo un tipo de campaña: Search, Performance Max, Demand Gen, Display, Video o Shopping.
   - d) Una campaña. Si no sabe el ID, muéstrale las campañas con `get_google_ads_performance` y que elija.
2. **Solo campañas activas hoy**, o también las que ya se pausaron dentro del periodo.
3. **Periodo:** por defecto los últimos 30 días. Si hubo un cambio grande, como un cambio de estrategia o de campaña, sugiere empezar desde ese día.
4. **Objetivo de negocio y qué cuenta como lead real:** por ejemplo, "citas agendadas por WhatsApp", "ventas en tienda" o "matrículas". Sin esto no se puede juzgar si una conversión es buena.

Si la persona ya respondió algo de esto en su mensaje, no lo vuelvas a preguntar.

## 2. Corre la auditoría

`audit_google_ads` con `campaign_types`, `campaign_id`, `only_enabled`, `by_campaign` y `date_range` según las respuestas. Si en `errors` aparece alguna sección, dilo en una línea y sigue con el resto.

## 3. Entrega

Escríbelo en este orden y sé breve:

1. **Resumen en una frase:** qué está pasando y cuál es la palanca más grande.
2. **Medición primero:** usa `conversions_by_action` y `conversion_mix`. Muestra una tabla con cada acción: conversiones, si parece lead y su peso en el total. Después compara el CPA de la plataforma (`cpa_counted`) con el **CPA real contando solo leads** (`cpa_lead_like`). Si hay acciones principales que no son leads (clics, vistas de página, acciones locales), di que todo lo demás se lee con esa duda: la puja inteligente optimiza hacia esas conversiones. `looks_like_lead` es una heurística por nombre y categoría; confírmala con lo que la persona dijo que es un lead real.
3. **Hallazgos por prioridad (alta → baja).** Por cada uno: qué pasa, la evidencia con números (gasto, conversiones, CPA, cuota de impresiones) y qué harías.
4. **Lista de cambios** en una tabla: cambio · dónde (campaña o grupo) · por qué · impacto esperado · riesgo. Por ejemplo: negativas exactas, keywords nuevas en exacta, ajuste de presupuesto, titulares que faltan, horarios que excluir.
5. **Explorar para crecer (siempre, aunque la cuenta esté sana):** 2 o 3 pruebas concretas para conseguir más citas. Usa los hallazgos `escala` y `alcance`, la cuota de impresiones y el plan del mes (`get_media_plan`): si el plan no se va a gastar y el presupuesto no es el límite, di qué demanda nueva abrir (keywords de servicios y sedes que faltan, concordancias, Demand Gen, Meta). Por cada prueba: hipótesis, cuánto del plan usarías y cómo sabrás si funcionó (citas que asisten, no clics).
6. **Qué medir después:** el KPI de éxito, ligado al negocio (costo por resultado real del negocio si hay CRM, con `get_real_cost`), y en cuántos días revisar.

## Reglas

- Las dos reglas del analista: nunca pasarse del plan aprobado y gastar lo que se aprobó. Si gastarlo empeora el CPL, se ejecuta igual y se lleva a planning el mes siguiente con datos.
- La meta final son citas que asisten y dejan margen al negocio, no conversiones de plataforma.

- Métrica de plataforma ≠ métrica de negocio. Si existe CRM para el cliente, cruza con `get_crm_funnel` antes de recomendar subir presupuesto.
- Respeta las `notes` del resultado: con menos de 30 conversiones, todo es hipótesis.
- Los términos de búsqueda se quedan en el chat. No los publiques ni los pegues en el portal.
- En salud, no propongas textos con promesas de curación ni términos que rompan las políticas de Google.
- Aplicar por API solo keywords: `google_ads_add_keywords`, `google_ads_add_campaign_negatives` y `google_ads_set_keyword_status`, si están disponibles (cliente con `GOOGLE_ADS_ENABLE_WRITES=true`). Si no lo están, entrega la tabla para Google Ads Editor.
- Para aplicar: primero un dry-run por grupo (Google lo valida y no cambia nada), muestra la lista exacta y pide un sí explícito. Recién entonces ejecuta con `dry_run=False`, `confirm=True` y un `reason` que cite el hallazgo.
- Presupuestos, pujas, estrategias y anuncios nunca se cambian por API: van como recomendación para hacer a mano. Si el usuario pidió no tocar el presupuesto de una campaña, ni siquiera lo recomiendes como paso inmediato.
