"""0.50: live test of the objectives lab. Fake Meta session, no network."""
import json
import zlib
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from vacho import lab, lab_live
from vacho.config import ClientConfigs
from vacho.errors import ConfigError, GuardrailError, InputError
from vacho.registry import Registry

from .test_lab import LAB_ENV, FakeMeta, Resp

NOW = datetime(2026, 12, 15, 9, 0, tzinfo=ZoneInfo("America/Lima"))
PAYING = {"name": "Vacho Lab", "currency": "PEN", "account_status": 1, "min_daily_budget": "300",
          "amount_spent": "0", "spend_cap": "5000", "funding_source": "777"}


class LiveMeta(FakeMeta):
    def __init__(self, account=None, **kw):
        super().__init__(account=account or dict(PAYING), **kw)
        self.reject_ads = set()

    def get(self, url, params=None, timeout=None):
        path = url.split("/v24.0/")[-1]
        if path == "act_123/adimages":
            return Resp({"data": []})
        if path.endswith("/insights") and path != "act_123/insights":
            return Resp({"data": [{"spend": "3.10", "impressions": "900", "reach": "700", "clicks": "12",
                                   "actions": [{"action_type": "link_click", "value": "12"},
                                               {"action_type": "video_view", "value": "4"}]}]})
        return super().get(url, params, timeout)

    def post(self, url, data=None, files=None, timeout=None):
        path = url.split("/v24.0/")[-1]
        if path == "act_123/adimages":
            self.posts.append((path, {"files": list(files)}))
            return Resp({"images": {"vacho-lab.png": {"hash": "h1"}}})
        if path == "act_123/adcreatives":
            self.posts.append((path, data))
            self.next_id += 1
            return Resp({"id": str(self.next_id)})
        if path == "act_123/ads":
            self.posts.append((path, data))
            if json.loads(data["creative"])["creative_id"] in self.reject_ads:
                return Resp({"error": {"code": 100, "error_subcode": 1487, "message": "bad ad"}}, 400)
            self.next_id += 1
            self.objects[str(self.next_id)] = {"effective_status": "PAUSED"}
            return Resp({"id": str(self.next_id)})
        return super().post(url, data, files, timeout)


@pytest.fixture
def home(tmp_path):
    (tmp_path / "clients").mkdir()
    (tmp_path / ".env").write_text("VACHO_ENABLE_WRITES=true\n")
    (tmp_path / "clients/sandbox.env").write_text(LAB_ENV + "META_LAB_LIVE_CAP=50\nMETA_LAB_LINK=https://crowbar.pe/vacho\n"
                                                  "META_LAB_PIXEL_ID=42\nTIMEZONE=America/Lima\n")
    return tmp_path


def cli(fake):
    return lab_live.LiveLabClient("w", None, "v24.0", "act_123", session=fake, sleep=lambda x: None)


def reg_of(home):
    return Registry(ClientConfigs(home))


def go(home, fake, **kw):
    return lab_live.run(reg_of(home), "sandbox", meta=cli(fake), now=NOW, **kw)


def test_needs_a_cap_in_the_lab_profile(home):
    (home / "clients/sandbox.env").write_text(LAB_ENV)
    with pytest.raises(ConfigError, match="spending cap"):
        go(home, LiveMeta())


def test_dry_run_shows_plan_and_maximum_and_posts_nothing(home):
    fake = LiveMeta()
    out = go(home, fake)
    assert out["dry_run"] and "blocked" not in out and not fake.posts
    assert [p["id"] for p in out["plan"]] == list(lab_live.LIVE_COMBOS)
    assert out["max_total"] == 24.0  # 4 × (2 × S/3.00)
    assert out["account"]["spend_limit"] == {"cap": 50.0, "spent": 0.0, "left": 50.0, "left_minor": 5000}


@pytest.mark.parametrize("acct,why", [
    ({"spend_cap": "0"}, "límite de gasto"),                       # no Meta limit
    ({"spend_cap": "20000"}, "límite de gasto"),                   # limit leaves more than the cap
    ({"funding_source": None}, "medio de pago"),
    ({"spend_cap": "3000", "amount_spent": "1000"}, "suman 24"),   # 24 does not fit in the 20 left
])
def test_refuses_without_a_tight_meta_limit_or_payment(home, acct, why):
    fake = LiveMeta(account={**PAYING, **acct})
    if acct.get("funding_source", 1) is None:
        fake.account.pop("funding_source")
    out = go(home, fake)
    assert why in out["blocked"]
    with pytest.raises(GuardrailError):
        go(home, fake, execute=True, confirm=True, reason="x")
    assert not fake.posts


