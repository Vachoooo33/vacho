"""0.28: boost of organic posts from the tracker's 'Boost orgánico' tab. Fake Google + fake Meta."""

import json
import pytest

from vacho import boost as bo
from vacho.errors import APIError, GuardrailError, InputError
from tests.test_launch import FakeGoogle, home, reg  # noqa: F401

HEAD = ["Mes", "Objetivo", "Número de conversión", "Fecha de añadido", "Tipo de Asset",
        "Nombre de Asset (Cómo se vera en Plataforma) ", "Fecha de Finalización", "Red social", "Link post:"]


def tab():
    r = lambda mes, d, name, red, link: [mes, "Video Views", "980", d, "Muro", name, "31/12/2026", red, link]  # noqa
    return [["Equipo de Clínica Demo"], HEAD,
            r("Noviembre", "11/11/2026", "Viejo", "Facebook", "https://www.facebook.com/share/r/AbCdEf1234/"),
            r("Diciembre", "04/12/2026", "Un día de trabajo", "Facebook", "https://www.facebook.com/reel/1000000000000001"),
            r("Diciembre", "04/12/2026", "Cocina", "Facebook", "https://www.facebook.com/reel/1000000000000002"),
            r("Diciembre", "04/12/2026", "Un día de trabajo", "Instagram", "https://www.instagram.com/reel/Aa-AAAAaaaA/"),
            r("Diciembre", "04/12/2026", "Baño", "Instagram", "https://www.instagram.com/reel/BbBBbbBBbbB/"),
            r("Diciembre", "04/12/2026", "Perdido", "Instagram", "https://www.instagram.com/reel/NOPE123/"),
            r("Diciembre", "04/12/2025", "Año pasado", "Facebook", "https://www.facebook.com/reel/99999999")]


class BoostMeta:
    def __init__(self):
        self.calls, outer = [], self

        class R:
            def get_all(s2, path, params):
                if path.endswith("/instagram_accounts"):
                    return [{"id": "222", "username": "clinica"}]
                if path.endswith("/adsets"):
                    return [{"id": "800", "name": "CD | Boost NOVIEMBRE | Video Views", "account_id": "868",
                             "optimization_goal": "THRUPLAY", "created_time": "2026-11-11"},
                            {"id": "600", "name": "Social NOVIEMBRE AON | Wave15", "account_id": "868",
                             "optimization_goal": "CONVERSATIONS", "created_time": "2026-11-20"}]
                if path.endswith("/ads"):
                    return [{"name": n} for n in outer.ads]
                return []
        self.read, self.ads = R(), []

    def get(self, path, params=None):
        f = str((params or {}).get("fields", ""))
        if path == "222/media":
            return {"data": [{"id": "m1", "shortcode": "Aa-AAAAaaaA"}, {"id": "m2", "shortcode": "BbBBbbBBbbB"}]}
        if f.startswith("post_id"):
            return {"post_id": "111_5" + path[-4:]}
        if f == "id" and path.startswith("111_5"):
            return {"id": path}
        if f.startswith("id,name,account_id"):
            return {"id": path, "name": "CD | Boost NOVIEMBRE | Video Views", "account_id": "868"}
        if f.startswith("optimization_goal"):
            return {"optimization_goal": "THRUPLAY", "daily_budget": "2000"}
        if f == "preview_shareable_link":
            return {"preview_shareable_link": f"https://fb.me/{path}"}
        if f == "currency":
            return {"currency": "PEN"}
        return {}

    def copy_adset(self, adset_id, start, end):
        self.calls.append(("copy", adset_id))
        return "880"

    def rename(self, oid, name):
        self.calls.append(("rename", oid, name))

    def set_copy_budget(self, adset_id, minor):
        self.calls.append(("budget", adset_id, minor))

    def create_creative(self, params):
        self.calls.append(("creative", params))
        return str(950 + sum(1 for c in self.calls if c[0] == "creative"))

    def create_ad(self, name, adset_id, creative_id):
        self.calls.append(("ad", name, adset_id, creative_id))
        return str(990 + sum(1 for c in self.calls if c[0] == "ad"))


def test_parse_links():
    assert bo.parse_link("https://www.facebook.com/reel/1000000000000001") == {"net": "fb", "id": "1000000000000001"}
    assert bo.parse_link("https://www.instagram.com/reel/CcCCccCCccC/") == {"net": "ig", "code": "CcCCccCCccC"}
    assert bo.parse_link("https://www.facebook.com/share/r/AbCdEf1234/")["share"]
    assert bo.parse_link("https://www.facebook.com/ClinicaDemo/videos/1234567890") == {"net": "fb", "id": "1234567890"}
    assert bo.parse_link("hola") == {}


