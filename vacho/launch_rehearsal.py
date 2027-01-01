"""The whole launch, checked by Meta, with nothing created (0.61).

Sends the month's ad set and every creative with execution_options=validate_only through the same code that creates
them, so what passes here is what will be sent later. A piece that is not in the ad account yet is not uploaded for a
rehearsal: another piece of the account stands in for it, and the report says so.
"""
from __future__ import annotations

from datetime import date

from .errors import GuardrailError, RateLimitError, VachoError


def _stand_in(meta, account: str, kind: str) -> dict | None:
    """A piece already in the account, to check the rest of the creative with it."""
    if kind == "image":
        rows = meta.read.get_all(f"{account}/adimages", {"fields": "hash", "limit": 1})
        return {"kind": "image", "hash": rows[0]["hash"]} if rows and rows[0].get("hash") else None
    for v in meta.read.get_all(f"{account}/advideos", {"fields": "id,picture", "limit": 1})[:1]:
        if v.get("picture"):
            return {"kind": "video", "video_id": str(v["id"]), "thumbnail": v["picture"]}
    return None


def rehearse(s, meta, report: dict, ready: list[dict], brief: dict | None, creative_of) -> dict:
    """creative_of(row, media) → the params the launch would send."""
    from . import brief as brief_mod, launch as la
    from .launch_access import explain
    out: dict = {"adset": None, "creatives_ok": 0, "failed": [], "ad": None, "not_covered": []}
    a = report.get("adset") or {}
    src = (a.get("copy_from") or {}).get("id")
    home = (a.get("existing") or {}).get("id") or src
    try:
        if src:
            cfg = meta.get(src, {"fields": la.LaunchClient.RECREATE_FIELDS}) or {}
            if str(cfg.get("account_id", "")) != s.meta_account.removeprefix("act_"):
                raise GuardrailError("The source ad set is not in this client's ad account.", platform="Meta")
            copy = bool(brief and brief.get("daily_budget") and brief.get("mode") == "copy")
            minor = brief_mod.to_minor(brief["daily_budget"], brief.get("currency", "USD")) if copy else None
            last = brief["end"] if brief and brief.get("end") else max((c["end"] for c in ready), default=None)
            try:
                meta.create_adset_like(cfg, a.get("new_name") or "Vacho: prueba",
                                       la._tz_iso(date.today(), s.timezone, end=False),
                                       la._tz_iso(date.fromisoformat(last), s.timezone, end=True) if last else "", minor,
                                       la._new_attribution(cfg.get("attribution_spec")),
                                       whatsapp=(brief or {}).get("whatsapp_number") or None, validate=True)
                out["adset"] = "ok"
            except RateLimitError:
                raise
            except VachoError as exc:
                out["adset"] = str(exc)[:300]
        media: dict[str, dict | None] = {}
        stood_in, skipped = [], []
        for c in ready:
            pc = c.get("piece") or {}
            kind = pc.get("kind") or ("image" if str(pc.get("name", "")).lower().endswith((".png", ".jpg", ".jpeg"))
                                      else "video")
            m = None
            if pc.get("from") == "library":
                thumb = None if kind == "image" else meta.video_ready(pc["video_id"], tries=1, every=0)
                m = {"kind": "image", "hash": pc["hash"]} if kind == "image" else \
                    {"kind": "video", "video_id": pc["video_id"], "thumbnail": thumb} if thumb else None
            if m is None:
                if kind not in media:
                    media[kind] = _stand_in(meta, s.meta_account, kind)
                m = media[kind] or media.setdefault("image", _stand_in(meta, s.meta_account, "image"))
                if m:
                    stood_in.append(c["asset"])
            if m is None:
                skipped.append(c["asset"])
                continue
            params = creative_of(c, m)
            try:
                meta.create_creative(params, validate=True)
                out["creatives_ok"] += 1
                if home and out["ad"] is None:
                    meta.validate_ad(home, {k: v for k, v in params.items() if k != "name"})
                    out["ad"] = "ok"
            except RateLimitError:
                raise
            except VachoError as exc:
                known = explain(exc, s.meta_page_id)
                out["failed"].append({"row": c["row"], "asset": c["asset"],
                                      "error": known["msg"] if known else str(exc)[:300]})
                if known:  # the rest would fail for the same reason
                    out["fix"] = known
                    break
        if stood_in:
            out["not_covered"].append(f"{len(stood_in)} pieza(s) aún sin subir: revisé textos, página, botón y permisos "
                                      "con otra pieza de la cuenta; el archivo nuevo lo revisa Meta al subirlo")
        if skipped:
            out["not_covered"].append(f"{len(skipped)} creativo(s) sin revisar: la cuenta todavía no tiene ninguna pieza "
                                      "con qué probarlos")
    except RateLimitError:
        out["not_covered"].append("Meta limitó las llamadas a mitad del ensayo: repítelo en 15–30 minutos")
    bad = len(out["failed"]) + (out["adset"] not in (None, "ok"))
    out["passed"] = not bad and not any("limitó" in x for x in out["not_covered"])
    out["in_words"] = f"Ensayo con Meta: {out['creatives_ok']} de {len(ready)} creativos aceptados" + (
        "" if out["adset"] is None else ", conjunto aceptado" if out["adset"] == "ok" else ", conjunto rechazado") + \
        ". No se creó nada."
    return out
