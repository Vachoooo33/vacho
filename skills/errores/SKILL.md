---
name: errores
description: Resume los errores recientes de Vacho en esta PC (sin tokens ni datos personales) en un bloque listo para pegar en el chat de desarrollo o en un issue de GitHub. Úsala cuando pidan "/errores", "qué errores ha tenido Vacho", "manda los errores" o "reporta el error". EN: summarises Vacho's recent errors on this PC (no tokens or personal data) in a block to paste into a GitHub issue. Use for "show errors", "what went wrong" or "report the error".
argument-hint: "[días]"
---

Responde en el idioma del usuario (español o inglés). Reply in the user's language (Spanish or English).

1. Llama a `vacho_errors` (días: `$ARGUMENTS` o 14).
2. Muestra el bloque `markdown` tal cual dentro de un bloque de código, para copiarlo entero.
3. Debajo, en una o dos líneas: cuál parece más urgente (el que más se repite o el que bloquea un lanzamiento). Si un grupo trae `known_fix`, di "ya está arreglado en X: actualiza el plugin y reintenta" en vez de pedir que lo reporten.
4. No inventes causas que el mensaje no dice. No pegues tokens ni el contenido del `.env`.
