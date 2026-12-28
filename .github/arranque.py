"""Abre el plugin como lo hace Claude Code y mide cuánto tarda en responder (Claude Code corta a los 30 s).

1. requirements.txt es lo que dice uv.lock.
2. Corta una primera instalación a la mitad, como Claude Code cuando se cansa de esperar.
3. Instala las librerías como `vacho update` y abre Vacho.
4. Con esa sesión abierta, «actualiza» Vacho y lo abre de nuevo: no debe reinstalar ninguna librería.

Se corre desde la raíz del repo, con uv instalado: python .github/arranque.py
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path.cwd()))
from vacho import __version__  # noqa: E402
from vacho.update import prepare_command  # noqa: E402

LIMIT = 15  # la mitad de lo que espera Claude Code
BASE = Path(tempfile.mkdtemp(prefix="vacho-plugin-"))
ENV = {**os.environ, "UV_CACHE_DIR": str(BASE / "uv")}  # vacía: como una PC que nunca abrió Vacho


def git_files() -> list[str]:
    out = subprocess.run(["git", "ls-files"], text=True, capture_output=True, check=True).stdout
    return [f for f in out.split("\n") if f]


def copy(version: str) -> Path:
    """El repo como lo deja Claude Code al instalar esa versión."""
    root = BASE / "cache" / "vacho" / "vacho" / version
    for f in git_files():
        (root / f).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(f, root / f)
    for f in ("pyproject.toml", "uv.lock", "vacho/__init__.py", ".claude-plugin/plugin.json"):
        text = (root / f).read_text(encoding="utf-8")
        (root / f).write_text(text.replace(f'"{__version__}"', f'"{version}"'), encoding="utf-8")
    return root


class Session:
    """Un Vacho abierto con el comando de plugin.json."""

    def __init__(self, root: Path):
        server = json.loads((root / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))["mcpServers"]["vacho"]
        put = {"${CLAUDE_PLUGIN_ROOT}": str(root), "${user_config.vacho_home}": str(BASE / "home")}
        full = lambda s: re.sub(r"\$\{[^}]+\}", lambda m: put[m.group(0)], s)  # noqa: E731
        self.start = time.time()
        self.log = tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace")
        self.p = subprocess.Popen([server["command"], *map(full, server["args"])], text=True, bufsize=1,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.log, encoding="utf-8",
                                  cwd=BASE / "work", env={**ENV, **{k: full(v) for k, v in server["env"].items()}})

    def open(self) -> "Session":
        killer = threading.Timer(120, self.p.kill)
        killer.start()
        info = self.ask("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                       "clientInfo": {"name": "arranque", "version": "1"}})["serverInfo"]
        killer.cancel()
        self.seconds, self.version = time.time() - self.start, info["version"]
        self.p.stdin.write('{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
        return self

    def ask(self, method: str, params: dict) -> dict:
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}) + "\n")
        self.p.stdin.flush()
        line = self.p.stdout.readline()
        if not line:
            sys.exit(f"Vacho no respondió:\n{self.errors()}")
        return json.loads(line)["result"]

    def errors(self) -> str:
        self.log.seek(0)
        return self.log.read()

    def alive(self) -> bool:
        return not self.ask("tools/call", {"name": "list_clients", "arguments": {}}).get("isError")

    def close(self):
        self.p.stdin.close()
        try:
            self.p.wait(15)
        except subprocess.TimeoutExpired:
            self.p.kill()


def main():
    export = subprocess.run(["uv", "export", "--frozen", "--no-dev", "--no-emit-project", "--no-hashes", "--no-annotate",
                             "--no-header", "-q"], text=True, capture_output=True, check=True).stdout
    pins = [ln for ln in Path("requirements.txt").read_text(encoding="utf-8").splitlines() if not ln.startswith("#")]
    if pins != export.splitlines():
        sys.exit("requirements.txt no coincide con uv.lock: corre el comando que está en su primera línea.")

    (BASE / "home" / "clients").mkdir(parents=True)
    (BASE / "home" / ".env").write_text("")
    (BASE / "work").mkdir()  # la carpeta que el usuario tiene abierta en Claude Code: sus archivos no deben contar
    (BASE / "work" / "json.py").write_text("raise SystemExit('se importó un archivo del proyecto del usuario')")
    (BASE / "work" / ".python-version").write_text("3.9\n")
    old, new = copy(__version__), copy("99.0.0")

    for seconds in (2, 4):
        cut = Session(old)
        time.sleep(seconds)
        cut.p.kill()
        cut.p.wait()

    t = time.time()
    subprocess.run(prepare_command(shutil.which("uv"), old), env=ENV, check=True)
    print(f"Instalar las librerías (vacho update), tras cortar dos intentos: {time.time() - t:.1f} s")
    first = Session(old).open()
    print(f"Abrir Vacho {first.version}: {first.seconds:.1f} s")
    second = Session(new).open()
    again = re.findall(r"Installed \d+ package.*", second.errors())
    print(f"Actualizar con la sesión abierta y abrir {second.version}: {second.seconds:.1f} s, reinstaló: {again}")

    ok = (first.version, second.version) == (__version__, "99.0.0") and not again
    ok = ok and first.alive() and second.alive() and max(first.seconds, second.seconds) < LIMIT
    first.close()
    second.close()
    shutil.rmtree(BASE, ignore_errors=True)
    sys.exit(0 if ok else f"Falló: debe abrir en menos de {LIMIT} s, sin reinstalar librerías al actualizar "
                          "y dejando viva la sesión anterior.")


if __name__ == "__main__":
    main()
