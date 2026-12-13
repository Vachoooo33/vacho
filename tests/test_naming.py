"""0.26: naming convention, audit and bulk rename."""
import pytest

from vacho import naming as n
from vacho.config import ClientConfigs
from vacho.errors import GuardrailError
from vacho.registry import Registry

NAMES = ["Social OCTUBRE AON | Wave15 | HM-Broad Lima Metropolitana | Q42026 NOV",
         "Social OCTUBRE AON | Wave14 | HM-Broad Lima Metropolitana | Q42026 OCT",
         "Social SEPTIEMBRE AON | Wave13 | HM-Broad Lima Metropolitana | Q32026 SEPT",
         "Social JUNIO AON | Wave4 | HM-Broad Lima Metropolitana | Q22026 JUNIO - abo",
         "Social OCTUBRE AON | Ganadores | HM-Broad Lima Metropolitana | Q42026 OCT",
         "Social OCTUBRE AON | Wave14 | HM-Broad Lima Metropolitana | Q42026 OCT - Copia"]


def test_infer_and_next_name():
    c = n.infer(NAMES)
    assert c["template"] == "Social {MES} AON | Wave{n} | HM-Broad Lima Metropolitana | Q{T}{AAAA} {MES3}"
    assert n.next_name(NAMES[0], "2026-12", NAMES) == \
        "Social DICIEMBRE AON | Wave16 | HM-Broad Lima Metropolitana | Q42026 DIC"
    assert n.next_name(NAMES[0], "2027-01", NAMES + ["Social DICIEMBRE AON | Wave16"]) == \
        "Social ENERO AON | Wave17 | HM-Broad Lima Metropolitana | Q12027 ENE"
    assert n.next_name("Ondas de choque - Dr. Marín", "2026-12") == "Ondas de choque - Dr. Marín"


def test_check_and_fix():
    t = n.infer(NAMES)["template"]
    assert n.check(NAMES[0], t) == ["dice dos meses distintos"]
    assert n.propose_fix(NAMES[0], "2026-11").startswith("Social NOVIEMBRE AON | Wave15")
    assert "Copy" in n.check(NAMES[5], t)[0]
    assert n.propose_fix(NAMES[5], "2026-11").endswith("Q42026 OCT")
    assert n.check(NAMES[1], t) == []


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.delenv("VACHO_ENABLE_WRITES", raising=False)
    (tmp_path / "clients").mkdir()
    (tmp_path / ".env").write_text("VACHO_ENABLE_WRITES=true\n")
    (tmp_path / "clients/cd.env").write_text(
        "META_AD_ACCOUNT_ID=act_868\nMETA_ACCESS_TOKEN=r\nMETA_WRITE_ACCESS_TOKEN=w\n")
    return tmp_path


class Meta:
    def __init__(self):
        self.renamed = []
        rows = [{"id": str(100 + i), "name": nm, "effective_status": "ACTIVE", "created_time": "2026-11-09"}
                for i, nm in enumerate(NAMES)] + [{"id": "200", "name": NAMES[1], "effective_status": "PAUSED",
                                                   "created_time": "2026-10-01"}]

        class R:
            def get_all(s2, path, params):
                return rows
        self.rows, self.read = rows, R()

    def get_all(self, path, params):
        return self.rows

    def get(self, oid, params=None):
        acc = "999" if oid == "777" else "868"
        name = next((r["name"] for r in self.rows if r["id"] == oid), "x")
        return {"id": oid, "name": name, "account_id": acc}

    def rename(self, oid, name):
        self.renamed.append((oid, name))


def test_audit_and_bulk_rename(home):
    reg = Registry(ClientConfigs(home))
    m = Meta()
    n.save(home, "cd", "adset", n.infer(NAMES)["template"])
    a = n.audit(reg, "cd", "adset", client_obj=m)
    by = {p["id"]: p for p in a["problems"]}
    assert "dice dos meses distintos" in by["100"]["issues"]
    assert any("repetido" in i for i in by["101"]["issues"])
    assert "no sigue la convención" in by["104"]["issues"]
    items = [{"id": p["id"], "new_name": p["proposed"]} for p in a["problems"] if p["proposed"]]
    dry = n.rename(reg, "cd", "adset", items, meta=m)
    assert dry["mode"] == "dry_run" and not m.renamed and dry["items"][0]["before"] != dry["items"][0]["after"]
    with pytest.raises(GuardrailError):
        n.rename(reg, "cd", "adset", items, execute=True, meta=m)
    out = n.rename(reg, "cd", "adset", items, execute=True, confirm=True, reason="orden de nombres", meta=m)
    assert out["renamed"] == len(m.renamed) > 0
    with pytest.raises(GuardrailError):
        n.rename(reg, "cd", "ad", [{"id": "777", "new_name": "x"}], meta=m)
    log = (home / "changelog.csv") if (home / "changelog.csv").exists() else None
    assert log is None or "rename" in log.read_text(encoding="utf-8")
