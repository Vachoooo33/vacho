---
name: costo-real
description: Costo real por conjunto de Meta para los leads de un mes, sirve para cualquier negocio: cuántos de esos leads dieron el paso intermedio (agendar, visitar, cotizar) y cuántos llegaron al resultado final que el negocio cuenta (asistió, compró, se matriculó), cuánto costó cada uno y, si la hoja trae MONTO, ingreso y ROAS; con el mes anterior al lado y una lectura por conjunto contra el promedio de la cuenta. Úsala cada mes antes del brief, o cuando pregunten "costo real", "costo por venta", "costo por cliente que llegó", "qué conjunto trae resultados de verdad", "qué pausamos" o "/costo-real". EN: real cost per Meta ad set for one month's leads, for any business (middle step and final result the business counts, revenue and ROAS with a MONTO column), with last month beside it and a verdict per ad set. Use monthly before the brief, or for "real cost", "cost per sale", "which ad set brings real customers" or "what should we pause".
argument-hint: "[cliente] [AAAA-MM] [adset|campaign|ad]"
---

Responde en el idioma del usuario (español o inglés). Reply in the user's language (Spanish or English).

**Antes de recomendar mensajes, flujos o atención (0.44):** llama a `get_client_context`. Di en una línea qué dice la ficha sobre quién responde primero (persona, bot o agente de IA), sus reglas y los flujos que ya existen, y qué no dice. Si `missing_conversation` no está vacío, pregunta antes de proponer textos u ofrece `/vacho:contexto`. Nunca asumas que no hay un bot o una automatización porque los datos no la muestran.

# Costo real por conjunto

Las pausas se deciden por resultados reales del negocio, no por conversaciones: una conversación barata que nunca compra, nunca asiste o nunca se inscribe es cara. Vale para cualquier negocio: clínica, inmobiliaria, academia, tienda, servicios.

1. `get_real_cost` (mes pasado y nivel `adset` por defecto). Si falla por falta de CRM, explica en una línea que hace falta el CRM o la hoja donde el negocio anota sus resultados, ofrece conectarla (pide el link y usa `results_sheet_setup`, 0.60) y para. Si el negocio vende directo en su web, usa `get_sales`: ahí la compra ya viene en la plataforma. Si `outcome_source` es `stages` o `sheet+stages`, di en una línea que parte de los resultados sale de la etapa actual del CRM (`CRM_BOOKED_STAGES` / `CRM_WON_STAGES`), contada en la fecha del lead.
2. **Habla con las palabras del negocio:** `stage_names` trae cómo llama el cliente al paso intermedio (`booked`) y al resultado final (`won`), por ejemplo "Agendó" y "Asistió" en una clínica o "Visitó" y "Compró" en una inmobiliaria. Úsalas en la tabla y en el texto; nunca asumas que es una clínica. Si siguen las genéricas ("Agendó" / "Concretó"), sugiere una vez poner `CRM_STAGE_NAMES=Paso intermedio|Resultado final` en el perfil del cliente.
3. Si viene `maturing`, dilo primero en una línea: "el mes todavía madura hasta el <complete_on>: los resultados van a subir". No saques conclusiones duras de un mes que madura; compáralo con `previous`, que ya maduró más.
4. Tabla corta, ordenada por inversión (máximo 12 filas): conjunto, inversión, leads, paso intermedio, resultado final, costo por resultado final, el del mes anterior (`prev_cost_per_won`) y la lectura (`verdict`, en palabras de `verdict_legend`). Si hay `revenue`, agrega ingreso y ROAS. Debajo, el promedio de la cuenta (`average_cost_per_won`) y los totales.
5. Lo que mueve la aguja, en 3–5 líneas:
   - **Traen resultados baratos** (`better`): candidatos a más presupuesto en el brief, dentro del plan.
   - **Gastan sin resultados** (`no_wins`) o **más caros** (`costlier`): candidatos a revisar o pausar. Antes de proponer la pausa, mira si el conjunto tiene pocos leads (problema de entrega) o muchos leads que no avanzan (problema de atención, de oferta o de público): no es lo mismo.
   - **Poca muestra** (`small_sample`): no se juzga todavía; dilo.
6. Calidad de datos: si `won_not_filled_pct` es alto, o hay `names_with_spend_but_no_crm_match`, dilo: la lectura puede estar sesgada.
7. Cierra con la propuesta para el brief del mes (`/vacho:lanzar-mes`): qué conjuntos copiar, cuáles subir y cuáles revisar o pausar. **No pauses ni cambies nada desde aquí:** propón y espera el "sí".

Solo agregados: nunca nombres, teléfonos ni datos personales de las personas.
