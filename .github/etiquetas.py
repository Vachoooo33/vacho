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
failed, skipped = [], []
for v in new:
    r = subprocess.run(["git", "push", "origin", f"refs/tags/v{v}"], capture_output=True, text=True)
    msg = (r.stderr or r.stdout).strip()
    if r.returncode and "without `workflows` permission" in msg:
        # GitHub no deja a su propio token crear una etiqueta en un commit que cambia .github/workflows
        # (le pasó a v0.44.0). No es un error de Vacho: se avisa y se puede crear a mano si hace falta.
        print(f"::warning::v{v} no se puede crear desde GitHub Actions (su commit {last[v][:7]} cambia "
              f".github/workflows). Si hace falta: git tag v{v} {last[v][:7]} && git push origin v{v}")
        skipped.append(v)
    elif r.returncode:
        failed.append(v)
        print(f"::error::No pude subir v{v}: {msg[-400:]}")
print(f"{len(new) - len(failed) - len(skipped)} etiqueta(s) nueva(s); {len(existing)} ya existían; "
      f"{len(skipped)} con aviso; {len(failed)} fallaron.")
raise SystemExit(1 if failed else 0)
