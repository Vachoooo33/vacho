---
name: costo-paciente
description: Costo por paciente por conjunto de Meta para los leads de un mes (quién escribió, agendó y acudió, y si la hoja trae MONTO, ingreso y ROAS), con el mes anterior al lado y una lectura por conjunto contra el promedio de la cuenta. Úsala cada mes antes del brief, o cuando pregunten "costo por paciente", "qué conjunto trae pacientes", "qué pausamos" o "/costo-paciente". EN: cost per attended patient per Meta ad set for one month's leads (bookings, visits and, with a MONTO column, revenue and ROAS), with last month beside it and a verdict per ad set. Use monthly before the brief, or for "cost per patient", "which ad set brings patients" or "what should we pause".
argument-hint: "[cliente] [AAAA-MM] [adset|campaign|ad]"
---

Responde en el idioma del usuario (español o inglés). Reply in the user's language (Spanish or English).

# Costo por paciente por conjunto

Las pausas se deciden por pacientes, no por conversaciones. Una conversación barata que nunca llega a la clínica es cara.

1. `get_patient_cost` (mes pasado y nivel `adset` por defecto). Si falla por falta de CRM, explica en una línea que hace falta Respond.io y la hoja de citas (`/vacho:setup`) y para.
2. Si viene `maturing`, dilo primero en una línea: "el mes todavía madura hasta el <complete_on>: los pacientes van a subir". No saques conclusiones duras de un mes que madura; compáralo con `previous`, que ya maduró más.
3. Tabla corta, ordenada por inversión (máximo 12 filas): conjunto, inversión, leads, agendaron, acudieron, costo por paciente, el del mes anterior (`prev_cost_per_attended`) y la lectura (`verdict`, en palabras de `verdict_legend`). Si hay `revenue`, agrega ingreso y ROAS. Debajo, el promedio de la cuenta (`average_cost_per_attended`) y los totales.
4. Lo que mueve la aguja, en 3–5 líneas:
   - **Traen pacientes baratos** (`better`): candidatos a más presupuesto en el brief, dentro del plan.
   - **Gastan sin pacientes** (`no_patients`) o **más caros** (`costlier`): candidatos a revisar o pausar. Antes de proponer la pausa, mira si el conjunto tiene pocos leads (problema de entrega) o muchos leads que no agendan (problema de atención o de público): no es lo mismo.
   - **Poca muestra** (`small_sample`): no se juzga todavía; dilo.
5. Calidad de datos: si `attended_not_filled_pct` es alto, o hay `names_with_spend_but_no_crm_match`, dilo: la lectura puede estar sesgada.
6. Cierra con la propuesta para el brief del mes (`/vacho:lanzar-mes`): qué conjuntos copiar, cuáles subir y cuáles revisar o pausar. **No pauses ni cambies nada desde aquí:** propón y espera el "sí".

Solo agregados: nunca nombres, teléfonos ni datos de salud de pacientes.
