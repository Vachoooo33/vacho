"""Audience from the user's words (0.54): «mujeres de 25 a 45 en Lima y Arequipa que les interesa el yoga» →
Meta targeting. For a client starting from zero (no ad set to copy the audience from), or when the user wants a
different audience than last month's.

Places and interests are looked up with Meta's targeting search (/search type=adgeolocation, adinterest): the best
match is used and the alternatives are shown, so the user confirms before anything is created. The size comes from
Meta's reach estimate. Read-only: it builds the targeting spec, it creates no audience in the account. Meta decides
what can be targeted (it removed options about health, religion, politics or orientation): Vacho only uses what
the search returns, and Meta validates the ad set again before it is created.
"""
from __future__ import annotations

import json
import re

from .errors import InputError

GENDERS = {"todos": None, "all": None, "hombres": [1], "men": [1], "mujeres": [2], "women": [2]}
MAX_PLACES, MAX_INTERESTS = 10, 10
RULE = ("Show the audience in plain words (en_palabras) with Meta's size estimate and the "
        "alternatives Meta found for each word; ask the user to confirm or pick another before using it. Interests "
        "are hints: with Advantage+ audience Meta may go beyond them. Never target by health, religion, politics or "
        "sexual orientation: Meta does not allow it and Vacho does not try. Say whether Advantage+ audience is on or off "
        "and, if the user has not chosen, explain advantage_risk in two lines and ask.")


def _clean_words(xs, cap: int, what: str) -> list[str]:
    out = []
    for x in xs or []:
        w = re.sub(r"\s+", " ", str(x)).strip()
        if w and w.lower() not in {o.lower() for o in out}:
            if len(w) > 60:
                raise InputError(f"{what} '{w[:20]}…' is too long (60 characters max).")
            out.append(w)
    if len(out) > cap:
        raise InputError(f"At most {cap} {what}.")
    return out


def search_places(meta, word: str, countries: list[str] | None = None) -> list[dict]:
    p = {"type": "adgeolocation", "q": word, "limit": 5,
         "location_types": json.dumps(["city", "region", "country"])}
    if countries and len(countries) == 1:
        p["country_code"] = countries[0]
    rows = (meta.get("search", p) or {}).get("data") or []
    return [{"key": str(r.get("key")), "name": r.get("name"), "type": r.get("type"),
             "country": r.get("country_code"), "region": r.get("region")} for r in rows if r.get("key")]


def search_interests(meta, word: str) -> list[dict]:
    rows = (meta.get("search", {"type": "adinterest", "q": word, "limit": 5, "locale": "es_LA"}) or {}).get("data") or []
    return [{"id": str(r.get("id")), "name": r.get("name"),
             "size": [r.get("audience_size_lower_bound"), r.get("audience_size_upper_bound")],
             "path": r.get("path")} for r in rows if r.get("id")]


