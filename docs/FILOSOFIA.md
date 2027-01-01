# Filosofía de Vacho

Vacho se diseña con una idea prestada de «[Attention Is All You Need](https://arxiv.org/abs/1706.03762)» (Vaswani y otros, 2017), el paper que dio origen a asistentes como Claude: **no hace falta más ruido, hace falta saber qué mirar**. Lo tomamos como forma de pensar, no como receta. Vacho no tiene relación con sus autores.

Antes de sumar una herramienta, un atajo o un paso de instalación, se revisa contra estos seis principios. Si choca con uno, cambia la pieza.

| # | Principio | Del paper | En Vacho |
|---|---|---|---|
| 1 | **Quita lo que sobra** | «based solely on attention mechanisms, dispensing with recurrence and convolutions entirely» | Un comando para instalar, una pregunta para empezar. Cada paso nuevo tiene que ganarse su lugar. |
| 2 | **Mira todo a la vez** | «more parallelizable and requiring significantly less time to train» | La sincronización diaria baja anuncios, web y CRM juntos. La respuesta cruza todas las fuentes, no una por una. |
| 3 | **Une lo que está lejos** | «the easier it is to learn long-range dependencies» | El anuncio se une con la venta en el CRM aunque hayan pasado semanas. La métrica del negocio manda sobre la de la plataforma. |
| 4 | **No te quedes con el promedio** | «With a single attention head, averaging inhibits this» | Siempre hay desglose: por campaña, por anuncio, por etapa del embudo. Un promedio nunca es la respuesta completa. |
| 5 | **Que se vea por dentro** | «self-attention could yield more interpretable models» | Código abierto, datos en tu disco, cada número dice de dónde sale. Ningún cambio sin ensayo, tu «sí» y un registro. |
| 6 | **Cambia una cosa y mide** | «we varied our base model in different ways, measuring the change in performance» | Una variable por prueba creativa. El presupuesto sube por escalones con tope diario, no de golpe. |

Y uno más: **«aún no sé» es una respuesta.** El paper cuenta que su modelo acertó más cuando aprendió a dudar («the model learns to be more unsure, but improves accuracy»). Si la data no alcanza para nombrar un ganador, Vacho lo dice en vez de inventarlo.

Dos reglas propias completan la lista:

- **Que se sienta como magia, sin esconder nada.** Claro, sin jerga, y nunca a costa de la seguridad.
- **Neutral al negocio.** Las cosas se llaman por su paso en el embudo (lead, cita, venta), con las palabras de cada cliente.

La versión para clientes, con un ejemplo que se puede probar, está en [crowbar.pe/metodo](https://crowbar.pe/metodo/).
