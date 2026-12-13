---
name: version
description: Dice en una línea qué versión de Vacho está instalada y si hay una más nueva. Úsala cuando pidan "/version", "qué versión de Vacho tienes" o "¿está actualizado Vacho?".
---

Llama a la tool `vacho_version` (sin buscar archivos ni pensar más) y responde en una sola línea:

- Al día: "Vacho 0.23.0 — al día."
- Desactualizado: "Vacho 0.22.3 — hay 0.23.0. Actualiza: `/plugin marketplace update vacho`, `/plugin` → vacho → actualizar, `/reload-plugins`."
- Sin internet (latest vacío): "Vacho 0.23.0 — no pude ver si hay una más nueva."
