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
            # "<key>_growth" means "growth of <key>", so a measure's own key must not end that way
            assert not x["key"].endswith("_growth"), x["key"]
            # every wording the module lists (and its label) must find its own measure, symbols included
            tpl = kt.template_by_id(m.id)
            for w in [*x["wordings"], x.get("label") or ""]:
                if not w:
                    continue
                got = tpl.match(w) if tpl else None
                assert got is not None, f"{m.id}: {w!r} matches nothing"
                assert got.key == x["key"], f"{m.id}: {w!r} is read as {got.key}, not {x['key']}"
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
    # an insurer: the same industry for the Stage 2 pack, the reader's template and the filter
    assert packs.pack_for_sic("6331").pack_id == "insurance"
    assert kt.template_for_sic("6331").id == "insurance"  # type: ignore[union-attr]
    # a module with a pack but no measures yet (pharma): a pack, no template, still its industry
    assert packs.pack_for_sic("2834").pack_id == "pharma_biotech" and kt.template_for_sic("2834") is None
    assert kv.industry_of({"industry_sic": "2834 PHARMACEUTICAL PREPARATIONS"}) == "pharma_biotech"
    assert kv.industry_of({"industry_sic": "6331 FIRE, MARINE & CASUALTY INSURANCE"}) == "insurance"
    # computer services / information retrieval: internet to both readers (were software to one)
    for code in ("7370", "7375"):
        assert packs.pack_for_sic(code).pack_id == "internet_platforms"
        assert kt.template_for_sic(code).id == "internet_platforms"  # type: ignore[union-attr]
    # a bank holding company gets its industry in Stage 2 too
    assert packs.pack_for_sic("6712").pack_id == "banks"
    assert packs.pack_for_sic("5311").pack_id == "retail"
    # the longest prefix wins: restaurants (5812) inside retail's "58", health plans apart from insurers
    assert packs.pack_for_sic("5812").pack_id == "restaurants"
    assert packs.pack_for_sic("6324").pack_id == "managed_care"
    # a code nobody covers
    assert lib.module_for_sic("1040") is None and packs.pack_for_sic("1040").pack_id == "generic"
    assert kt.template_for_sic("1040") is None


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
            "id": "gold_mining",
            "label": "Gold mining",
            "sic": ["1040"],
            "measures": [
                {
                    "key": "kpi.ore_grade",
                    "label": "Ore grade",
                    "wordings": ["ore grade", "average ore grade"],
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
        assert lib.module_for_sic("1040").id == "gold_mining"  # type: ignore[union-attr]
        tpl = kt.template_for_sic("1040")
        assert tpl is not None and tpl.match("Average ore grade").key == "kpi.ore_grade"  # type: ignore[union-attr]
        fam = kv.family_of("kpi.ore_grade")
        assert fam is not None and fam.industries == ("gold_mining",)
        assert not kv.applies("kpi.ore_grade", "banks", brokers=2).applies
        assert kv.applies("kpi.ore_grade", "gold_mining", brokers=1).applies
    finally:
        monkeypatch.undo()
        for c in caches:
            c.cache_clear()
    assert lib.module_for_sic("1040") is None


def test_a_key_shared_by_modules_has_one_unit_and_kind():
    """Modules can share a measure (comparable sales for retail and restaurants). When modules are
    combined the first one's definition is used, so a different unit would change values."""
    seen: dict[str, tuple[str, str, str]] = {}
    for m in MODULES:
        for x in m.measures:
            first = seen.setdefault(x["key"], (x["unit"], x["kind"], m.id))
            assert (x["unit"], x["kind"]) == first[:2], f"{x['key']}: {m.id} differs from {first[2]}"
            assert x.get("label"), x["key"]  # its own label, not the first module's
