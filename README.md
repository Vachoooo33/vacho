<p align="right"><b>Español</b> · <a href="README.en.md">English</a></p>

<a href="https://crowbar.pe/vacho/"><img src="docs/img/portada-es.jpg" alt="Vacho. Pregúntale a Claude cómo van tus anuncios. Gratis, open source, corre en tu PC."></a>

# Vacho

**fun way of running ads**

Vacho conecta Claude con tus cuentas de **Meta Ads, Google Ads, GA4, Search Console y tu CRM**. Preguntas con tus palabras y te responde con los números reales de tus cuentas.

> **Tú:** ¿Qué anuncio me trae clientes, no solo mensajes?
>
> **Claude + Vacho:** El de mensajes más baratos trajo 2 ventas. El segundo cuesta 30% más por mensaje y trajo 11. ¿Quieres que prepare el ensayo para pasarle presupuesto?
>
> <sub>Respuesta de ejemplo.</sub>

**[Instálalo](https://crowbar.pe/vacho/#instalar)** · [Manual](https://crowbar.pe/vacho/manual/) · [Conectar tus cuentas](docs/CONECTAR.md) · [Novedades](https://crowbar.pe/vacho/manual/#novedades)

<a href="https://crowbar.pe/vacho/#trailer"><img src="docs/img/trailer-es.jpg" width="640" alt="Ver el trailer de Vacho, 30 segundos con sonido"></a>

## Qué hace

- **Te dice qué se movió y por qué.** Por campaña, conjunto o anuncio, y entre plataformas, con GA4 como métrica común.
- **Mide el costo real.** Cruza la inversión con tu CRM (Respond.io o una hoja de Google) y muestra cuánto costó cada cita, venta o matrícula.
- **Encuentra lo que se escapa.** UTMs que no llegan a GA4, anuncios cansados, términos de Google Ads que gastan sin traer nada.
- **Arma el reporte.** KPIs, lectura y recomendaciones, listo para tu equipo o tu cliente.
- **Hace cambios, si tú quieres.** Pausar, mover presupuesto o editar anuncios: primero un ensayo, después tu «sí», y todo queda en un registro.

Guarda tu data diaria en una base local (DuckDB), que puedes exportar a Excel o Power BI.

## Seguridad

- **Corre en tu PC.** Tus tokens se quedan en tu máquina y no hay un servidor nuestro en el medio. Lo que Claude lee para responderte pasa por tu cuenta de Claude, como en cualquier chat.
- **Solo lectura por defecto.** Los cambios se activan por cliente. En Meta, el presupuesto diario sube como máximo 20% por día; para pasar de ahí, Vacho te muestra el riesgo y espera otro «sí».
- **Una excepción, apagada de fábrica.** Free Roam es experimental: si lo enciendes, ajusta presupuestos y keywords de Google Ads una vez al día sin preguntarte cada vez, siempre dentro del plan que fijaste.
- **Código abierto.** Léelo antes de instalarlo: [Apache-2.0](LICENSE).

## Instalar

**Lo más fácil:** entra a [crowbar.pe/vacho](https://crowbar.pe/vacho/#instalar). Claude lo instala por ti, sin terminal ni cuenta de GitHub. Necesitas un plan de pago de Claude.

**A mano**, con [uv](https://docs.astral.sh/uv/) instalado, dentro de Claude Code:

```bash
/plugin marketplace add Vachoooo33/vacho#estable
```

```bash
/plugin install vacho@vacho
```

Te pide la **carpeta de Vacho**, donde vivirán `.env`, `clients/` y `data/` en tu PC (por ejemplo `Documentos/vacho`). Después escribe:

```bash
/vacho:empezar
```

Te explica qué hace Vacho, revisa qué te falta y te da el siguiente paso.

<details>
<summary><b>Instalar en Claude Desktop, sin plugin</b></summary>

Necesitas Python 3.11 o superior.

**1. Clona el repo e instala.** En Windows, usa PowerShell:

```bash
git clone https://github.com/Vachoooo33/vacho.git
```

```bash
cd vacho
```

```bash
python -m venv .venv
```

```bash
.venv\Scripts\pip install -e .
```

En Mac o Linux, el último paso es `.venv/bin/pip install -e .`

**2. Configura las credenciales.** Copia `.env.example` como `.env`. Luego, por cada cliente, copia `clients/_template.env.example` como `clients/<cliente>.env` y rellena sus tokens. Esos archivos nunca se suben a git.

**3. Conecta Vacho a Claude Desktop.** Abre **Settings → Developer → Edit Config** y agrega:

```json
{
  "mcpServers": {
    "ads-readonly": {
      "command": "C:\\ruta\\a\\vacho\\.venv\\Scripts\\vacho.exe",
      "env": { "VACHO_HOME": "C:\\ruta\\a\\vacho" }
    }
  }
}
```

En Mac o Linux, el comando es `/ruta/a/vacho/.venv/bin/vacho`.

**4. Prueba.** Reinicia Claude Desktop y pídele: *"usa list_clients"*.

**5. Guarda tu data en local (opcional).** Con `vacho sync --client <cliente>` bajas los últimos 180 días a `data/vacho.duckdb`. Después, Claude responde desde ahí con `get_stored_performance` y `query_data`. Para que se actualice solo cada mañana: `vacho schedule install --at 07:00`.

</details>

<details>
<summary><b>Actualizar y canales</b></summary>

Desde tu carpeta de Vacho, en la terminal:

```bash
vacho update
```

Actualiza el plugin, el comando `vacho` y la tarea diaria de una vez, y te dice qué cambió. Después reinicia Claude Code (o `/reload-plugins`).

Hay dos canales: **estable** (por defecto: lo que ya corrió con cuentas reales sin errores nuevos) y **beta** (`main`, donde se desarrolla en vivo). `vacho update --canal beta` o `--canal estable` lo cambia y lo recuerda. Si una versión te da problemas, `vacho update --version 0.43.1` vuelve a esa versión, solo esa vez.

</details>

## Documentación

| | |
|---|---|
| [Manual](https://crowbar.pe/vacho/manual/) | Atajos, comandos, límites y novedades por versión |
| [Conectar tus cuentas](docs/CONECTAR.md) | Meta, GA4, Google Ads, Respond.io y Search Console, paso a paso |
| [Ficha de contexto](docs/CONTEXTO.md) | Lo que Claude debe saber de cada negocio antes de recomendar |
| [Guía técnica](docs/GUIA.md) | Cada token, herramienta, guardrail y decisión de diseño |
| [Filosofía](docs/FILOSOFIA.md) | Los seis principios con los que se decide qué entra en Vacho |
| [Roadmap](ROADMAP.md) | Qué salió en cada versión y qué sigue |

Los atajos tienen nombre en español, pero puedes pedir todo en inglés («weekly report»): Claude encuentra la herramienta y te responde en tu idioma.

**¿Encontraste un error?** Corre `/vacho:errores`, que arma un resumen sin tokens, y [abre un issue](https://github.com/Vachoooo33/vacho/issues).

<details>
<summary><b>Desarrollo y pruebas</b></summary>

```bash
pip install -e ".[dev]"
```

```bash
pytest -q
```

</details>

---

Hecho en Lima por [CROWBAR](https://crowbar.pe). ¿Prefieres que lo instalemos y manejemos por ti? [Escríbenos](https://crowbar.pe/contacto/).

Licencia [Apache-2.0](LICENSE). Vacho es un proyecto independiente que usa las APIs públicas oficiales de Meta y Google, y no está afiliado a ellas. Ver [NOTICE](NOTICE).