def test_only_the_live_combos(home):
    with pytest.raises(InputError):
        go(home, LiveMeta(), combos=["leads.on_ad.lead_generation"])


def test_execute_builds_paused_then_switches_on_with_lifetime_budget_and_end(home):
    fake = LiveMeta()
    with pytest.raises(GuardrailError):
        go(home, fake, execute=True)
    out = go(home, fake, combos=["awareness.none.reach", "engagement.messenger.conversations"],
             execute=True, confirm=True, reason="prueba en vivo")
    assert all(r["status"] == "activo" for r in out["combos"].values())
    adsets = [d for p, d in fake.posts if p == "act_123/adsets"]
    assert all(d["status"] == "PAUSED" and d["lifetime_budget"] == 600 and "daily_budget" not in d for d in adsets)
    assert all(d["end_time"].startswith("2026-12-16T09:10") for d in adsets)
    ads = [d for p, d in fake.posts if p == "act_123/ads"]
    assert all(d["status"] == "PAUSED" for d in ads)
    ons = [p for p, d in fake.posts if p.isdigit() and d.get("status") == "ACTIVE"]
    ids = {x["id"] for x in lab.load(reg_of(home).configs, "sandbox")["created"]}
    assert len(ons) == 6 and set(ons) <= ids  # 2 × campaign, ad set, ad; only ids this run created
    msg = next(json.loads(d["object_story_spec"]) for p, d in fake.posts if p == "act_123/adcreatives"
               and "messenger" in d["name"])
    assert msg["link_data"]["call_to_action"]["type"] == "MESSAGE_PAGE"
    # one live test at a time
    again = go(home, fake)
    assert "Ya hay una prueba en vivo" in again["blocked"]


def test_a_combo_that_fails_stays_paused_and_the_rest_go_on(home):
    fake = LiveMeta()
    fake.reject_ads = {"9003"}  # first combo's creative: campaign 9001, ad set 9002, creative 9003
    out = go(home, fake, combos=["awareness.none.reach", "traffic.website.link_clicks"],
             execute=True, confirm=True, reason="x")
    reach, traffic = out["combos"]["awareness.none.reach"], out["combos"]["traffic.website.link_clicks"]
    assert reach["status"] == "rechazado" and reach["step"] == "ad" and traffic["status"] == "activo"
    ons = {p for p, d in fake.posts if p.isdigit() and d.get("status") == "ACTIVE"}
    assert reach["campaign"] not in ons and reach["adset"] not in ons


def test_status_reads_delivery_and_export_carries_only_the_verdict(home):
    fake = LiveMeta()
    go(home, fake, combos=["traffic.website.link_clicks"], execute=True, confirm=True, reason="x")
    st = lab_live.status(reg_of(home), "sandbox", meta=cli(fake))
    row = st["combos"]["traffic.website.link_clicks"]
    assert row["verdict"] == "entregó" and row["results"] == {"link_click": "12"}
    exp = lab.matrix_export(reg_of(home))
    assert exp["live"] == {"traffic.website.link_clicks": {"verdict": "entregó", "at": "2026-12-15"}}


def test_archive_takes_ads_first_and_works_with_the_limit_used_up(home):
    fake = LiveMeta()
    go(home, fake, combos=["traffic.website.link_clicks"], execute=True, confirm=True, reason="x")
    fake.account["amount_spent"] = "5000"  # limit used up
    out = lab.archive(reg_of(home), "sandbox", execute=True, confirm=True, reason="fin", meta=cli(fake))
    kinds = [x["type"] for x in lab.load(reg_of(home).configs, "sandbox")["created"]
             if x["id"] in out["archived"][:1]]
    assert kinds == ["ad"] and len(out["archived"]) == 3


def test_validate_mode_still_runs_on_the_paying_lab_account(home):
    fake = LiveMeta()
    out = lab.run(reg_of(home), "sandbox", ["awareness"], execute=True, confirm=True, reason="x",
                  meta=lab.LabClient("w", None, "v24.0", "act_123", session=fake, sleep=lambda x: None))
    assert out["executed"]


def test_generated_image_is_a_valid_png():
    b = lab_live.png(60, 60)
    assert b[:8] == b"\x89PNG\r\n\x1a\n" and b[-8:-4] == b"IEND"
    idat = b[b.index(b"IDAT") + 4:b.index(b"IEND") - 8]
    assert len(zlib.decompress(idat)) == 60 * (1 + 60 * 3)


def test_tools_registered(home):
    import asyncio

    from fastmcp import Client

    from vacho.server import build_server

    async def names():
        async with Client(build_server(reg_of(home))) as c:
            return {t.name for t in await c.list_tools()}
    assert {"meta_lab_live", "meta_lab_live_status"} <= asyncio.run(names())
