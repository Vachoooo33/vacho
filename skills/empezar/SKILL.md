---
name: empezar
description: Bienvenida y primeros pasos con Vacho / Welcome and first steps. Explica qué es Vacho, para qué sirve y qué puede hacer, revisa en qué paso va la instalación y da el siguiente paso, uno a la vez. Úsala cuando el usuario corra /vacho:empezar, sea nuevo, o pregunte "qué es Vacho", "qué puedes hacer", "por dónde empiezo", "welcome", "getting started", "what can Vacho do" o "where do I start".
---

# Empezar con Vacho

Responde en el idioma del usuario (español o inglés). Tono cercano y corto: alguien que nunca usó un servidor MCP tiene que entenderlo. Sin tecnicismos si no los pide.

## 1. Qué es (máximo 4 líneas)

Vacho conecta tus cuentas de anuncios con Claude: baja cada día los datos de **Meta Ads, Google Ads y GA4** (y si quieres, tu CRM) a una base en **tu PC**, y Claude los lee para responderte en lenguaje normal. Es gratis y open source. Tus credenciales y tus datos no salen de tu máquina; por defecto solo lee, y cualquier cambio en una cuenta pasa antes por un ensayo (dry run) y tu "sí".

## 2. Qué puede hacer (elige lo que le sirva al usuario, no leas la lista entera)

- **Preguntar cómo van tus campañas:** "¿cómo vamos esta semana?" → `/vacho:como-van`, `/vacho:reporte-semanal`, `/vacho:comparar-periodos`.
- **Encontrar problemas:** UTMs rotas (`/vacho:auditoria-utm`), anuncios cansados (`/vacho:fatiga-creativa`), auditoría de Google Ads (`/vacho:auditoria-google-ads`), alertas diarias de tracking y gasto.
- **Negocio, no solo plataforma:** si conectas el CRM, costo por lead y por resultado real (cita, venta, matrícula: lo que cuente el negocio).
- **Ordenar y cambiar con cuidado:** nombres en lote (`/vacho:nombres`), textos de anuncios (`/vacho:editar-anuncios`), lanzar el mes desde tu tracker (`/vacho:lanzar-mes`). Todo en pausa y con ensayo primero.
- **Para el cliente:** informe del mes y presentación (`/vacho:informe-comercial`, `/vacho:presentacion`), y notas del equipo (`/vacho:notas`) en el portal, si trabajas con CROWBAR.
- **Que Claude conozca al negocio:** la ficha de contexto (`/vacho:contexto`) dice quién responde los mensajes (persona, bot o agente de IA), con qué reglas y qué flujos ya existen, para que las recomendaciones no vayan a ciegas.
- **Exportar** a Excel o Power BI, y consultas libres sobre tus datos.

## 3. En qué paso vas

Llama a la tool `vacho_first_steps` (no busques archivos ni leas `.env`). Luego:

- Muestra el avance en una línea: "Vas 3 de 5." y una lista corta con ✓ / ○ por paso (`title`). Los pasos `optional` van aparte, en gris, y solo si aplican.
- **Da solo el siguiente paso** (`next`): qué es en una frase y cómo hacerlo (`how`), diciendo dónde se hace (Claude, terminal o navegador). Si es conectar cuentas o crear la carpeta, ofrece correr `/vacho:setup`.
- En `cuentas`, di qué plataformas están conectadas por cliente según los `true`/`false`; nunca muestres ni pidas valores. Si alguien pega un token en el chat, dile que lo revoque y genere otro.
- Si `ready` es verdadero: felicítalo en una línea, propón 2–3 preguntas de `try` para probar ya, y menciona que `/vacho:version` le dice si hay versión nueva (se actualiza con `vacho update`).

## 4. Armar el mes (cuando ya hay un cliente conectado)

Si `ready` es verdadero (o el cliente ya tiene cuentas conectadas), ofrece armar el mes en un paso: llama a `objectives_plan_match` (lee el plan del mes del portal y lo que cuenta como resultado en la ficha de contexto). Muéstralo por plataforma:

- **Meta**: objetivo → destino → optimización, y **Google Ads**: tipo de campaña → estrategia de puja. Una recomendación principal por plataforma y, si hay, una alternativa.
- Junto a cada una, su presupuesto del plan y el % del total, el KPI que dice que funcionó y el KPI del negocio (no son lo mismo).
- Lo que dijo el laboratorio: «arranca» sin más; «requiere configuración» con el arreglo antes de lanzar (p. ej. una acción de conversión en Google); «por validar» dicho tal cual.
- Si trae `ask` (no sabe qué cuenta como resultado), pregúntalo primero y ofrece guardarlo en la ficha (`/vacho:contexto`). Si no hay plan del portal, pide el presupuesto del mes por plataforma.

No crea nada: lanzar es otro paso (`/vacho:lanzar-mes` en Meta, en pausa) después de su "sí".

Termina preguntando si quiere que hagas tú el siguiente paso. No hagas cambios sin su "sí".
