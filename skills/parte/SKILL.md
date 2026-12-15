---
name: parte
description: Parte diario por correo. Activa, configura, prueba o cambia el correo de cada mañana de Vacho (qué mirar hoy, oportunidades, ritmo del plan), conversando y sin editar archivos a mano. Úsala cuando el usuario corra /vacho:parte o diga "quiero el parte", "mándame un resumen diario", "configura el correo de la mañana", "cambia el tope de costo por lead del parte". EN: daily brief by email; sets up, previews and sends it by conversation. Use when the user runs /vacho:parte or says "daily email", "morning brief" or "set up the daily report".
---

# Parte diario

Responde en el idioma del usuario. Corto y paso a paso: una pregunta o una acción por mensaje.

## Qué es (dilo en 2 líneas si es la primera vez)

Cada mañana, después del sync, Vacho manda un correo corto con lo que hay que mirar hoy en todos sus clientes: arriba lo urgente (y por qué pasó) y las oportunidades; abajo cómo fue ayer y el ritmo del mes contra el plan. Lo arma su computadora con los datos de ayer, sin IA: no gasta créditos.

## 1. Dónde está

Llama a `parte_status`. No leas ni abras `.env`. Con lo que devuelve:

- Si `ready` es verdadero: dile a quién llega, si incluye fines de semana y el tope de cada cliente, y pregunta qué quiere cambiar (o salta a «Probar»).
- Si no: sigue con lo que falte, en este orden.

## 2. Preguntas (solo lo que falte o lo que quiera cambiar)

1. **¿A qué correo te lo mando?** (puede ser más de uno).
2. **¿Desde qué cuenta sale?** Una cuenta de Gmail o Google Workspace suya (puede ser la misma). Si usa otro proveedor, pide el servidor SMTP y el puerto.
3. **¿También sábado y domingo?** Por defecto, no.
4. **Público del negocio por cliente** (opcional, 0.55–0.56): «¿a quién le vende: edades, mujeres/hombres/todos, en qué ciudades?». Repítelo en una línea y, con su «sí», guárdalo con `save_audience_targets` (primero sin `confirm` para mostrar qué cambia). Con eso el parte avisa cuando 20%+ del gasto de la semana se va fuera de ese público (edades, género o ubicaciones), en Meta y en Google, y si ahí los resultados salen más baratos (revisar en el CRM antes de cortar). Para verlo en el momento: `audience_breakdown`.
5. **Tope de costo por resultado por cliente** (opcional): sin tope, Vacho avisa cuando el costo de ayer pasa 1,5 veces el promedio de 30 días de cada plataforma. Con tope (`12`, o por plataforma `meta=2.5,google_ads=20`), avisa apenas lo pasa. Nunca mezcla plataformas.

## 3. Guardar

Llama a `parte_setup` con las respuestas y `on=true`, **sin** `confirm`: muestra en una lista corta qué va a quedar (correo, cuenta que envía, fines de semana, topes). Si hay `errors`, corrígelos con el usuario. Con su «sí», repite con `confirm=true`.

## 4. La contraseña (nunca por el chat)

Si `password_set` es falso:

1. **Navegador:** que cree una contraseña de aplicación con la cuenta que envía: https://myaccount.google.com/apppasswords (nombre: «Vacho parte»). Si dice que no está disponible, primero activa la verificación en 2 pasos: https://myaccount.google.com/signinoptions/twosv
2. **Terminal (PowerShell en Windows, Terminal en Mac o Linux), desde la carpeta de Vacho:** `vacho parte --clave`. La pide sin mostrarla y la guarda sola. Dile dónde está la carpeta si no lo sabe (la de `vacho_home`).
3. Que te avise cuando termine y vuelve a llamar a `parte_status`.

**Nunca** le pidas la contraseña ni la escribas tú. Si la pega en el chat: dile que la borre en https://myaccount.google.com/apppasswords, cree otra y siga el paso 2.

## 5. Probar

1. `parte_preview`: muestra el asunto y el texto tal cual (en bloque de texto). Explica en una línea qué significa lo de «Ojo hoy», si hay algo.
2. Pregunta si se lo mandas ahora de prueba. Con su «sí», `parte_send` con `confirm=true` (si ya salió hoy, `force=true`). Si falla por usuario o contraseña, casi siempre es que usó la contraseña de su cuenta y no una de aplicación.
3. Cierra con: «Desde mañana llega solo después del sync de la mañana». Si `vacho_first_steps` dice que no hay sync diario programado, ofrece `/vacho:setup` para programarlo: sin sync diario no hay parte.

Para apagarlo: `parte_setup` con `on=false` (y su «sí»).
