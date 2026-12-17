# WhatsApp ref: del clic en Google al agendado en WhatsApp

WhatsApp no trae el clic del anuncio pegado. Estas piezas construyen el puente para que Google Ads
aprenda de los contactos que **agendan**, no solo de los que tocan el botón.

```
Clic en anuncio (gclid) → tu web → toca WhatsApp → mensaje con «(ref K7P2Q)»
      │                                   │
      └── wa-ref.js manda ref + gclid ────┴──► hoja, pestaña Clics   (Code.gs)
Tu CRM guarda el primer mensaje → al agendar, escribe una fila ──► pestaña Agendados
Fórmulas cruzan ref → gclid ──► pestaña Para Google Ads ──► subida programada en Google Ads
```

No viaja ningún dato personal: solo el código, los ids de clic, las UTM y la ruta de la página.

## Piezas

| Archivo | Dónde va | Qué hace |
|---|---|---|
| `wa-ref.js` | Tu web (Google Tag Manager, etiqueta HTML personalizada, o antes de `</body>`) | Guarda el gclid/UTM de la visita (90 días) y, al tocar un link de WhatsApp, agrega `(ref XXXXX)` al mensaje y avisa a la hoja |
| `Code.gs` | La hoja: Extensiones → Apps Script | Recibe cada clic y lo escribe en la pestaña **Clics** |

## Puesta en marcha

1. **Hoja.** Pestañas `Clics`, `Agendados` (fecha, id_contacto, primer_mensaje, etapa), `Cruce`,
   `Para Google Ads` y `Ajustes`. Las fórmulas están en `Cruce!A2:G2` y `Para Google Ads!A3`
   (la hoja en configuración regional inglés, separador coma).
2. **Apps Script.** Pega `Code.gs` → *Implementar* → *Nueva implementación* → *App web*,
   ejecutar como **tú**, acceso **cualquier persona**. Copia la URL `/exec`.
3. **Web.** Antes del script:
   `<script>window.WAREF={endpoint:"https://script.google.com/macros/s/…/exec"}</script>`
   Funciona con links `wa.me`, `api.whatsapp.com`, `web.whatsapp.com` y `whatsapp://`.
   Los links cortos (`wa.link/…`) redirigen y el código no viaja en ellos: agrega cada uno con su
   destino real en `WAREF.links`, por ejemplo `links:{"wa.link/abc123":"https://api.whatsapp.com/send?phone=…&text=…"}`
   (el destino es la dirección que queda en el navegador al abrir el link corto).
   Los botones que abren WhatsApp con JavaScript (sin `<a href>`) no se ven: conviértelos en links.
4. **CRM (ejemplo Respond.io).** Un flujo al abrirse la conversación guarda
   `{{$conversation.first_incoming_message}}` en un campo del contacto si contiene `ref `.
   Si contiene `(ref G`, la visita traía un clic de Google Ads (gclid, gbraid o wbraid de los
   últimos 90 días): ponle una etiqueta, por ejemplo «Google Ads». Los demás códigos nunca empiezan con G.
   Otro flujo, al pasar a la etapa de agendado, agrega una fila a `Agendados` con fecha,
   id del contacto, ese campo y la etapa.
5. **Google Ads.** Objetivos → Conversiones → nueva acción de **importación** (clics, otras fuentes
   o CRM), primero como **secundaria**. Luego Cargas → Programaciones → Google Sheets, con el formato
   de `Para Google Ads`. Pásala a principal cuando lleguen conversiones parecidas a las reales.

## Probar sin gastar un clic

Abre tu web con `?gclid=PRUEBA123&utm_source=google` al final, toca WhatsApp y revisa:
el mensaje trae `(ref …)`, aparece una fila en `Clics` y, cuando el contacto llega a agendado,
una fila en `Para Google Ads`. Google Ads rechaza un gclid inventado al subir: para la prueba final
usa un clic real.

## Límites

- Si la persona borra el `(ref …)` del mensaje, ese contacto queda sin rastro.
- iPhone: a veces Google manda `gbraid`/`wbraid` en lugar de `gclid`. Se guardan en `Clics`, pero la
  subida desde Sheets solo usa `gclid`.
- El clic y la conversión deben estar a menos de 90 días.
