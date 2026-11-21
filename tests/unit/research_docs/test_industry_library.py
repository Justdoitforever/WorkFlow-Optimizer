"""The industry library: one data file behind the Stage 2 packs, the document reader's templates and the
KPI vocabulary, so a SIC code means the same industry to all of them."""

from __future__ import annotations

import json
import re

import pytest

from erw.agents import stage2_packs as packs
from erw.ingest import industry_library as lib
from erw.ingest import kpi_templates as kt
from erw.ingest import kpi_vocab as kv

MODULES = lib.modules()
PREFIXES = [(p, m) for m in MODULES for p in m.sic]


def test_the_file_is_well_formed():
    ids = [m.id for m in MODULES]
    assert len(ids) == len(set(ids)) and lib.GENERIC_ID in ids
    assert all(re.fullmatch(r"\d{2,4}", p) for p, _ in PREFIXES)
    owners: dict[str, str] = {}
    for p, m in PREFIXES:  # a SIC prefix belongs to one module
        assert owners.setdefault(p, m.id) == m.id, f"{p} is in {owners[p]} and {m.id}"
    for m in MODULES:
        for x in m.measures:
            assert x["key"].startswith(("kpi.", "fin.", "seg.")), x["key"]
            assert x["unit"] in kt.UNITS and x["kind"] in kt.KINDS, x["key"]
            assert x.get("wordings"), x["key"]
        if m.pack is not None:
            assert m.pack["name"] and isinstance(m.pack["kpis"], list)
    known = set(ids) | {kv.ANY}
    for f in lib.families():
        assert f["key"].startswith(("kpi.", "fin.")) and re.compile(f["pattern"])
        assert set(f["industries"]) <= known, f"{f['key']}: {f['industries']}"


@pytest.mark.parametrize(("prefix", "module"), PREFIXES, ids=[f"{p}-{m.id}" for p, m in PREFIXES])
def test_a_sic_code_is_one_industry_for_every_reader(prefix, module):
    code = prefix.ljust(4, "1")  # a 4-digit code under the prefix
    if lib.module_for_sic(code) is not module:
        pytest.skip("a longer prefix of another module covers this sample code")
    pack = packs.pack_for_sic(code)
    assert pack.pack_id == (module.id if module.pack else "generic")
    tpl = kt.template_for_sic(code)
    assert (tpl.id if tpl else None) == (module.id if module.measures else None)
    # the industry the document filter uses: the module, whichever part of it exists
    assert kv.industry_of({"industry_sic": f"{code} SOMETHING"}) == module.id
    assert kv.STAGE2_INDUSTRY_NAMES[module.id] == module.label


def test_cases_the_separate_lists_got_wrong():
    # an insurer: measures but no Stage 2 pack yet -> general pack, yet still "insurance" to the filter
    assert packs.pack_for_sic("6331").pack_id == "generic"
    assert kt.template_for_sic("6331").id == "insurance"  # type: ignore[union-attr]
    assert kv.industry_of({"industry_sic": "6331 FIRE, MARINE & CASUALTY INSURANCE"}) == "insurance"
    # computer services / information retrieval: internet to both readers (were software to one)
    for code in ("7370", "7375"):
        assert packs.pack_for_sic(code).pack_id == "internet_platforms"
        assert kt.template_for_sic(code).id == "internet_platforms"  # type: ignore[union-attr]
    # a bank holding company and a restaurant now get their industry in Stage 2 too
    assert packs.pack_for_sic("6712").pack_id == "banks"
    assert packs.pack_for_sic("5812").pack_id == "retail"
    # a code nobody covers
    assert lib.module_for_sic("4512") is None and packs.pack_for_sic("4512").pack_id == "generic"
    assert kt.template_for_sic("4512") is None


def test_packs_and_templates_come_from_the_library():
    with_pack = [m.id for m in MODULES if m.pack is not None and m.id != lib.GENERIC_ID]
    assert [p.pack_id for p in packs.PACKS] == with_pack
    assert [t.id for t in kt.templates()] == [m.id for m in MODULES if m.measures]
    software = packs.pack_by_id("software_saas")
    assert software.sic_prefixes == lib.module_by_id("software_saas").sic  # type: ignore[union-attr]
    assert {k.name for k in software.kpis} >= {"ARR growth", "RPO"}
    assert packs.GENERIC.pack_id == "generic" and packs.pack_by_id("no_such_pack") is packs.GENERIC
    assert [f.key for f in kv.FAMILIES] == [f["key"] for f in lib.families()]


def test_adding_an_industry_is_a_data_change(tmp_path, monkeypatch):
    data = json.loads(lib.DATA.read_text(encoding="utf-8"))
    data["modules"].insert(
        0,
        {
            "id": "airlines",
            "label": "Airlines",
            "sic": ["4512"],
            "measures": [
                {
                    "key": "kpi.load_factor",
                    "label": "Load factor",
                    "wordings": ["load factor", "passenger load factor"],
                    "unit": "pct",
                    "kind": "rate",
                }
            ],
            "pack": None,
        },
    )
    path = tmp_path / "industry_library.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    caches = (lib._raw, lib.modules, kt.templates, kt._compiled, kv.all_families)
    monkeypatch.setattr(lib, "DATA", path)
    for c in caches:
        c.cache_clear()
    try:
        assert lib.module_for_sic("4512").id == "airlines"  # type: ignore[union-attr]
        tpl = kt.template_for_sic("4512")
        assert tpl is not None and tpl.match("Passenger load factor").key == "kpi.load_factor"  # type: ignore[union-attr]
        fam = kv.family_of("kpi.load_factor")
        assert fam is not None and fam.industries == ("airlines",)
        assert not kv.applies("kpi.load_factor", "banks", brokers=2).applies
        assert kv.applies("kpi.load_factor", "airlines", brokers=1).applies
    finally:
        monkeypatch.undo()
        for c in caches:
            c.cache_clear()
    assert lib.module_for_sic("4512") is None