def build(meta, spec: dict) -> dict:
    """spec: countries (ISO codes), places (names), radius_km, age_min, age_max, gender, interests (words).
    → {targeting, chosen, alternatives, not_found}."""
    spec = dict(spec or {})
    countries = [c.strip().upper() for c in spec.get("countries") or [] if str(c).strip()]
    if any(not re.fullmatch(r"[A-Z]{2}", c) for c in countries):
        raise InputError("countries are 2-letter codes (PE, MX, ES…).")
    places = _clean_words(spec.get("places"), MAX_PLACES, "places")
    interests = _clean_words(spec.get("interests"), MAX_INTERESTS, "interests")
    if not countries and not places:
        raise InputError("Say where: a country (countries) or cities/regions (places).")
    amin, amax = int(spec.get("age_min") or 18), int(spec.get("age_max") or 65)
    if not 18 <= amin <= amax <= 65:
        raise InputError("Ages go from 18 to 65 (65 = 65 and over), min ≤ max.")
    gender = str(spec.get("gender") or "todos").strip().lower()
    if gender not in GENDERS:
        raise InputError("gender: todos, mujeres or hombres.")
    radius = spec.get("radius_km")
    if radius is not None and not (1 <= float(radius) <= 80):
        raise InputError("radius_km goes from 1 to 80.")

    geo: dict = {}
    chosen = {"places": [], "interests": []}
    alternatives, not_found = {}, []
    for c in countries:
        geo.setdefault("countries", []).append(c)
    for w in places:
        found = search_places(meta, w, countries)
        if not found:
            not_found.append(w)
            continue
        best = found[0]
        alternatives[w] = [f"{x['name']} ({x['type']}, {x.get('region') or x.get('country')})" for x in found[1:4]]
        if best["type"] == "city":
            item = {"key": best["key"]}
            if radius is not None:
                item.update({"radius": float(radius), "distance_unit": "kilometer"})
            geo.setdefault("cities", []).append(item)
        elif best["type"] == "region":
            geo.setdefault("regions", []).append({"key": best["key"]})
        else:
            geo.setdefault("countries", []).append(best.get("country") or best["key"])
        chosen["places"].append({"word": w, "name": best["name"], "type": best["type"],
                                 "where": best.get("region") or best.get("country"), "country": best.get("country")})
    if countries and (geo.get("cities") or geo.get("regions")):
        # Meta adds places up: «Perú + Lima» is all of Perú. A city or region narrows its own country.
        narrowed = {p["country"] for p in chosen["places"] if p["type"] != "country"}
        geo["countries"] = [c for c in geo.get("countries", []) if c not in narrowed]
        if not geo["countries"]:
            geo.pop("countries")
    picked = []
    for w in interests:
        found = search_interests(meta, w)
        if not found:
            not_found.append(w)
            continue
        picked.append({"id": found[0]["id"], "name": found[0]["name"]})
        chosen["interests"].append({"word": w, "name": found[0]["name"], "size": found[0]["size"]})
        alternatives[w] = [x["name"] for x in found[1:4]]
    if not geo:
        raise InputError(f"Meta did not find these places: {', '.join(not_found)}. Try the city's full name.")
    targeting: dict = {"geo_locations": geo, "age_min": amin, "age_max": amax}
    if GENDERS[gender]:
        targeting["genders"] = GENDERS[gender]
    if picked:
        targeting["flexible_spec"] = [{"interests": picked}]
    if spec.get("advantage_audience") is not None:
        targeting["targeting_automation"] = {"advantage_audience": 1 if spec["advantage_audience"] else 0}
    words = {"edades": f"{amin}–{amax}{'+' if amax == 65 else ''}", "género": gender}
    return {"targeting": targeting, "chosen": chosen, "in_words": words, "alternatives": alternatives,
            "not_found": not_found}


def estimate(meta, account: str, targeting: dict) -> dict | None:
    """Meta's size estimate for this audience (best effort: None if Meta does not answer)."""
    try:
        d = (meta.get(f"{account}/reachestimate", {"targeting_spec": json.dumps(targeting)}) or {}).get("data") or {}
    except Exception:  # noqa: BLE001 - the estimate is a hint, never a blocker
        return None
    if isinstance(d, list):
        d = d[0] if d else {}
    low, high = d.get("users_lower_bound"), d.get("users_upper_bound")
    if low is None and d.get("users") is not None:
        low = high = d.get("users")
    return {"low": low, "high": high} if low is not None else None


def preview(reg, client: str | None, spec: dict, meta=None) -> dict:
    s = reg.settings(client)
    s.require_meta()
    if meta is None:
        from .sources.meta_http import MetaReadClient
        meta = MetaReadClient(s.meta_access_token, s.meta_app_secret, s.meta_api_version)
    out = build(meta, spec)
    if spec.get("advantage_audience") is None and s.meta_advantage_audience is not None:
        out["targeting"] = set_advantage(out["targeting"], s.meta_advantage_audience)
        out["advantage_from"] = "preferencia del cliente (META_ADVANTAGE_AUDIENCE)"
    out["size"] = estimate(meta, s.meta_account, out["targeting"])
    out["en_palabras"] = describe(out["targeting"])["en_palabras"]
    out["advantage_risk"] = ADVANTAGE_RISK
    w = advantage_warning(out["targeting"])
    if w:
        out["warning"] = w
    out.update({"client": s.client, "rule": RULE,
                "next": "Si te sirve, úsalo al armar la estructura del mes (launch_meta_structure con audience)."})
    return out


