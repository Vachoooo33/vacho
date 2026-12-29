"""0.60: selling directly (purchases, value, ROAS) and selling by message, each measured on its own. Invented data."""
import json
from datetime import date, timedelta
from types import SimpleNamespace as NS

import pytest

from vacho import health, lab, publish, sales, tools
from vacho.dates import DateRange, parse_date_range
from vacho.errors import APIError, ConfigError
from vacho.registry import Registry
from vacho.config import ClientConfigs
from vacho.sources.google_ads import GoogleAdsSource
from vacho.sources.meta import MetaSource, normalize_meta_row
from vacho.store.sync import Syncer

from .conftest import NOSLEEP, FakeGAdsClient, FakeGAdsService, gads_row
from .test_store import FakeRegistry, home, syncer  # noqa: F401  (fixture)

D0, D1 = date(2026, 11, 28), date(2026, 12, 7)
DR = DateRange(D0, D1, "test")
WA = "onsite_conversion.messaging_conversation_started_7d+lead"


def put(reg, platform, cid, name, spend, results=0.0, level="campaign", eid=None, days=10, rtype=None, cur="PEN",
        end=D1, **extra):
    """`days` equal days of one campaign (or ad set) ending on `end`."""
    kind = {"campaign": "campaign", "adset": "adset"}[level]
    with reg.store.connect() as con:
        for i in range(days):
            con.execute("INSERT INTO fact_daily (client, platform, account_id, level, entity_kind, date, entity_id, "
                        "entity_name, campaign_id, campaign_name, currency, spend, impressions, clicks, results, "
                        "result_type, extra, synced_at) VALUES ('tienda_demo', ?, 'x', ?, ?, ?, ?, ?, ?, ?, ?, ?, 1000, "
                        "50, ?, ?, ?, now())",
                        [platform, level, kind, end - timedelta(days=i), eid or cid, name, cid, name, cur, spend, results,
                         rtype or (WA if platform == "meta" else "conversions (primary)"), json.dumps(extra)])


@pytest.fixture
def shop(home):  # noqa: F811
    """A shop that sells both ways: Meta to its website and to WhatsApp, Google Shopping, a call campaign and a video."""
    (home / "clients/tienda_demo.env").write_text("META_ACCESS_TOKEN=t\nMETA_AD_ACCOUNT_ID=222\n")
    reg = FakeRegistry(home)
    put(reg, "meta", "m1", "Web", 40, optimization_goal="OFFSITE_CONVERSIONS", objective="OUTCOME_SALES", purchases=2,
        purchase_value=300, actions={"omni_view_content": 100, "omni_add_to_cart": 12, "omni_initiated_checkout": 5})
    put(reg, "meta", "m1", "Web amplio", 40, level="adset", eid="s1", optimization_goal="OFFSITE_CONVERSIONS",
        objective="OUTCOME_SALES", purchases=2, purchase_value=300, event="PURCHASE")
    put(reg, "meta", "m2", "WhatsApp", 20, 8, optimization_goal="CONVERSATIONS", messaging_conversations_started=8)
    put(reg, "meta", "m3", "Video", 5, optimization_goal="THRUPLAY", thruplays=90)
    put(reg, "google_ads", "g1", "Shopping", 30, 3, channel_type="SHOPPING", purchases=3, purchase_value=390)
    put(reg, "google_ads", "g2", "Llamadas", 10, 2, channel_type="SEARCH", purchases=0, purchase_value=0)
    return reg


def read(reg, **kw):
    return sales.read(reg.store, "tienda_demo", D0, D1, today=date(2026, 12, 8), **kw)


# --- what the platforms send ---------------------------------------------------------------------------------
def test_meta_purchase_is_counted_once_with_its_own_value():
    actions = {"omni_purchase": 4, "purchase": 4, "offsite_conversion.fb_pixel_purchase": 3,
               "app_custom_event.fb_mobile_purchase": 1}
    values = {"omni_purchase": 500.0, "offsite_conversion.fb_pixel_purchase": 380.0}
    assert sales.meta_purchases(actions, values) == (4, 500.0)
    assert sales.meta_purchases({"offsite_conversion.fb_pixel_purchase": 3}, values) == (3, 380.0)
    assert sales.meta_purchases({"lead": 3}, {}) == (0.0, 0.0)


