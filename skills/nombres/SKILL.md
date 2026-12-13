---
name: nombres
description: Ordena los nombres de Meta del cliente: deduce y guarda la convención de nombres, audita conjuntos, campañas o anuncios (repetidos, dos meses distintos, "- Copia", fuera de convención) y los renombra en lote con dry run. Úsala cuando pidan "revisa los nombres", "ordena los ad names", "renombra en bulk", "cuál es nuestra convención" o "/nombres". EN: tidies Meta names: learns and saves the naming convention, audits campaigns, ad sets and ads, and renames in bulk with a dry run. Use for "check the names", "clean up ad names", "bulk rename" or "naming convention".
argument-hint: "[cliente] [campaign|adset|ad]"
---

Responde en el idioma del usuario (español o inglés). Reply in the user's language (Spanish or English).

# Nombres de Meta

Cambiar solo el nombre no reinicia el aprendizaje en Meta, pero igual va con dry run y el sí del usuario.

1. **Convención.** Si el cliente no tiene una guardada (`audit_names` devuelve `convention` vacío), `naming_suggest` del nivel. Muéstrala con su cobertura ("15 de 20 nombres la siguen") y los que no. Pregunta si la guardas tal cual o con cambios; con el sí, `naming_save`.
2. **Auditoría.** `audit_names`. Tabla corta: nombre actual, problema, propuesta. No propongas cambios a nombres sin problema.
3. **Renombrar.** Con el sí (todos o algunos), `rename_meta_objects` con `dry_run=true`, muestra antes → después y repetidos; luego `dry_run=false`, `confirm=true` y una razón corta ("orden de nombres").
4. Recuerda que los reportes, la fatiga creativa y el desglose del portal muestran el nombre nuevo desde el próximo sync.
