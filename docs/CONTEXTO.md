# Ficha de contexto del cliente

Paso 6 de los primeros pasos (`/vacho:empezar`). Toma 10 minutos por cliente.

## Para qué sirve

Vacho baja lo que pasó en tus cuentas: inversión, clics, conversaciones, leads y, si conectas el CRM, quién avanzó. Eso no dice **cómo responde el negocio** después del clic.

Sin esa información, Claude rellena el hueco con buenas prácticas genéricas. Por ejemplo, propone «un primer mensaje más cálido por WhatsApp» cuando ya hay un agente de IA respondiendo con sus propias reglas, o un recontacto automático que ya existe en borrador. La ficha evita eso: antes de recomendar mensajes, flujos o atención, Claude la lee, dice qué sabe y qué no, y pregunta si falta algo.

## Dónde vive

- En tu carpeta de Vacho: `clients/<cliente>.contexto.md`, al lado del perfil del cliente.
- Solo en tu PC. No va a GitHub ni al portal.
- Es Markdown: la puedes abrir con el Bloc de notas o cualquier editor.

## Cómo se llena

**Con Claude (recomendado).** Escribe:

```
/vacho:contexto
```

Claude te hace 2 o 3 preguntas por tanda, redacta cada sección y la guarda solo con tu «sí». Si tienes a mano el prompt de tu agente de IA o la lista de flujos de tu CRM, pásaselo: lo resume en reglas cortas.

**A mano.** En la terminal, desde tu carpeta de Vacho:

```
vacho contexto --crear --client <cliente>
```

Deja la plantilla con las 8 secciones. Las líneas que empiezan con `>` son ayudas y no cuentan como contenido. `vacho contexto --client <cliente>` te dice qué secciones faltan.

## Las 8 secciones

| Sección | Qué poner |
|---|---|
| Qué vende y a quién | Productos o servicios principales, precio aproximado y quién compra. |
| Cómo llega el cliente | WhatsApp, formulario, llamada, tienda o web, y cuál pesa más. |
| **Quién responde primero** | Una persona, un bot o un agente de IA (nombre y herramienta), horario y cuándo pasa a una persona. |
| **Reglas de la conversación** | Tono (tú o usted), qué se pregunta primero, cuántas preguntas por mensaje y qué no se dice. |
| **Flujos que ya existen** | Recontactos, asignaciones, etiquetas y mensajes automáticos; cuáles están publicados y cuáles en borrador. |
| Qué cuenta como resultado | Cita, venta, visita o matrícula, y dónde se registra (CRM, hoja). |
| Restricciones | Legales, de marca o de plataforma (por ejemplo, datos de salud o finanzas). |
| Notas | Lo que quieres que Claude recuerde de este cliente. |

Las tres en negrita son las que Claude pide antes de proponer cualquier texto o flujo.

## Ejemplos

Son ficticios. Escribe hechos y reglas cortas, no párrafos.

**Servicio de salud con agente de IA en WhatsApp**

- Quién responde primero: agente de IA «Lía» en el CRM, de 7:00 a 22:00. Pasa a una asesora cuando el paciente acepta un horario o pide hablar con una persona.
- Reglas: trata de usted, una pregunta por mensaje, primero pregunta por la molestia y después por la sede. No da precios de tratamientos por chat.
- Flujos: asignación automática a «Lía» al abrir la conversación. Recontacto a las 3 h en borrador, sin publicar.
- Restricciones: datos de salud; en anuncios no se habla de la condición de la persona.

**Tienda online sin bot**

- Quién responde primero: una persona del equipo, de lunes a sábado de 9:00 a 18:00. Fuera de horario, mensaje automático con el enlace a la tienda.
- Reglas: tutea, responde con foto del producto y enlace de pago. Nunca promete fecha de entrega sin confirmar stock.
- Flujos: etiqueta «carrito abandonado» desde la web; no hay recontacto automático.

**Academia con formulario y llamada**

- Cómo llega: formulario de la web (70%) y WhatsApp (30%).
- Quién responde primero: un asesor llama en menos de 2 horas; si no contesta, WhatsApp con plantilla aprobada.
- Qué cuenta como resultado: matrícula pagada, registrada en la hoja «Matrículas».

## Qué nunca va en la ficha

- **Credenciales:** tokens, llaves o contraseñas. Si el texto parece una, Vacho no lo guarda. Si se filtró una, revócala y crea otra.
- **Datos personales de clientes finales:** nombres, teléfonos o conversaciones. El número de WhatsApp del negocio sí puede ir.

## Mantenerla al día

Actualízala cuando cambie quién responde, se publique o apague un flujo, o cambien las reglas del agente. Pídele a Claude «actualiza la ficha de <cliente>»: cambia solo esas secciones y deja la versión anterior como `.bak`.
