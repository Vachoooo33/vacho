# Conectar tus cuentas a Vacho

Guía para conectar tus cuentas la primera vez, sin experiencia técnica. Vacho funciona con una sola plataforma: empieza por **Meta** y suma las demás cuando quieras.

| Parte | Qué te da | Tiempo la primera vez |
|---|---|---|
| 1. Meta Ads | Inversión, resultados y costo por campaña, conjunto y anuncio | 20–30 min |
| 2. GA4 | Sesiones y key events por fuente y campaña; cruce con tus anuncios | 25–35 min |
| 3. Google Ads (opcional) | Campañas, keywords, auditoría | 15 min más (usa el proyecto de la parte 2) |
| 4. Respond.io (opcional) | Del anuncio a la cita: embudo y costo por agendado | 10 min |
| 5. Search Console (opcional) | Qué búsquedas de Google traen gente gratis a tu web, y dónde crecer | 10 min (usa el proyecto de la parte 2) |

Los menús de Meta y Google cambian de nombre seguido. Si un botón no se llama exactamente igual, busca el más parecido. Si te trabas más de 10 minutos en un paso, anota cuál fue y sigue con otra parte.

---

## Antes de empezar

- **Vacho instalado** desde [crowbar.pe/vacho](https://crowbar.pe/vacho/) y `/vacho:setup` corrido una vez en Claude (pestaña Code). Eso crea tu carpeta de Vacho y el archivo de tu primer cliente.
- **Una cuenta con gasto reciente.** Si la cuenta no invirtió en los últimos 30 días, Vacho no tiene nada que mostrarte.
- **Ser administrador** del portafolio comercial de Meta (Business Manager) donde está la cuenta publicitaria. Si no lo eres, pídele a quien sí lo es que haga la parte 1 contigo.
- **Solo cuentas tuyas o de clientes que te autorizaron.** No conectes cuentas de tu empleador sin su permiso.
- **Regla de oro: los tokens van en tu archivo, nunca en el chat.** Ni con Claude, ni por WhatsApp, ni en una captura. Si uno se filtra, genéralo de nuevo ese mismo día.

### La forma fácil: `vacho conectar` (desde la 0.58)

Pídele a Claude «abre vacho conectar» o corre en tu carpeta de Vacho:

```bash
vacho conectar
```

Se abre una página en tu navegador (solo funciona en tu computadora). Ahí eliges o creas el cliente y pegas cada clave: Vacho la prueba con la plataforma, te dice el nombre de la cuenta que encontró y la guarda en el archivo del cliente. Nunca la muestra de vuelta. Para Google, sube el archivo de la app de Google (la parte 2 de esta guía, o te lo da tu agencia) y toca «Conectar Google». Cuando termines, toca «Listo».

Las partes de abajo siguen sirviendo para **crear** cada clave; `vacho conectar` es el lugar para **pegarla**. Si prefieres editar el archivo a mano, sigue leyendo.

### Dónde pegar las credenciales (a mano)

En tu carpeta de Vacho (Windows: `Documentos\vacho`; Mac y Linux: `~/Documents/vacho` o `~/vacho`) está `clients/<tu-cliente>.env`. Ábrelo así:

- **Windows:** clic derecho → *Abrir con* → *Bloc de notas*.
- **Mac:** clic derecho → *Abrir con* → *TextEdit*. Antes de pegar, en el menú *Formato* elige *Convertir a texto sin formato*.

Cada línea es `NOMBRE=valor`, sin espacios ni comillas. Guarda con Ctrl+S (Windows) o Cmd+S (Mac).

### Cómo correr un comando

Algunos pasos usan un comando `vacho …`. Tienes dos opciones:

- **Con Claude** (pestaña Code, en tu carpeta de Vacho): escríbele «corre `vacho …` en mi carpeta de Vacho». Te pedirá permiso; acepta.
- **Tú mismo:** en Windows, abre tu carpeta de Vacho, haz clic en la barra de dirección, escribe `powershell` y Enter. En Mac, abre Terminal y escribe `cd ~/Documents/vacho`. Ahí pega el comando.

---

## 1. Meta Ads (solo lectura)

Vas a crear tres cosas: una **app** (la "llave" que Meta pide para usar su API), un **usuario del sistema** (un usuario robot que solo ve tus números) y un **token** (la contraseña de ese robot). Ninguna necesita revisión de Meta: Vacho solo lee cuentas de tu propio portafolio.

**1.1 Crea la app.** Entra a [developers.facebook.com](https://developers.facebook.com) → *Mis apps* → *Crear app*. Nómbrala `Vacho lectura`. En el caso de uso, elige **Crear y administrar anuncios con la API de marketing** (si te pregunta el tipo, *Negocios*). Conéctala a tu portafolio comercial. No hace falta publicarla.

**1.2 Copia la clave secreta.** En la app: *Configuración de la app* → *Básica* → *Clave secreta de la app* → *Mostrar*. Pégala en `vacho conectar` («Clave secreta de la app») o en tu archivo como `META_APP_SECRET=`. Si manejas varios negocios, cada uno tiene su app: su clave va en el perfil de ese cliente. Sirve para que, si alguien roba tu token, no le funcione sin esta clave.

**1.3 Crea el usuario del sistema.** Entra a [business.facebook.com/settings](https://business.facebook.com/settings) → *Usuarios* → *Usuarios del sistema* → *Agregar*. Nombre: `vacho-lectura`. Rol: **Empleado** (no administrador).

**1.4 Dale solo la cuenta publicitaria.** Con `vacho-lectura` elegido: *Asignar activos* → *Cuentas publicitarias* → tu cuenta → marca solo **Ver rendimiento**. No marques *Administrar campañas*.

**1.5 Genera el token.** Con `vacho-lectura` elegido: *Generar nuevo token* → app `Vacho lectura` → caducidad **Nunca** → permisos: marca **solo `ads_read`**. Copia el token y pégalo como `META_ACCESS_TOKEN=`. Meta lo muestra una sola vez.
- Si tu app no aparece en la lista: *Cuentas* → *Apps* → `Vacho lectura` → *Asignar personas* → `vacho-lectura`, y vuelve a intentarlo.
- Si tu portafolio tiene otro administrador, Meta puede pedirle que **apruebe** el token. Avísale: la solicitud vence a los 7 días.

**1.6 El ID de la cuenta.** Abre el Administrador de anuncios: en la dirección del navegador aparece `act=` seguido de números. Pega esos números como `META_AD_ACCOUNT_ID=`.

**1.7 Prueba.** En Claude, abre una conversación nueva y pregunta: «usa list_clients» y luego «¿cómo van mis campañas de Meta en los últimos 7 días?». Si responde con números, Meta está listo. Después baja la historia (180 días, unos minutos): `vacho sync --client <tu-cliente>`.

**1.8 Hacer cambios desde Vacho (opcional).** Leer y cambiar usan llaves distintas. Crea **otro** usuario del sistema (`vacho-cambios`, rol Empleado), asígnale la cuenta con **Administrar campañas** y genera su token con la misma app y los permisos `ads_read` y `ads_management`. Pégalo en `vacho conectar` → *Cambios desde Vacho*. Para encenderlo en tu computadora, `VACHO_ENABLE_WRITES=true` en el `.env` de tu carpeta de Vacho y reinicia Claude. Reglas y límites: [GUIA.md](GUIA.md#fase-2-escrituras-con-guardrails-meta).

| Si ves este error | Qué significa | Qué hacer |
|---|---|---|
| «Error inesperado» o código 2 | Meta tuvo un tropiezo; no son tus llaves | Corre el mismo comando otra vez: sigue desde el último día guardado. Desde la 0.60.2 Vacho reintenta solo y, si no puede, el resultado trae `diagnosis` con la causa |
| La clave secreta es de otra app | El `.env` guarda la clave de la app de otro cliente | Pega la clave de la app que creó este token |
| Código 190, token inválido | Token mal copiado, vencido o revocado | Genera uno nuevo (1.5) y pégalo completo |
| Falta permiso / `ads_read` | El token no tiene `ads_read` | Repite 1.5 marcando `ads_read` |
| No tiene acceso a la cuenta | Falta asignar la cuenta al usuario del sistema | Repite 1.4 |
| Responde, pero todo en cero | La cuenta no gastó en ese periodo | Prueba con «últimos 30 días» |

---

## 2. GA4 (con tu login de Google)

Google pide que cada herramienta tenga su propio **proyecto en Google Cloud**. Es gratis y se hace una sola vez; Google Ads usa el mismo.

**2.1 Crea el proyecto.** Entra a [console.cloud.google.com](https://console.cloud.google.com) con la cuenta de Google que ve tu GA4 → selector de proyectos (arriba) → *Proyecto nuevo* → nombre `vacho` → *Crear*. Asegúrate de que quede seleccionado.

**2.2 Activa la API.** Menú → *APIs y servicios* → *Biblioteca* → busca **Google Analytics Data API** → *Habilitar*.

**2.3 Prepara el login.** Menú → *Google Auth Platform* (o *Pantalla de consentimiento de OAuth*):
- *Desarrollo de la marca*: nombre `Vacho`, tu correo como soporte y como contacto.
- *Público*: **Externo**, y luego **Publicar app**. Si se queda "En prueba", el permiso vence a los 7 días y tendrías que repetir el paso 2.5.

**2.4 Crea el cliente.** En *Google Auth Platform* → *Clientes* → *Crear cliente* → tipo **App de escritorio** → nombre `vacho-pc` → *Crear* → **Descargar JSON**. En tu carpeta de Vacho crea una carpeta `secrets` y guarda el archivo ahí con el nombre `google-oauth-client.json`.

**2.5 Inicia sesión.** Corre (ver "Cómo correr un comando"):

```
vacho google-auth --only ga4
```

Se abre el navegador. Entra con tu cuenta de Google. Verás **«Google no verificó esta app»**: es normal, porque la app es tuya y no se publica para otros. Toca *Configuración avanzada* → *Ir a Vacho* → *Continuar*. Solo pide **ver** tus datos de Analytics. Vacho guarda el permiso en tu `.env` sin mostrarlo.

**2.6 El ID de la propiedad.** En GA4: *Administrar* → *Detalles de la propiedad* → el **ID de la propiedad** (solo números, no el `G-XXXX`). Pégalo en tu archivo como `GA4_PROPERTY_ID=`. Deja `GA4_CREDENTIALS_FILE=` vacío.

**2.7 Prueba.** En Claude: «¿cuántas sesiones y key events tuve ayer en GA4, por fuente?». Si dice que no tienes acceso, la cuenta con la que iniciaste sesión necesita al menos rol **Lector** en esa propiedad (*Administrar* → *Administración de acceso a la propiedad*).

---

## 3. Google Ads (opcional)

**3.1** En tu proyecto `vacho` de Google Cloud: *Biblioteca* → **Google Ads API** → *Habilitar*. En la página de la API, *Descripción general* → solicita el nivel de acceso **Explorador**. Suele aprobarse en minutos.

**3.2** Vuelve a iniciar sesión pidiendo Google Ads y GA4 juntos (el login nuevo reemplaza al anterior, así que incluye todo lo que uses):

```
vacho google-auth --only ga4,ads
```

Si manejas tus cuentas desde un administrador (MCC), agrega su número: `--mcc 123-456-7890`.

**3.3** En tu archivo pon `GOOGLE_ADS_CUSTOMER_ID=` con el número de la cuenta (arriba a la derecha en Google Ads, sin guiones).

**3.4** Prueba: «audita mi Google Ads de los últimos 30 días». Por seguridad, usa una cuenta de Google con acceso de **solo lectura** a Google Ads: Google no tiene un permiso de solo lectura para la API.

**3.5 Si un cliente prefiere no agregar a nadie en su cuenta** (desde la 0.60.2): entra con el correo del propio cliente, solo para él. No hace falta administrador (MCC) ni invitaciones, y tu inicio de sesión para los demás clientes no se toca.

```
vacho google-auth --client <cliente> --cuenta 123-456-7890
```

En la página de Google elige el correo que ya abre esa cuenta de Google Ads. Vacho comprueba que puede leerla y recién ahí guarda; si no puede, no guarda nada. El cliente corta el acceso cuando quiera en [myaccount.google.com/connections](https://myaccount.google.com/connections). Desde ese momento, todo lo de Google de ese cliente (GA4, Search Console, su hoja) va con ese correo.

---

## 4. Respond.io (opcional)

**4.1** En Respond.io: *Settings* → *Integrations* → *Developer API* → crea un token. Pégalo como `RESPONDIO_API_TOKEN=`. Vacho solo lee contactos y etapas.

**4.2** Prueba: «¿cómo va mi embudo del CRM este mes?». Para que cada contacto tenga su anuncio de origen, mira la sección *CRM* de [docs/GUIA.md](GUIA.md).

**4.3** Opcional: si el negocio anota sus citas, ventas o matrículas en un Google Sheet, dile a Claude «esta es la hoja de seguimiento de <cliente>» y pega el link (también está en `vacho conectar`). Vacho te muestra qué entendió y la usa solo con tu «sí».

Leer conversaciones (tiempos de respuesta del equipo) son datos sensibles: Vacho no lo hace sin una autorización escrita del negocio (`SENSITIVE_DATA_AUTH`, ver la plantilla del cliente).

---

## 5. Search Console (opcional)

Search Console es el informe gratis de Google sobre tu web en el buscador: con qué búsquedas apareces, cuántos clics te dieron y en qué posición. Vacho solo lo **lee**.

**5.1** En tu proyecto `vacho` de Google Cloud: [Biblioteca](https://console.cloud.google.com/apis/library/searchconsole.googleapis.com) → **Google Search Console API** → *Habilitar*.

**5.2** Vuelve a iniciar sesión, sin `--only`, para que el permiso incluya Search Console y todo lo demás:

```
vacho google-auth
```

El login nuevo **reemplaza** al anterior. Si usas `--only`, Vacho pierde lo que no nombres: por ejemplo, tu hoja de seguimiento (Google Sheets) o Drive.

O en `vacho conectar` → Google, con la casilla *Search Console* marcada → *Conectar Google*.

**5.3** La cuenta con la que iniciaste sesión debe ver la propiedad: en [Search Console](https://search.google.com/search-console) → *Configuración* → *Usuarios y permisos* → *Agregar usuario* con permiso **Restringido** (basta para leer).

**5.4** La propiedad del cliente, tal como la escribe Search Console: `sc-domain:tudominio.com` (propiedad de dominio) o `https://www.tudominio.com/` (prefijo de URL, con la barra final). Ponla en `vacho conectar` → Google, o como `GSC_SITE_URL=` en el archivo del cliente. Si no sabes cuál es, pídele a Claude «¿qué propiedades de Search Console veo?».

**5.5** Opcional: las palabras de tu marca, para separar quien ya te conoce de quien te encuentra por lo que busca: `GSC_MARCA=tu marca,otra forma de escribirla`.

**5.6** Prueba: «sincroniza Search Console de <cliente>» y luego «¿qué búsquedas me traen más clics y dónde puedo crecer?».

---

## Si te trabas

Cuéntanos tres cosas: la parte y el paso (por ejemplo, «1.5»), el mensaje de error tal como sale, **sin tokens**, y qué esperabas que pasara. Una captura sirve si no muestra ningún token ni clave.

Para dejar el sync diario automático: `vacho schedule install --at 07:00`. Para desinstalar todo: [crowbar.pe/vacho](https://crowbar.pe/vacho/#desinstalar).