def test_dry_run_resolves_posts_and_plans_copy(home):
    r = bo.run(reg(home), "cd", "2026-12", google=FakeGoogle(tab()), meta=BoostMeta())
    rows = {c["name"]: c for c in r["rows"]}
    assert set(rows) == {"Un día de trabajo - FB", "Cocina", "Un día de trabajo - IG", "Baño", "Perdido"}
    assert rows["Un día de trabajo - FB"]["post"] == {"net": "fb", "story_id": "111_50001"}
    assert rows["Baño"]["post"] == {"net": "ig", "media_id": "m2", "ig": "222"}
    assert not rows["Perdido"]["ready"] and rows["Perdido"]["issues"]
    assert r["adset"]["copy_from"]["id"] == "800" and "DICIEMBRE" in r["adset"]["new_name"]
    assert r["summary"]["ready"] == 4


def test_execute_creates_paused_ads_from_existing_posts_and_resumes(home):
    with pytest.raises(GuardrailError):
        bo.run(reg(home), "cd", "2026-12", google=FakeGoogle(tab()), meta=BoostMeta(), execute=True)
    m = BoostMeta()
    r = bo.run(reg(home), "cd", "2026-12", google=FakeGoogle(tab()), meta=m, execute=True, confirm=True,
               reason="boost dic", daily_budget=25)
    assert m.calls[0] == ("copy", "800") and ("budget", "880", 2500) in m.calls
    cr = [c[1] for c in m.calls if c[0] == "creative"]
    assert {"name": "Baño", "object_id": "111", "instagram_user_id": "222", "source_instagram_media_id": "m2"} in cr
    assert any(c.get("object_story_id") == "111_50001" and c.get("instagram_user_id") == "222" for c in cr)
    assert len(r["created"]) == 4 and all(c[2] == "880" for c in m.calls if c[0] == "ad")
    # again: same ad set from the state file, nothing duplicated
    m2 = BoostMeta()
    m2.ads = [c["name"] for c in r["created"]]
    r2 = bo.run(reg(home), "cd", "2026-12", google=FakeGoogle(tab()), meta=m2, execute=True, confirm=True,
                reason="boost dic")
    assert not any(c[0] in ("copy", "creative", "ad") for c in m2.calls) and r2["adset"]["existing"]["id"] == "880"


def test_per_post_one_adset_per_row_with_split_budget(home):
    r = bo.run(reg(home), "cd", "2026-12", google=FakeGoogle(tab()), meta=BoostMeta(), per_post=True,
               source_adset_id="800", daily_budget=50)
    assert r["adset"]["new_adsets"] == 4 and r["adset"]["daily_budget_each"] == 12.5
    names = {c.get("adset_name") for c in r["rows"] if c["ready"]}
    assert "Boost DICIEMBRE | ThruPlay | Cocina | Q42026 DIC" in names
    m = BoostMeta()
    r = bo.run(reg(home), "cd", "2026-12", google=FakeGoogle(tab()), meta=m, per_post=True, source_adset_id="800",
               daily_budget=50, execute=True, confirm=True, reason="boost dic")
    assert sum(1 for c in m.calls if c[0] == "copy") == 4
    assert sum(1 for c in m.calls if c[0] == "budget" and c[2] == 1250) == 4
    assert len(r["created"]) == 4
    m2 = BoostMeta()
    r2 = bo.run(reg(home), "cd", "2026-12", google=FakeGoogle(tab()), meta=m2, per_post=True, source_adset_id="800",
                daily_budget=50, execute=True, confirm=True, reason="boost dic")
    assert not any(c[0] in ("copy", "ad") for c in m2.calls) and r2["created"] == []


def test_post_not_found_reports_metas_error(home):
    from vacho.errors import AuthError

    class NoPerm(BoostMeta):
        def get(self, path, params=None):
            if path == "222/media" or str((params or {}).get("fields", "")).startswith("post_id") or \
                    str(path).startswith("111_") or path.startswith("111/"):
                raise AuthError("(#10) Requires pages_read_engagement permission", platform="Meta")
            return super().get(path, params)
    r = bo.run(reg(home), "cd", "2026-12", google=FakeGoogle(tab()), meta=NoPerm())
    assert r["summary"]["ready"] == 0
    assert any("pages_read_engagement" in d for d in r["diagnostics"])


