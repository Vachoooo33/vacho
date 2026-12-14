"""Lo corre la revisión semanal después de pasar los tests con las librerías más nuevas: si alguna quedó
por encima del tope de pyproject.toml, avisa (sin fallar) que ya se puede subir ese tope a propósito."""
import re
from importlib.metadata import version
from pathlib import Path

deps = re.search(r"dependencies = \[(.*?)\]", Path("pyproject.toml").read_text(encoding="utf-8"), re.S).group(1)
key = lambda v: tuple(int(x) for x in re.findall(r"\d+", v)[:3])  # noqa: E731
for name, cap in re.findall(r'"([a-z0-9-]+)[^"]*<([0-9.]+)', deps):
    now = version(name)
    if key(now) >= key(cap):
        print(f"::warning::{name} {now} pasa todos los tests y está por encima del tope <{cap}: "
              f"sube el tope en pyproject.toml (y uv lock) en una versión nueva de Vacho.")
    else:
        print(f"{name} {now}: dentro del tope <{cap}")
