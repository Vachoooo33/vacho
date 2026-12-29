---
name: setup
description: Instala y configura Vacho paso a paso (uv, carpeta de Vacho, perfiles de clientes, credenciales de solo lectura de Meta, GA4 y Google Ads, primer sync y sync diario automático). Úsala cuando el usuario corra /vacho:setup o pida instalar, configurar o conectar Vacho o un cliente nuevo. EN: installs and sets up Vacho step by step (uv, Vacho folder, client profiles, read-only credentials for Meta, GA4 and Google Ads, first sync and daily sync). Use when the user runs /vacho:setup or asks to install, set up or connect Vacho or a new client.
disable-model-invocation: true
---

Responde en el idioma del usuario (español o inglés). Reply in the user's language (Spanish or English).

# Configurar Vacho

Vacho guarda credenciales y data **solo en la PC del usuario**. Tu trabajo es guiarlo, no recibir secretos.

**Regla de oro:** nunca pidas ni aceptes tokens, contraseñas ni archivos de credenciales en el chat. El usuario los pega él mismo en sus archivos `.env`. Si alguien pega un token en el chat, dile que lo revoque y genere otro. Tampoco muestres tú los secretos: nunca hagas `cat`/`type`/`Get-Content` de un `.env` ni imprimas valores de credenciales para "verificar". Para revisar la configuración, di solo si cada variable está puesta o vacía (por ejemplo con `findstr /b /c:"META_" archivo.env` contando líneas, o leyendo los nombres sin los valores). Si un valor aparece en pantalla por error, trátalo como expuesto y pide rotarlo.

Carpeta de Vacho elegida al instalar el plugin: `${user_config.vacho_home}`
Copia del plugin (plantillas y guía): `${CLAUDE_PLUGIN_ROOT}`

Avanza un paso a la vez, confirma cada uno y salta lo que ya esté hecho.

## 1. uv (ejecuta Vacho sin crear entornos a mano)

Comprueba con `uv --version`. Si falta, pide permiso antes de instalarlo:
- Windows (PowerShell): `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`
- Mac/Linux: `curl -LsSf https://astral.sh/uv/install.sh | sh`

Después hay que reiniciar Claude Code para que el servidor MCP de Vacho arranque. La primera vez instala sus librerías y puede pasar los 30 segundos que espera Claude Code: si Vacho no aparece, dile que escriba `/mcp`, elija vacho y *Reconnect*.

## 2. Carpeta de Vacho

En `${user_config.vacho_home}` deben existir:
- `.env`: cópialo de `${CLAUDE_PLUGIN_ROOT}/.env.example` si no existe. Los valores por defecto sirven (zona horaria America/Lima, 180 días de historia, escrituras apagadas).
- `clients/`: un archivo por cliente.

Si esa carpeta es un repo de git, comprueba que `.env`, `clients/` y `data/` estén en `.gitignore`.

## 3. Un perfil por cliente

Pregunta el nombre corto del cliente (minúsculas, números, `_` o `-`; por ejemplo `clinica_sur`). Copia `${CLAUDE_PLUGIN_ROOT}/clients/_template.env.example` a `${user_config.vacho_home}/clients/<cliente>.env` y pide al usuario que **lo abra y lo complete él mismo**. Explica qué va en cada bloque:

**Para pegar las claves, ofrece `vacho conectar`** (0.58): abre en el navegador del usuario una página local donde pega cada clave; Vacho la prueba y la guarda en `clients/<cliente>.env` sin que pase por el chat. Con permiso, córrelo en segundo plano desde la carpeta de Vacho (`cd "${user_config.vacho_home}" && vacho conectar --client <cliente>`): queda abierto hasta que el usuario toca «Listo» (o 20 minutos sin uso) y al cerrar imprime qué quedó conectado (solo sí/no). Si la página no se abrió sola, dale la dirección que imprimió. Si el usuario prefiere editar el archivo, sigue como antes.

