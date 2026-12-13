---
name: version
description: Dice en una línea qué versión de Vacho está instalada y si hay una más nueva. Úsala cuando pidan "/version", "qué versión de Vacho tienes" o "¿está actualizado Vacho?".
---

Llama a la tool `vacho_version` (sin buscar archivos ni pensar más) y responde en una sola línea:

- Al día: "Vacho 0.23.0 — al día."
- Desactualizado: "Vacho 0.37.1 — hay 0.38.0 (canal estable). Actualiza con `vacho update` en la terminal, desde tu carpeta de Vacho." Debajo, hasta 3 líneas de `notes` (qué trae), cortas. Si el usuario quiere, corre tú `vacho update` desde su carpeta de Vacho (`${user_config.vacho_home}`) y muéstrale los pasos; al final dile que reinicie Claude Code o escriba `/reload-plugins`.
- Sin internet (latest vacío): "Vacho 0.23.0 — no pude ver si hay una más nueva."