def test_per_post_with_lifetime_source_creates_with_daily_budget(home):
    class Lifetime(BoostMeta):
        def get(self, path, params=None):
            f = str((params or {}).get("fields", ""))
            if f == "daily_budget,lifetime_budget":
                return {"daily_budget": "0", "lifetime_budget": "30000"}
            if f == bo.la.LaunchClient.RECREATE_FIELDS:
                return {"account_id": "868", "campaign_id": "c9", "targeting": {"geo_locations": {}},
                        "optimization_goal": "THRUPLAY"}
            return super().get(path, params)

        def create_adset_like(self, src, name, start, end, minor, attr, whatsapp=None):
            self.calls.append(("create", name, minor))
            return "870"
    with pytest.raises(GuardrailError):
        bo.run(reg(home), "cd", "2026-12", google=FakeGoogle(tab()), meta=Lifetime(), per_post=True,
               source_adset_id="800", execute=True, confirm=True, reason="t")
    m = Lifetime()
    r = bo.run(reg(home), "cd", "2026-12", google=FakeGoogle(tab()), meta=m, per_post=True, source_adset_id="800",
               daily_budget=25, execute=True, confirm=True, reason="t")
    assert r["adset"]["source_budget"].startswith("total")
    assert not any(c[0] == "copy" for c in m.calls) and sum(1 for c in m.calls if c[0] == "create") == 4
    assert all(c[2] == 625 for c in m.calls if c[0] == "create")
    assert not any(c[0] == "budget" for c in m.calls)


# ---- 0.44.2: guardas de la parte que gasta plata ------------------------------------------------------
WRITES = ("copy", "rename", "budget", "creative", "ad", "create")


def writes(m):
    return [c for c in m.calls if c[0] in WRITES]


def test_dry_run_never_writes_to_meta_or_the_tracker(home):
    m, g = BoostMeta(), FakeGoogle(tab())
    bo.run(reg(home), "cd", "2026-12", google=g, meta=m, daily_budget=25)
    bo.run(reg(home), "cd", "2026-12", google=g, meta=m, per_post=True, source_adset_id="800", daily_budget=50)
    assert writes(m) == [] and g.writes == []


@pytest.mark.parametrize("kw, err", [
    ({"month": "2026-13"}, InputError),
    ({"month": "dic-2026"}, InputError),
    ({"source_adset_id": "800", "target_adset_id": "880"}, InputError),
    ({"execute": True, "confirm": False, "reason": "boost dic"}, GuardrailError),
    ({"execute": True, "confirm": True, "reason": "   "}, GuardrailError),
])
def test_bad_or_unconfirmed_runs_stop_before_touching_meta(home, kw, err):
    m, g = BoostMeta(), FakeGoogle(tab())
    kw = {"month": "2026-12", **kw}
    with pytest.raises(err):
        bo.run(reg(home), "cd", google=g, meta=m, **kw)
    assert m.calls == [] and g.writes == []


def test_execute_stops_if_it_cannot_check_for_duplicates(home):
    m = BoostMeta()
    r = bo.run(reg(home), "cd", "2026-12", google=FakeGoogle(tab()), meta=m, execute=True, confirm=True,
               reason="boost dic", daily_budget=25)
    assert len(r["created"]) == 4
    blind = BoostMeta()
    read_all = blind.read.get_all

    def get_all(path, params):
        if path.endswith("/ads"):
            raise APIError("timeout", platform="Meta")
        return read_all(path, params)
    blind.read.get_all = get_all
    with pytest.raises(GuardrailError):
        bo.run(reg(home), "cd", "2026-12", google=FakeGoogle(tab()), meta=blind, execute=True, confirm=True,
               reason="boost dic")
    assert writes(blind) == []


def test_execute_logs_the_reason_and_never_writes_the_tracker(home):
    g, m = FakeGoogle(tab()), BoostMeta()
    bo.run(reg(home), "cd", "2026-12", google=g, meta=m, execute=True, confirm=True,
           reason="boost diciembre revisado", daily_budget=25)
    r = reg(home)
    log = (r.configs.root / r.settings("cd").changelog_path).read_text(encoding="utf-8")
    assert "boost diciembre revisado" in log and log.count("boost diciembre revisado") >= 4
    assert g.writes == []


