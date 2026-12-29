"""0.60.2: why Meta answers "unexpected error". Read-only.

Meta says the same (code 2) whether a field breaks on its side, one campaign does, or the request is too big. After a
sync that could not finish, a few small requests tell them apart, so nobody has to try things blindly. It only keeps
ids, counts and error codes: no names, no keys.
"""

from __future__ import annotations

import json
import re
import time

from .errors import BusyError, VachoError

MAX_CALLS, MAX_SECONDS = 32, 75
MINIMAL = ["campaign_id", "spend"]


class _Enough(Exception):
    pass


class _Probe:
    def __init__(self, src, day):
        self.src, self.day, self.tests, self.calls, self.t0 = src, day.isoformat(), [], 0, time.monotonic()

    def ask(self, name: str, level: str, fields: list[str], since: str | None = None, **over) -> bool:
        """Twice at most: an answer on the second try is a passing hiccup, and the test says so."""
        params = {"level": level, "fields": ",".join(fields), "time_increment": 1, "limit": 100,
                  "use_unified_attribution_setting": "true",
                  "time_range": json.dumps({"since": since or self.day, "until": self.day}), **over}
        params = {k: v for k, v in params.items() if v is not None}
        row = {"test": name, "level": level}
        for n in (1, 2):
            if self.calls >= MAX_CALLS or time.monotonic() - self.t0 > MAX_SECONDS:
                raise _Enough
            self.calls += 1
            try:
                got = self.src.client.get_all(f"{self.src.account}/insights", params, busy_tries=1)
                self.tests.append({**row, "ok": True, "rows": len(got), **({"second_try": True} if n == 2 else {})})
                return True
            except BusyError as exc:
                row["error"] = " ".join(re.findall(r"(?:code|subcode) \w+", str(exc)))
            except VachoError as exc:
                row["error"] = str(exc)[:160]
                break
        self.tests.append({**row, "ok": False})
        return False


def _campaigns(p: _Probe, level: str) -> list[str]:
    """The campaign that breaks the request, by halves."""
    ids = [str(c["id"]) for c in p.src.client.get_all(f"{p.src.account}/campaigns", {"fields": "id", "limit": 500}, busy_tries=2)]

    def ok(some: list[str]) -> bool:
        return p.ask(f"{len(some)} campaña(s)", level, MINIMAL,
                     filtering=json.dumps([{"field": "campaign.id", "operator": "IN", "value": some}]))
    every = ids
    if not ids or ok(ids):
        return []
    while len(ids) > 1:
        half = len(ids) // 2
        if not ok(ids[:half]):
            ids = ids[:half]
        elif not ok(ids[half:]):
            ids = ids[half:]
        else:
            return []  # only together: it is the size
    rest = [i for i in every if i not in ids]
    return ids if rest and ok(rest) else []  # the others break too: not that one alone


def probe(src, day) -> dict:
    """`src`: MetaSource; `day`: the last day of the range that failed."""
    from .sources.meta import BASE_FIELDS, LEVEL_FIELDS, TYPE_FIELDS, VALUE_FIELDS
    p = _Probe(src, day)
    every = BASE_FIELDS + TYPE_FIELDS + VALUE_FIELDS
    said = ""
    try:
        for level in ("campaign", "adset", "ad"):
            if p.ask("todos los campos, un día", level, every + LEVEL_FIELDS[level]):
                continue
            if p.ask("solo el gasto, un día", level, MINIMAL):
                bad = [f for f in every if f not in MINIMAL and not p.ask(f"gasto + {f}", level, [*MINIMAL, f])]
                said = (f"Meta falla con estos campos: {', '.join(bad)}." if bad else
                        "Cada campo funciona solo; juntos no: es el tamaño del pedido.")
            elif p.ask("solo el gasto, sin la atribución unificada", level, MINIMAL, use_unified_attribution_setting=None):
                said = "Meta falla con la atribución unificada."
            else:
                bad = _campaigns(p, level)
                said = (f"Meta falla con esta campaña: {', '.join(bad[:5])}." if bad else
                        "Meta falla con la cuenta entera o con varias campañas, no con una sola.")
            said = f"Nivel {level}: {said}"
            break
        else:
            from datetime import timedelta
            for days in (7, 14, 28):
                if not p.ask(f"todos los campos, {days} días", "ad", every + LEVEL_FIELDS["ad"],
                             since=(day - timedelta(days=days - 1)).isoformat(), limit=500):
                    said = f"Un día funciona y {days} días juntos no: es el tamaño del pedido."
                    break
            else:
                said = "Ahora todo respondió: fue un tropiezo pasajero de Meta. Corre el mismo comando otra vez."
    except _Enough:
        said = said or "No alcanzó el tiempo para dar con la causa; mira las pruebas."
    except VachoError as exc:
        said = said or f"No se pudo terminar la revisión: {str(exc)[:160]}"
    return {"conclusion": said, "tests": p.tests}