def test_meta_row_tells_an_unknown_value_from_zero():
    row = {"campaign_id": "1", "campaign_name": "Web", "spend": "100", "impressions": "10", "date_start": "2026-12-01",
           "date_stop": "2026-12-01", "actions": [{"action_type": "omni_purchase", "value": "5"}],
           "action_values": [{"action_type": "omni_purchase", "value": "400.5"}]}
    one = DateRange(date(2026, 12, 1), date(2026, 12, 1), "x")
    p = normalize_meta_row(row, "campaign", ["lead"], one, True)
    assert (p.extra["purchases"], p.extra["purchase_value"], round(p.extra["roas"], 3)) == (5, 400.5, 4.005)
    assert p.results == 0  # what the client calls a result does not change by itself
    row.pop("action_values")
    assert normalize_meta_row(row, "campaign", ["lead"], one, True).extra["purchase_value"] == 0
    p = normalize_meta_row(row, "campaign", ["lead"], one, True, values=False)
    assert p.extra["purchase_value"] is None and p.extra["roas"] is None


class Graph:
    """Meta that refuses `action_values` and answers the ad sets' events."""
    def __init__(self, refuse="action_values", adsets=None):
        self.refuse, self.adsets, self.fields = refuse, adsets, []

    def get_all(self, path, params, **how):
        if path.endswith("/adsets"):
            if self.adsets is None:
                raise APIError("no permission", platform="Meta")
            return self.adsets
        self.fields.append(params["fields"])
        if self.refuse and self.refuse in params["fields"]:
            raise APIError(f"(#100) {self.refuse} is not valid for fields param", platform="Meta")
        return []


def test_sync_keeps_going_when_meta_refuses_the_value_field():
    g = Graph()
    src = MetaSource(g, "act_1", ["lead"])
    src.raw(DR, "campaign", True)
    assert not src.has_values and "action_values" not in g.fields[-1] and "optimization_goal" in g.fields[-1]
    assert src.adset_events() == {}  # refused: unknown, never an error


def test_adset_events_are_read_once():
    g = Graph(refuse=None, adsets=[{"id": "1", "promoted_object": {"custom_event_type": "PURCHASE", "pixel_id": "9"}},
                                   {"id": "2", "promoted_object": {"page_id": "3"}}, {"id": "4"}])
    src = MetaSource(g, "act_1", ["lead"])
    assert src.adset_events() == {"1": "PURCHASE"} == src.adset_events() and src.has_values


def bought_row(cid, category, n, value, day="2026-12-01"):
    return NS(campaign=NS(id=cid), metrics=NS(conversions=n, conversions_value=value),
              segments=NS(date=day, conversion_action_category=NS(name=category)))


def test_google_separates_purchases_from_calls_and_never_asks_their_cost():
    svc = FakeGAdsService([[[bought_row(1, "PURCHASE", 3, 390), bought_row(1, "PHONE_CALL_LEAD", 2, 0),
                             bought_row(1, "PURCHASE", 1, 110), bought_row(2, "SUBMIT_LEAD_FORM", 5, 0)]]])
    got = sales.google_purchases(*GoogleAdsSource(FakeGAdsClient(svc), "1", sleep=NOSLEEP).purchase_records(DR))
    assert got == {("2026-12-01", "1"): [4.0, 500.0]}
    assert "cost_micros" not in svc.queries[0][1] and svc.queries[0][1].startswith("SELECT ")


def gads_sync(home, batches):  # noqa: F811
    (home / "clients/tienda_demo.env").write_text(
        "GOOGLE_ADS_CUSTOMER_ID=1\nGOOGLE_ADS_DEVELOPER_TOKEN=t\nGOOGLE_ADS_CLIENT_ID=c\nGOOGLE_ADS_CLIENT_SECRET=s\n"
        "GOOGLE_ADS_REFRESH_TOKEN=r\n")
    svc = FakeGAdsService(batches)
    reg = FakeRegistry(home, gads=GoogleAdsSource(FakeGAdsClient(svc), "1", sleep=NOSLEEP))
    out = Syncer(reg, today=date(2026, 12, 8)).sync("tienda_demo", "2026-12-01..2026-12-02", ["google_ads"])
    assert out["platforms"]["google_ads"]["status"] == "ok", out
    return reg, svc


