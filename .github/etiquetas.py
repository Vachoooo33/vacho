"""Lo corre la revisión cuando main pasa todo: crea la etiqueta v<versión> de cada versión que aún no la
tenga, en el último commit de main con esa versión (así `vacho update --version X.Y.Z` puede volver a ella).
Las que ya existen no se tocan. Necesita el historial completo (fetch-depth: 0)."""
import re
import subprocess

git = lambda *a: subprocess.run(["git", *a], capture_output=True, text=True, check=True).stdout  # noqa: E731
existing = set(git("tag", "-l", "v*").split())
last: dict[str, str] = {}
for sha in git("log", "--format=%H", "--reverse", "HEAD").split():
    try:
        m = re.search(r'__version__ = "([0-9.]+)"', git("show", f"{sha}:vacho/__init__.py"))
    except subprocess.CalledProcessError:
        continue
    if m:
        last[m.group(1)] = sha
new = [v for v in last if f"v{v}" not in existing]
for v in new:
    git("tag", f"v{v}", last[v])
    print(f"v{v} → {last[v][:7]}")
if new:
    git("push", "origin", *[f"refs/tags/v{v}" for v in new])
print(f"{len(new)} etiqueta(s) nueva(s); {len(existing)} ya existían.")
