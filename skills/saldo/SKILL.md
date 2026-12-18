---
name: saldo
description: Saldo de las cuentas publicitarias. Dice cuánta plata le queda a la cuenta de Meta (prepago o límite de gasto) y de Google Ads (presupuesto de la cuenta) antes de que los anuncios se detengan, y para cuántos días alcanza al gasto actual. Úsala cuando pidan "/saldo", "cuánto saldo le queda a la cuenta", "cuánto presupuesto queda en Meta", "se va a acabar el saldo". EN: money left in the Meta and Google Ads accounts before ads stop, and how many days it lasts. Use for "account balance", "how much budget is left in the account".
argument-hint: "[cliente]"
---

Responde en el idioma del usuario (español o inglés). Corto.

1. Si no está claro el cliente, llama a `list_clients`. Luego llama a `account_funds` (cliente: `$ARGUMENTS` si viene).
2. Por cada cuenta, una línea: plataforma, cuánto queda (`remaining`, en `currency`) y de qué tipo (`kind_text`), y cuántos días alcanza (`days`) con el gasto promedio de 7 días (`avg_day_7d`).
   - `days` de 3 o menos, o `remaining` en 0: dilo primero y recomienda recargar o subir el límite hoy, con el link `billing`.
   - `kind` `sin_limite`: no hay tope en la cuenta, se cobra a la tarjeta o por factura; no hay saldo que vigilar.
   - `kind` `no_disponible` (Google pagado por adelantado): la plataforma no publica ese saldo por API; da el link `billing` para verlo en Facturación.
   - `remaining` vacío con `kind` `prepago`: no se pudo leer el texto del saldo; muestra `detail` y el link.
   - `status` `error`: di qué plataforma falló y el mensaje, sin inventar causas.
3. No lo confundas con el plan del mes: si preguntan cuánto queda del plan, eso es el ritmo del parte (`parte_preview`).
4. Cierra en una línea: el parte de cada mañana avisa solo cuando el saldo alcance para 3 días o menos.