def test_google_sync_stores_purchases_apart_from_every_conversion(home):  # noqa: F811
    camp = gads_row("PMax", "PERFORMANCE_MAX", 100, 1000, 50, 5, 500, date="2026-12-01")
    call = gads_row("Llamadas", "SEARCH", 50, 1000, 50, 5, 0, cid=2, date="2026-12-01")
    sold = [bought_row(1, "PURCHASE", 4, 480), bought_row(1, "PHONE_CALL_LEAD", 1, 20), bought_row(2, "PHONE_CALL_LEAD", 5, 0)]
    reg, svc = gads_sync(home, [[[camp, call]], [[]], [[]], [[]], [sold], [[]], [[]], [[]]])
    rows = reg.store.query("SELECT entity_name AS n, results AS r, conversions_value AS v, "
                           "CAST(extra->>'purchases' AS DOUBLE) AS p, CAST(extra->>'purchase_value' AS DOUBLE) AS pv "
                           "FROM fact_daily WHERE level = 'campaign' ORDER BY n")["rows"]
    assert rows == [{"n": "Llamadas", "r": 5, "v": 0, "p": 0, "pv": 0}, {"n": "PMax", "r": 5, "v": 500, "p": 4, "pv": 480}]


def test_google_sync_does_not_depend_on_the_purchases_query(home):  # noqa: F811
    camp = gads_row("PMax", "PERFORMANCE_MAX", 100, 1000, 50, 5, 500, date="2026-12-01")
    reg, svc = gads_sync(home, [[[camp]], [[]], [[]], [[]], ValueError("unknown segment")])
    asked = [q for _, q in svc.queries if "conversion_action_category" in q]
    assert len(asked) == 1  # the other levels would be refused too
    assert reg.store.query("SELECT results AS r, extra->>'purchases' AS p FROM fact_daily")["rows"] == [{"r": 5, "p": None}]


# --- both ways, apart ----------------------------------------------------------------------------------------
def test_each_way_of_selling_has_its_own_numbers(shop):
    out = read(shop)
    assert set(out["routes"]) == {"direct", "message", "lead", "other"}
    meta, google = out["routes"]["direct"]["by_platform"]
    assert (meta["platform"], meta["purchases"], meta["cost_per_purchase"], meta["value"], meta["roas"],
            meta["average_order"]) == ("meta", 20, 20, 3000, 7.5, 150)
    assert meta["steps"] == {"views": 1000, "carts": 120, "checkouts": 50, "purchases": 20}
    assert (google["purchases"], google["roas"], google["cost_per_purchase"]) == (30, 13.0, 10)
    assert "conversations" not in meta and "steps" not in google
    (chat,) = out["routes"]["message"]["by_platform"]
    assert (chat["conversations"], chat["cost_per_conversation"]) == (80, 2.5) and "purchases" not in chat
    (call,) = out["routes"]["lead"]["by_platform"]
    assert (call["platform"], call["leads"], call["cost_per_lead"]) == ("google_ads", 20, 5)
    assert out["routes"]["other"]["rows"][0]["name"] == "Video"
    assert sum(r["spend"] for r in out["routes"].values()) == 1050
    assert out["routes"]["direct"]["spend_share_pct"] == 66.7
    assert "hoja de seguimiento" in out["notes"][0]  # no CRM yet: it says what is missing
    assert not out["warnings"]


def test_the_same_event_goal_can_be_a_shop_or_a_form(shop):
    """Meta calls both OFFSITE_CONVERSIONS: the ad set's event tells them apart, and 'cart' is still a shop."""
    base = dict(optimization_goal="OFFSITE_CONVERSIONS", objective="OUTCOME_LEADS")
    put(shop, "meta", "m4", "Formulario web", 10, 1, leads=1, **base)
    put(shop, "meta", "m4", "Formulario web", 10, level="adset", eid="s4", event="LEAD", **base)
    base["objective"] = "OUTCOME_SALES"
    put(shop, "meta", "m5", "Tienda nueva", 10, purchases=0, purchase_value=0, **base)
    put(shop, "meta", "m5", "Tienda nueva", 10, level="adset", eid="s5", event="ADD_TO_CART", **base)
    out = read(shop)["routes"]
    assert [r["name"] for r in out["lead"]["rows"] if r["platform"] == "meta"] == ["Formulario web"]
    new = next(r for r in out["direct"]["rows"] if r["name"] == "Tienda nueva")
    assert new["optimizes_for"] == "ADD_TO_CART" and new["cost_per_purchase"] is None


def test_adset_level_and_unknown_event(shop):
    rows = read(shop, level="adset")["routes"]["direct"]["rows"]
    assert [(r["name"], r["campaign"], r["purchases"]) for r in rows] == [("Web amplio", "Web amplio", 20)]
    # an ad set without its event (Meta refused it) still counts if the campaign sells and has purchases
    with shop.store.connect() as con:
        con.execute("DELETE FROM fact_daily WHERE level = 'adset'")
        types = publish.campaign_types(con, "tienda_demo", D0, D1)
        assert sales.store_campaigns(con, "tienda_demo", D0, D1, types)[("meta", "x", "m1")] is None