@pytest.mark.parametrize("per_post", [False, True])
def test_a_source_ad_set_from_another_account_is_refused(home, per_post):
    class Foreign(BoostMeta):
        def get(self, path, params=None):
            if str((params or {}).get("fields", "")).startswith("id,name,account_id"):
                return {"id": path, "name": "Otro cliente | Boost", "account_id": "999"}
            return super().get(path, params)
    m = Foreign()
    with pytest.raises(GuardrailError):
        bo.run(reg(home), "cd", "2026-12", google=FakeGoogle(tab()), meta=m, per_post=per_post,
               source_adset_id="800", daily_budget=25, execute=True, confirm=True, reason="t")
    assert writes(m) == []


def test_per_post_rebuild_from_another_account_creates_nothing(home):
    """If the copy has to be rebuilt and Meta reports another account, each row fails: nothing is created."""
    class Rebuild(BoostMeta):
        def get(self, path, params=None):
            f = str((params or {}).get("fields", ""))
            if f == "daily_budget,lifetime_budget":
                return {"daily_budget": "0", "lifetime_budget": "30000"}
            if f == bo.la.LaunchClient.RECREATE_FIELDS:
                return {"account_id": "999", "campaign_id": "c9", "optimization_goal": "THRUPLAY"}
            return super().get(path, params)

        def create_adset_like(self, *a, **k):
            self.calls.append(("create",))
            return "870"
    m = Rebuild()
    r = bo.run(reg(home), "cd", "2026-12", google=FakeGoogle(tab()), meta=m, per_post=True, source_adset_id="800",
               daily_budget=25, execute=True, confirm=True, reason="t")
    assert writes(m) == [] and r["created"] == []
    assert all(c["result"].startswith("falló") for c in r["rows"] if c.get("adset_name"))


def test_month_rows_needs_its_header_and_columns():
    with pytest.raises(InputError):
        bo.month_rows([["Equipo"], ["sin cabecera"]], "2026-12")
    with pytest.raises(InputError):
        bo.month_rows([["Mes", "Objetivo", "Link post"]], "2026-12")
    assert bo.month_rows([HEAD], "2026-12") == []


@pytest.mark.parametrize("per_post,each", [(False, 5000), (True, 1250)])
def test_a_cut_copy_gets_its_name_and_budget_on_the_next_run(home, per_post, each):
    """0.61: a stop between copying and setting the budget left last month's budget in the copy."""
    class Cut(BoostMeta):
        def rename(self, oid, name):
            raise KeyboardInterrupt
    how = dict(google=FakeGoogle(tab()), source_adset_id="800", per_post=per_post, execute=True, confirm=True,
               reason="boost", daily_budget=50)
    with pytest.raises(KeyboardInterrupt):
        bo.run(reg(home), "cd", "2026-12", meta=Cut(), **how)
    m = BoostMeta()
    bo.run(reg(home), "cd", "2026-12", meta=m, **how)
    copies = sum(c[0] == "copy" for c in m.calls)
    assert copies == (3 if per_post else 0)
    assert [c[2] for c in m.calls if c[0] == "budget"] == [each] * (copies + 1)
    assert sum(c[0] == "rename" for c in m.calls) == copies + 1


def test_boost_waits_its_turn_like_any_launch(home):
    from vacho import launch_guard as lg
    with lg.only_one(home, "cd", "lanzamiento"):
        with pytest.raises(GuardrailError, match="en marcha"):
            bo.run(reg(home), "cd", "2026-12", google=FakeGoogle(tab()), meta=BoostMeta(), execute=True, confirm=True,
                   reason="x")


def test_no_cents_currency_is_read_even_when_only_a_half_copy_is_left(home, monkeypatch):
    """0.61: with the currency unknown, 20,000 CLP a day became 2,000,000."""
    monkeypatch.setattr(BoostMeta, "get", _clp(BoostMeta.get))
    how = dict(google=FakeGoogle([r for n, r in enumerate(tab()) if n < 1 + _first_ready(home)]), source_adset_id="800",
               per_post=True, execute=True, confirm=True, reason="boost", daily_budget=20000)

    class Cut(BoostMeta):
        def rename(self, oid, name):
            raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        bo.run(reg(home), "cd", "2026-12", meta=Cut(), **how)
    m = BoostMeta()
    bo.run(reg(home), "cd", "2026-12", meta=m, **how)
    assert [c[2] for c in m.calls if c[0] == "budget"] == [20000]