Sigue `${CLAUDE_PLUGIN_ROOT}/docs/CONECTAR.md`: es la guía para quien conecta por primera vez, con cada clic. Ve en este orden y una parte a la vez; con solo Meta ya funciona:

| Plataforma | Qué crear | Permiso mínimo |
|---|---|---|
| Meta | App (caso de uso API de marketing, sin publicar) + usuario del sistema rol Empleado con la cuenta publicitaria; token sin caducidad | Cuenta: solo «Ver rendimiento». Token: solo `ads_read` (nunca `ads_management` para leer). |
| GA4 | Proyecto de Google Cloud con Analytics Data API, login publicado (Externo) y cliente «App de escritorio» en `secrets/google-oauth-client.json`; luego `vacho google-auth --only ga4` | El usuario de Google como **Lector** en la propiedad. `GA4_CREDENTIALS_FILE` vacío. |
| Google Ads | Mismo proyecto: Google Ads API con nivel Explorador (ya no hace falta developer token); luego `vacho google-auth --only ga4,ads [--mcc …]` | Usuario con acceso de **solo lectura** a la cuenta. |
| Respond.io | Token de Developer API | Solo lee contactos y etapas. |
| Hoja de seguimiento (opcional) | El Google Sheet donde el negocio anota citas, ventas o matrículas. Pide el link y usa `results_sheet_setup`: muestra qué entendió y guarda con su «sí» | El usuario de Google como **Lector** de la hoja. |

Si el usuario se traba más de 10 minutos en un paso, anota cuál y pasa a otra parte. Advierte antes del aviso «Google no verificó esta app»: es normal con su propia app.

La guía detallada está en `${CLAUDE_PLUGIN_ROOT}/docs/GUIA.md` (sección Setup). Si solo tiene una plataforma, basta: las demás se saltan solas.

## 4. Verificar

Usa la tool `list_clients` (debe aparecer el cliente) y luego `get_blended_summary` con `date_range=yesterday`. Si una plataforma falla, el mensaje dice qué variable falta o qué permiso revisar.

## 5. Primer sync (historia de 180 días)

Es largo: hazlo por terminal, no con la tool. Con permiso del usuario:

```bash
cd "${user_config.vacho_home}" && vacho sync --client <cliente>
```

Luego `data_status` para mostrar la cobertura por plataforma y nivel (campaña, ad set, anuncio).

## 6. Sync diario automático

Ofrece programarlo (por defecto a las 07:00, hora local). Con permiso:

```bash
cd "${user_config.vacho_home}" && vacho schedule install --at 07:00
```

En Windows crea la tarea "Vacho sync" en el Programador de tareas, que corre al encender la PC si se perdió la hora. En Mac/Linux, una línea de cron. El log queda en `data/logs/sync.log`. Avisa que, después de actualizar el plugin, hay que volver a correr este comando.

## 7. Portal de clientes (opcional)

Pregunta si quiere publicar un resumen diario al portal web. Si sí: el admin del portal le da una llave `vch_...` (se muestra una vez). Pídele que la pegue **él mismo** en el `.env` de la carpeta de Vacho como `VACHO_PUBLISH_KEY=...`: nunca la pidas ni la aceptes en el chat. Luego, con permiso:

```bash
cd "${user_config.vacho_home}" && vacho publish --client <cliente> --dry-run
```

Muéstrale el resumen y, con su OK, corre lo mismo sin `--dry-run`. Si ya programó el sync, vuelve a correr `vacho schedule install` para que también publique cada día.

## 8. Ficha de contexto

Ofrece `/vacho:contexto` para cada cliente: quién responde los mensajes (persona, bot o agente de IA), sus reglas y los flujos que ya existen. Sin ficha, Claude no debe proponer mensajes ni flujos. Guía con ejemplos: `${CLAUDE_PLUGIN_ROOT}/docs/CONTEXTO.md`.

## 9. Cierre

Resume qué quedó configurado, qué plataformas funcionan por cliente, si cada uno tiene su ficha y qué falta. Sugiere probar `/vacho:reporte-semanal`.