def test_days_before_060_keep_purchases_and_say_the_value_is_missing(shop):
    put(shop, "meta", "m6", "Vieja", 10, optimization_goal="OFFSITE_CONVERSIONS", objective="OUTCOME_SALES",
        actions={"offsite_conversion.fb_pixel_purchase": 1})
    out = read(shop)
    old = next(r for r in out["routes"]["direct"]["rows"] if r["name"] == "Vieja")
    assert (old["purchases"], old["value"], old["roas"]) == (10, None, None)
    assert out["routes"]["direct"]["by_platform"][0]["roas"] is None  # half a value would be a false ROAS
    assert "re-sincroniza Meta" in out["warnings"][0]


@pytest.mark.parametrize("extra,word", [
    ({"purchases": 2, "purchase_value": 0}, "sin monto"),
    ({"purchases": 0, "purchase_value": 0, "actions": {"omni_initiated_checkout": 3}}, "30 pagos iniciados"),
    ({"purchases": 0.5, "purchase_value": 60}, "muy pocas"),
])
def test_warnings_in_plain_words(home, extra, word):  # noqa: F811
    (home / "clients/tienda_demo.env").write_text("")
    reg = FakeRegistry(home)
    put(reg, "meta", "m1", "Web", 40, level="adset", eid="s1", event="PURCHASE", optimization_goal="VALUE", **extra)
    put(reg, "meta", "m1", "Web", 40, optimization_goal="VALUE", **extra)
    (w,) = read(reg)["warnings"]
    assert word in w


def test_message_sales_come_from_the_sheet_or_crm(shop, monkeypatch):
    monkeypatch.setattr(type(shop.store), "crm_funnel", lambda self, *a, **k: {
        "rows": [{"origin": "whatsapp", "won": 10, "revenue": 1500.0}], "notes": []})
    out = read(shop)["routes"]
    (chat,) = out["message"]["by_platform"]
    assert (chat["won"], chat["cost_per_won"], chat["revenue"], chat["roas_closed"]) == (10, 20, 1500, 7.5)
    assert "won" not in out["direct"]["by_platform"][0]


def test_empty_store_and_empty_range(home, shop):  # noqa: F811
    with pytest.raises(ConfigError):
        sales.read(shop.store, "tienda_demo", date(2025, 1, 1), date(2025, 1, 31))
    with pytest.raises(ConfigError):
        sales.read(NS(exists=False), "tienda_demo", D0, D1)


# --- the other tools ------------------------------------------------------------------------------------------
def perf(reg):
    out = reg.store.performance("tienda_demo", D0, D1, "campaign")
    return out, {r["entity_id"]: r for r in out["rows"]}, {t["platform"]: t for t in out["totals_by_platform"]}


def test_performance_keeps_purchases_out_of_the_cost_per_conversation(shop):
    out, rows, tot = perf(shop)
    assert rows["m1"]["goal"] == {"unit": "purchases", "count": 20.0, "cost_per": 20.0, "value": 3000.0, "roas": 7.5}
    assert "goal" not in rows["m2"] and "goal" not in rows["g2"]
    assert tot["meta"]["cost_per_result"] == 2.5 and tot["meta"]["by_goal"]["purchases"]["roas"] == 7.5
    # Google's purchases are already inside its conversions: shown apart, not taken away
    assert tot["google_ads"]["results"] == 50 and tot["google_ads"]["cost_per_result"] == 8
    assert tot["google_ads"]["by_goal"]["purchases"]["already_in_results"]
    assert "get_sales" in out["goal_note"]


def test_purchases_as_the_clients_result_stay_in_the_total(home):  # noqa: F811
    (home / "clients/tienda_demo.env").write_text("")
    reg = FakeRegistry(home)
    put(reg, "meta", "m1", "Web", 40, 2, rtype="omni_purchase", optimization_goal="VALUE", purchases=2, purchase_value=300)
    _, _, tot = perf(reg)
    assert (tot["meta"]["results"], tot["meta"]["cost_per_result"]) == (20, 20)
    assert publish._result_kind("meta", "omni_purchase") == "purchases"


