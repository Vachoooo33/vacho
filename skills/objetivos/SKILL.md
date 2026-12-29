---
name: objetivos
description: Elige el objetivo de campaña de Meta (Reconocimiento, Tráfico, Interacción, Clientes potenciales, Ventas, Promoción de la app), el destino (WhatsApp, Messenger, Instagram, web, formulario) y la optimización para una meta de negocio, con el KPI que dice si funcionó y el que solo diagnostica; y prueba combinaciones nuevas en el laboratorio de objetivos sobre una cuenta de prueba. Úsala cuando pidan "/vacho:objetivos", "qué objetivo uso", "campaña de mensajes o de leads", "probar un objetivo nuevo" o "el laboratorio". EN: picks the Meta campaign objective, destination and optimization for a business goal, with the success KPI vs the diagnostic ones, and tests new combos in the objectives lab on a test ad account. Use for "which objective", "messages or leads campaign", "objectives lab".
argument-hint: "[meta de negocio]"
---

Responde en el idioma del usuario (español o inglés). Reply in the user's language (Spanish or English).

# Guía de objetivos de Meta

Argumentos: `$ARGUMENTS` (la meta del negocio, en sus palabras). Cliente: si hay varios, pregunta.

1. Si no dijo la meta, pregunta en una línea qué quiere conseguir el negocio (no qué métrica): más consultas que terminen en venta, más visitas a la tienda, que conozcan la marca…
2. `get_client_context` del cliente: qué vende, por dónde llegan, quién responde y qué cuenta como resultado. Si falta `resultado`, pregúntalo: sin eso no hay KPI de negocio.
3. `meta_objectives_guide(goal=…)`. Recomienda **una** opción, no la tabla entera:
   - objetivo + destino + optimización (con su nombre en Ads Manager y su valor de la API);
   - qué necesita (página, número de WhatsApp vinculado, píxel con el evento, URL);
   - **KPI de éxito** (plataforma), **diagnóstico** y **qué tiene que confirmar el negocio** (CRM, ventas): una conversación o un lead barato no es un resultado hasta que el negocio lo dice;
   - el estado del laboratorio: `arranca` (Meta lo aceptó en la prueba, con la fecha y la versión de la API), `rechazado` (di el mensaje de Meta), `requiere configuración` (Meta la acepta cuando la página o la cuenta tenga un ajuste de una sola vez: di el arreglo que trae) o `por validar` (nadie lo probó todavía: dilo claro). Di también de dónde viene la respuesta (`tested.source`: «matriz de Vacho» o «tu laboratorio») y su fecha.
   Si hay una alternativa razonable, nómbrala en una línea con su diferencia (p. ej. Interacción → conversaciones vs Clientes potenciales → formulario).
   Si vende productos, pregunta primero **dónde se cierra la venta**: en su tienda online (Ventas → web → compras o valor; con pocas compras, empieza por carritos o pagos iniciados; con catálogo, anuncios de catálogo) o por WhatsApp (Ventas o Interacción → conversaciones, y la venta se mide en el CRM o la hoja). Son dos formas distintas y se miden distinto (`get_sales`).
4. Si la combinación está `por validar`, `rechazado` o `requiere configuración` y el usuario quiere probarla, ofrece el laboratorio (sigue abajo). Nunca la uses en un lanzamiento real sin decirlo.

## Laboratorio de objetivos (solo cuenta de prueba)

Prueba en Meta cada combinación y guarda lo que responde. Corre solo con un cliente marcado `META_LAB_ENABLED=true` en su propio perfil, cuya cuenta nunca gastó y no tiene medio de pago, o que tiene un límite de gasto de Meta que deja como máximo `META_LAB_LIVE_CAP` (Vacho lo revisa cada vez y se niega si no).

**Prueba en vivo (0.50):** `meta_lab_live` publica 4 anuncios reales por 24 h y gasta dinero. Muestra siempre primero el plan con el máximo total, y ejecútalo solo después de un «sí» explícito. Al día siguiente, `meta_lab_live_status` dice si cada anuncio pasó la revisión, si entregó y qué resultados contó. Para apagarlo antes, `meta_lab_archive`.

1. `meta_lab_run(objectives=[…])` sin ejecutar: muestra el plan, la guarda de la cuenta y qué combinaciones se omiten por falta de un dato (`META_LAB_WHATSAPP`, `META_LAB_PIXEL_ID`, `META_LAB_LINK`, `META_LAB_PRODUCT_SET_ID` para catálogo…). Explícalo en 3–5 líneas.
2. Modo `validar` (por defecto): Meta revisa cada conjunto y no crea ninguno; deja una campaña PAUSADA y vacía por objetivo, que se reutiliza. Modo `crear`: crea los conjuntos PAUSADOS, sin anuncios, y lee lo que Meta guardó. Nada se activa nunca.
3. Ejecuta solo con su "sí" y un motivo: `meta_lab_run(dry_run=False, confirm=True, reason=…)`. Resume: cuántas arrancan, cuáles rechazó Meta y por qué (su mensaje, corto), cuáles faltan por un dato.
4. Para limpiar: `meta_lab_archive` muestra lo que el laboratorio creó; archiva solo con su "sí" (`dry_run=False, confirm=True, reason`). No toca nada que no haya creado el laboratorio.

**Guía de Google (0.52):** para Google Ads usa `google_objectives_guide(goal)`: objetivo del negocio (reconocimiento, aparecer primero en búsquedas, tráfico, clientes potenciales, ventas) → tipo de campaña × estrategia de puja, con lo que vio el laboratorio de Google y qué usar en su lugar si Google rechaza una forma. Para armar el mes con el plan del portal y las dos plataformas a la vez: `objectives_plan_match`.

**Laboratorio de Google (0.51):** lo mismo para Google Ads con `google_lab_run(types=[…])`: tipo de campaña × estrategia de puja en una cuenta de prueba de Google (Shopping y Máximo rendimiento con productos piden `GOOGLE_ADS_LAB_MERCHANT_ID`; perfil con `GOOGLE_ADS_LAB_ENABLED=true`; Google tiene que decir `test_account`). Igual: primero el plan, ejecutar solo con su "sí" y un motivo; `google_lab_archive` elimina solo lo que creó.

Reglas:
- Sirve para cualquier negocio: usa las palabras del cliente (de su ficha), nunca supongas una clínica.
- Nunca pegues tokens ni los pidas en el chat.
- El laboratorio no reemplaza la prueba con plata real: dice qué acepta Meta, no qué rinde.