# ---------------------------------------------------------------- in words + Advantage+ audience

ADVANTAGE_RISK = (
    "Advantage+ audiencia prendido: Meta toma tus edades, género e intereses como sugerencias y puede salir de ellos "
    "si cree que encuentra resultados más baratos. Lo que sí respeta siempre: ubicaciones, exclusiones y la edad "
    "mínima como límite. Riesgo: buenos números de plataforma con gente fuera del target del negocio (revisa el "
    "desglose por edad). Apagado: Meta respeta todo al pie de la letra, el alcance es más chico y a veces el costo "
    "sube.")


def _adv(t: dict) -> bool | None:
    v = (t.get("targeting_automation") or {}).get("advantage_audience")
    return None if v is None else bool(int(v))


def describe(t: dict | None) -> dict:
    """A targeting spec in plain words, so the user can say «esta sí» or «quiero otra»."""
    t = t or {}
    geo = t.get("geo_locations") or {}
    places = list(geo.get("countries") or [])
    for kind in ("regions", "cities", "zips", "custom_locations"):
        for x in geo.get(kind) or []:
            name = x.get("name") or x.get("address_string") or x.get("key") or "punto"
            if x.get("radius"):
                name += f" (+{x['radius']} {('km' if x.get('distance_unit') == 'kilometer' else 'mi')})"
            places.append(name)
    excluded = [(x.get("name") or x.get("key")) for k in ("countries", "regions", "cities")
                for x in ((t.get("excluded_geo_locations") or {}).get(k) or []) if isinstance(x, dict)]
    amin, amax = t.get("age_min") or 18, t.get("age_max") or 65
    g = t.get("genders") or []
    gender = "mujeres" if g == [2] else "hombres" if g == [1] else "todos"
    interests = [i.get("name") for f in t.get("flexible_spec") or [] for k in ("interests", "behaviors")
                 for i in f.get(k) or [] if i.get("name")]
    out = {"lugares": places, "edades": f"{amin}–{amax}{'+' if amax == 65 else ''}", "género": gender,
           "intereses": interests, "advantage_audience": _adv(t)}
    if excluded:
        out["lugares_excluidos"] = excluded
    if t.get("custom_audiences"):
        out["públicos_incluidos"] = [x.get("name") or x.get("id") for x in t["custom_audiences"]]
    if t.get("excluded_custom_audiences"):
        out["públicos_excluidos"] = [x.get("name") or x.get("id") for x in t["excluded_custom_audiences"]]
    adv = {True: "Advantage+ audiencia prendido", False: "Advantage+ audiencia apagado",
           None: "Advantage+ audiencia: lo que Meta ponga por defecto"}[out["advantage_audience"]]
    out["en_palabras"] = (f"{', '.join(places) or 'sin lugar'} · {out['edades']} · {gender}"
                          + (f" · intereses: {', '.join(interests)}" if interests else "")
                          + (f" · {len(out.get('públicos_incluidos', []))} públicos propios" if t.get("custom_audiences") else "")
                          + f" · {adv}")
    return out


def set_advantage(t: dict, on: bool | None) -> dict:
    """Same targeting with Advantage+ audience on or off (None leaves it as it is)."""
    if on is None:
        return t
    t = dict(t)
    t["targeting_automation"] = {**(t.get("targeting_automation") or {}), "advantage_audience": 1 if on else 0}
    return t


def advantage_warning(t: dict) -> str | None:
    """When Advantage+ audience is on but the user narrowed ages, gender or interests."""
    if _adv(t) is not True:
        return None
    narrowed = []
    if (t.get("age_max") or 65) < 65:
        narrowed.append("edad máxima")
    if t.get("genders"):
        narrowed.append("género")
    if t.get("flexible_spec"):
        narrowed.append("intereses")
    if not narrowed:
        return None
    return (f"Con Advantage+ audiencia prendido, {', '.join(narrowed)} son solo sugerencias: Meta puede salir de ahí. "
            "Si el negocio necesita ese límite, apágalo (advantage_audience=false).")