def test_quick_view_and_tool(shop, monkeypatch):
    monkeypatch.setattr("vacho.tools._dr", lambda reg, s, v: parse_date_range(v, today=date(2026, 12, 8)))
    row = next(r for r in tools.quick_view(shop, "tienda_demo")["rows"] if r["name"] == "Web")
    assert row["result_type"] == "purchases" and row["30d"]["roas"] == 7.5 and row["30d"]["value"] == 3000
    out = tools.sales_by_route(shop, "tienda_demo", "last_30d")
    assert out["date_range"]["end"] == "2026-12-07" and out["stage_names"] and "setup_hint" not in out
    with shop.store.connect() as con:
        con.execute("DELETE FROM fact_daily WHERE entity_id = 'm2'")
    assert "META_RESULT_ACTIONS=omni_purchase" in tools.sales_by_route(shop, "tienda_demo", "last_30d")["setup_hint"]


def test_portal_block_matches_the_store_and_is_absent_without_direct_sales(shop):
    s = shop.settings("tienda_demo")
    got = publish.build_sales(shop.store, s, date(2026, 11, 24), D1, 14, "PEN")
    meta, google = got["direct"]
    assert (sum(meta["spend"]), sum(meta["purchases"]), sum(meta["value"])) == (400, 20, 3000)
    assert meta["spend"][:4] == [0, 0, 0, 0] and all(len(v) == 14 for v in meta["steps"].values())
    assert google["platform"] == "google_ads" and "steps" not in google and sum(google["purchases"]) == 30
    assert got["message"] == [{"platform": "meta", "spend": [0] * 4 + [20] * 10, "conversations": [0] * 4 + [8] * 10}]
    assert "Shopping" not in json.dumps(got) and "m1" not in json.dumps(got)  # no names or ids
    built = publish.build_workspace(shop, "tienda_demo", 14)
    assert built["workspace"]["sales"]["direct"][0]["platform"] == "meta"
    units = {e[2]: e[5:] for a in built["detail"]["accounts"] for e in a["entities"] if e[0] == "c"}
    assert units["Web"] == units["Shopping"] == ["purchases"] and units["Llamadas"] == []
    with shop.store.connect() as con:
        con.execute("DELETE FROM fact_daily WHERE entity_id IN ('m1', 's1', 'g1') OR campaign_id = 'm1'")
    assert publish.build_sales(shop.store, s, date(2026, 11, 24), D1, 14, "PEN") is None


def test_an_account_that_sells_both_ways_is_two_lines(shop):
    built = publish.build_workspace(shop, "tienda_demo", 10)
    acc = built["workspace"]["accounts"]
    got = {a["label"]: (a["result"], sum(a["daily"]["spend"]), sum(a["daily"]["results"])) for a in acc}
    # the 8 conversations a day cost 25 (chat and video), not 65: the store's 40 are apart, with its purchases
    assert got == {"Meta Ads": ("messages_leads", 250, 80), "Meta Ads · web": ("purchases", 400, 20),
                   "Google Ads": ("conversions", 100, 20), "Google Ads · web": ("purchases", 300, 30)}
    for a in built["detail"]["accounts"]:  # each campaign under its own line, and the parts still add up
        mine = [i for i, e in enumerate(a["entities"]) if e[0] == "c"]
        assert sum(r[2] for r in a["rows"] if r[0] in mine) == got[acc[a["account"]]["label"]][1]
    web = next(a for a in built["detail"]["accounts"] if acc[a["account"]]["label"] == "Meta Ads · web")
    assert [e[:3] for e in web["entities"]] == [["c", -1, "Web"], ["s", 0, "Web amplio"]]


def test_an_account_that_only_sells_directly_is_one_line_in_purchases(shop):
    with shop.store.connect() as con:
        con.execute("DELETE FROM fact_daily WHERE entity_id IN ('m2', 'g2')")
    acc = publish.build_workspace(shop, "tienda_demo", 10)["workspace"]["accounts"]
    assert [(a["label"], a["result"], sum(a["daily"]["results"]), sum(a["daily"]["spend"])) for a in acc] == [
        ("Google Ads", "purchases", 30, 300), ("Meta Ads", "purchases", 20, 450)]