def _clp(get):
    return lambda self, path, params=None: {"currency": "CLP"} if (params or {}).get("fields") == "currency" \
        else get(self, path, params)


def _first_ready(home):
    """How many rows of the tab it takes to have exactly one post ready."""
    for n in range(1, len(tab())):
        r = bo.run(reg(home), "cd", "2026-12", google=FakeGoogle(tab()[:n + 1]), meta=BoostMeta(), per_post=True,
                   source_adset_id="800", daily_budget=50)
        if sum(bool(c.get("ready")) for c in r["rows"]) == 1:
            return n
    raise AssertionError("no single ready row")


@pytest.mark.parametrize("per_post", [False, True])
def test_a_copy_whose_answer_was_lost_is_adopted(home, per_post):
    """0.61: Meta made the copy and the answer never came. The next run finds it instead of copying again."""
    from datetime import datetime, timezone

    from vacho.errors import LostAnswer
    born = []

    class Lost(BoostMeta):
        def __init__(self, lose=False):
            super().__init__()
            self.lose, real = lose, self.read.get_all

            def get_all(path, params):
                if "source_adset_id" in str(params.get("fields")):
                    return born
                return real(path, params)
            self.read.get_all = get_all

        def copy_adset(self, adset_id, start, end):
            self.calls.append(("copy", adset_id))
            n = str(7000 + len(born))
            born.append({"id": n, "name": "CD | Boost NOVIEMBRE - Copia", "source_adset_id": adset_id,
                         "created_time": datetime.now(timezone.utc).isoformat()})
            if self.lose:
                raise LostAnswer("timeout", platform="Meta")
            return n
    how = dict(google=FakeGoogle(tab()), source_adset_id="800", per_post=per_post, execute=True, confirm=True,
               reason="boost", daily_budget=50)
    try:
        bo.run(reg(home), "cd", "2026-12", meta=Lost(True), **how)
    except LostAnswer:
        pass
    asked = len(born)
    assert asked == (4 if per_post else 1)
    m = Lost()
    r = bo.run(reg(home), "cd", "2026-12", meta=m, **how)
    assert len(born) == asked and not any(c[0] == "copy" for c in m.calls) and len(r["created"]) == 4
    assert sorted(c[1] for c in m.calls if c[0] == "rename") == [str(7000 + n) for n in range(asked)]
    assert sum(c[2] for c in m.calls if c[0] == "budget") == 5000


def test_a_second_batch_cut_halfway_keeps_its_total(home):
    """Same total and number of posts as the first batch: the rest must keep this batch's share."""
    how = dict(source_adset_id="800", per_post=True, execute=True, confirm=True, reason="boost", daily_budget=50)
    first = BoostMeta()
    bo.run(reg(home), "cd", "2026-12", google=FakeGoogle(tab()), meta=first, **how)
    p = next((home / "launch").rglob("*.json"))
    d = json.loads(p.read_text())
    assert d["split"]["each"] == 12.5
    d["split"]["rows"], d["rows"] = [900, 901, 902, 903], {}  # an earlier batch, other rows
    p.write_text(json.dumps(d))

    class Cut(BoostMeta):
        def copy_adset(self, *a):
            if any(c[0] == "ad" for c in self.calls):
                raise KeyboardInterrupt
            return super().copy_adset(*a)
    cut, rest = Cut(), BoostMeta()
    with pytest.raises(KeyboardInterrupt):
        bo.run(reg(home), "cd", "2026-12", google=FakeGoogle(tab()), meta=cut, **how)
    bo.run(reg(home), "cd", "2026-12", google=FakeGoogle(tab()), meta=rest, **how)
    assert sum(c[2] for c in cut.calls + rest.calls if c[0] == "budget") == 5000


def test_a_stop_given_early_counts_in_a_boost(home, monkeypatch):
    import time
    made = []

    class Client(BoostMeta):
        def __init__(self, *a, stop_file=None, **k):
            super().__init__()
            self.started, self.stop_file = time.time() + 60, stop_file
            made.append(self)
    monkeypatch.setattr(bo.la, "LaunchClient", Client)
    before = time.time()
    bo.run(reg(home), "cd", "2026-12", google=FakeGoogle(tab()), execute=True, confirm=True, reason="x", daily_budget=50)
    assert before - 1 <= made[0].started <= time.time() and made[0].stop_file
