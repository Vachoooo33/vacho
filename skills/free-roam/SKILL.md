---
name: free-roam
description: Free Roam ***** EXPERIMENTAL, puede cometer errores *****. Carga el plan de medios del mes de un cliente y deja que Vacho maneje solo los presupuestos y las keywords de Google Ads, una vez al día, sin pasarse del plan. Úsala cuando pidan activar o revisar Free Roam, cargar un media plan o ver qué hizo Free Roam. EN: Free Roam, EXPERIMENTAL and may make mistakes: loads the month's media plan and lets Vacho manage Google Ads budgets and keywords once a day without exceeding the plan. Use to turn on or review Free Roam, load a media plan or see what it did.
argument-hint: "[cliente]"
---

Responde en el idioma del usuario (español o inglés). Reply in the user's language (Spanish or English).

# Free Roam ***** EXPERIMENTAL *****

Empieza siempre con esta línea, tal cual: **Free Roam ***** EXPERIMENTAL ***** — puede cometer errores. Revisa el changelog.**

## 1. Plan de medios (obligatorio)

Sin plan del mes, Free Roam no toca nada. Si `get_media_plan` devuelve `null`:

- Pide el plan: puede ser un Excel, una captura o texto. Por cada línea necesitas:
  - plataforma (`google_ads` o `meta`);
  - tipo de campaña (Search, PMax, Demand Gen…);
  - tope mensual en la moneda de la cuenta;
  - CPL objetivo: un número, o `since_launch` para usar el promedio desde que se prendió;
  - opcional: ids de campañas exactas.
- Contexto del negocio (`context`): qué vende el cliente y a quién; `protect` = servicios que ofrece y que nunca se niegan ni se pausan (ej. "instalación", "mantenimiento"); `block` = lo que no ofrece y nunca se agrega como keyword; `negative_words` = palabras de intención equivocada que se niegan aunque gasten poco (ej. empleo, trabajo, gratis, curso, pdf). Esa lista la aprueba el usuario: propónla a partir de "Palabras negativas sugeridas" del último reporte y nunca agregues una palabra que pueda ser un servicio del cliente. Pregúntalo si no lo sabes y usa lo que ya mostró la auditoría (grupos, servicios).
- Contactos que Google Ads no cuenta (`context.contact_events`, opcional): eventos clave de GA4 como clics a WhatsApp o llamadas, con un peso de 0 a 1 = cuánto vale uno frente a una conversión de Ads (ej. `{"whatsapp_click": 0.3}`). Pregunta qué eventos clave tiene la propiedad y cuál importa Google Ads (ese **no** va, se contaría dos veces). Explica que solo **protegen**: un término o keyword con contactos en GA4 no se niega ni se pausa, y el reporte muestra el costo por contacto. Nunca suben presupuestos ni agregan keywords. Requiere GA4 vinculado con Google Ads.
- Modo de cada línea (pregúntalo siempre):
  - `deliver` = **gastar el plan** (por defecto): sube hacia el ritmo del plan aunque el CPL no sea el mejor. Nunca se pasa.
  - `efficiency` = **eficiencia de costo por resultado**: sube solo si el CPL está bajo el objetivo y la campaña pierde impresiones por presupuesto; baja si el CPL se pasa 30%. Avisa claro: **puede no gastar todo el plan**; para aprovechar el saldo, la auditoría propone pruebas para crecer.
- Si falta algo, repregunta. No inventes topes ni CPL.
- Léele el plan de vuelta en una tabla y pide un sí antes de llamar a `set_media_plan`.

## 2. Vista previa

`free_roam_run` con `execute=false`. Google valida cada cambio (validate_only) y no cambia nada. Muestra:

1. Por línea: plan, gastado en el mes, saldo, días que quedan, tope diario de hoy y CPL objetivo.
2. La tabla de cambios: tipo, qué, antes → después, por qué y resultado.
3. Las dudas (`questions`) como preguntas directas al usuario.

## 3. Ejecutar

Solo con un sí explícito: `free_roam_run` con `execute=true`. Desde ahí corre solo cada día después del sync, si `FREE_ROAM_ENABLED=true` está en el perfil del cliente y la tarea diaria está instalada (`vacho schedule install`).

## 4. Revisar lo que hizo

`free_roam_report` devuelve el último reporte. Cada cambio también queda en `changelog/vacho_changes.csv`.

## Reglas

- En modo `deliver`, gastar el plan es parte del trabajo: Free Roam sube el presupuesto hacia el ritmo del plan aunque el CPL no sea el mejor. En modo `efficiency`, si la proyección queda bajo el plan, ofrece la auditoría para aprovechar el saldo. Si el reporte dice que el presupuesto no es el límite, propone qué explorar (ver `explore`) y ofrece correr la auditoría.

- El plan es el techo: nunca propongas pasarlo. Si el usuario quiere más gasto, primero se cambia el plan.
- Métrica de plataforma ≠ métrica de negocio. Si hay CRM (`get_crm_funnel`), compara el CPL de plataforma con el costo por resultado real del negocio (`get_real_cost`) antes de celebrar.
- Con menos de 5 conversiones en 14 días, Free Roam no sube presupuesto. No lo fuerces.
- Meta todavía no corre: el plan se guarda, pero falta el token de escritura y su motor.
- En salud, revisa que las keywords agregadas no rompan las políticas de Google. Si Google rechaza una, explícalo.