def test_store_campaigns_do_not_read_as_money_without_sales_in_the_real_cost(shop):
    def crm(n, campaign):
        with shop.store.connect() as con:
            for i in range(n):
                con.execute("INSERT INTO crm_contacts (client, contact_id, contact_key, created_date, campaign_name, synced_at) "
                            "VALUES ('tienda_demo', ?, ?, ?, ?, now())", [f"{campaign}{i}", f"{campaign}{i}", D1, campaign])
    crm(8, "WhatsApp")
    f = shop.store.crm_funnel("tienda_demo", D0, D1, today=date(2026, 12, 8))
    assert {r["origin"]: r["spend"] for r in f["rows"]} == {"WhatsApp": 200, "Video": 50}
    assert f["data_quality"]["direct_sales_spend_left_out"] == 400 and "get_sales" in f["notes"][0]
    crm(21, "Web")  # the team knows more people from it than purchases it had: it also sells by chat, so it counts
    f = shop.store.crm_funnel("tienda_demo", D0, D1, today=date(2026, 12, 8))
    assert {r["origin"]: r["spend"] for r in f["rows"]}["Web"] == 400
    assert "direct_sales_spend_left_out" not in f["data_quality"]


def test_alert_when_a_shop_that_sold_every_day_stops():
    y = date(2026, 12, 9)
    days = {y - timedelta(days=i): (50.0, 0.0 if i < 2 else 3.0) for i in range(16)}
    alerts = []
    health.purchase_checks(days, "meta", y, alerts)
    assert alerts[0]["check"] == "compras_cero" and "tienda" in alerts[0]["message"]
    for over in ({y: (50.0, 1.0)}, {y: (0.0, 0.0)}, {d: (50.0, 0.0 if d >= y - timedelta(days=1) else 1.0) for d in days}):
        alerts = []
        health.purchase_checks({**days, **over}, "meta", y, alerts)
        assert not alerts  # it sold, it stopped spending, or two quiet days are normal there


# --- objectives labs: ready, nothing runs by itself ------------------------------------------------------------
def test_meta_lab_store_combos_ask_for_the_right_pieces():
    from vacho.objectives import SEEDS
    by = {c["id"]: c for c in SEEDS}
    assert {"sales.website.offsite_conversions", "sales.website.offsite_conversions.cart",
            "sales.website.offsite_conversions.checkout", "sales.website.offsite_conversions.catalog",
            "sales.website.value", "sales.website.value.min_roas", "sales.website.value.catalog"} <= set(by)
    s = NS(meta_page_id="1", meta_lab_pixel_id="2", meta_lab_link="https://x.pe", meta_lab_product_set_id=None,
           meta_ig_user_id=None, meta_lab_whatsapp=None, meta_lab_app_id=None, meta_lab_app_url=None,
           meta_lab_country="PE")
    cat = by["sales.website.offsite_conversions.catalog"]
    assert not lab._have(s, "catalog")
    s.meta_lab_product_set_id = "77"
    assert lab.promoted_object(s, cat) == {"pixel_id": "2", "custom_event_type": "PURCHASE", "product_set_id": "77"}
    assert lab.promoted_object(s, by["sales.website.offsite_conversions.cart"]) == {
        "pixel_id": "2", "custom_event_type": "ADD_TO_CART"}
    assert by["sales.website.value.min_roas"]["bid"]["bid_strategy"] == "LOWEST_COST_WITH_MIN_ROAS"


def test_store_combos_are_not_launched_from_a_proposal():
    from vacho.launch_structure import _combo, _promoted
    for cid in ("sales.website.value.catalog", "sales.website.value.min_roas"):
        po, missing = _promoted(NS(), _combo(cid), None, None, "9")
        assert po is None and "Ads Manager" in missing[0]


def test_google_lab_skips_shopping_without_a_merchant_center():
    from vacho import gads_lab
    need = [c for c in gads_lab.COMBOS if gads_lab.needs_merchant(c)]
    assert len(need) == 6 and {c["type"] for c in need} == {"SHOPPING", "PERFORMANCE_MAX"}
    ops = gads_lab.operations("1", need[0], 1, "x", "123")
    assert ops[1]["campaign_operation"]["create"]["shopping_setting"] == {"merchant_id": 123, "campaign_priority": 0}
    plain = next(c for c in gads_lab.COMBOS if c["id"] == "pmax.maximize_conversion_value")
    assert "shopping_setting" not in gads_lab.operations("1", plain, 1, "x", "123")[1]["campaign_operation"]["create"]


def test_lab_settings_are_read_from_the_client_profile(home):  # noqa: F811
    (home / "clients/lab_demo.env").write_text("META_LAB_PRODUCT_SET_ID= 77 \nGOOGLE_ADS_LAB_MERCHANT_ID=123-456\n")
    s = Registry(ClientConfigs(home)).settings("lab_demo")
    assert (s.meta_lab_product_set_id, s.gads_lab_merchant_id) == ("77", "123456")
