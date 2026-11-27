"""Stage 2 agent: ESG and governance facts from the company's SEC filings (free, SEC EDGAR only).

Runs after Stage 2's main agent and proposes ``esg_items[]``, one fact each, labelled E, S or G and
marked material for the company's industry or not, with the passage it came from:

* the latest proxy statement (DEF 14A): the board, its leadership and committees, pay mix, the measures
  pay is tied to, the CEO pay ratio, the 5% holders, insiders' ownership, the voting structure and
  related person transactions;
* the 8-K Item 5.07 reporting the annual meeting's votes: the say-on-pay result;
* the latest 10-K: headcount and turnover, the auditor and its tenure, cybersecurity oversight (Item 1C),
  legal proceedings and the passages on each ESG topic material to the industry;
* SEC companyfacts (XBRL, ECD taxonomy): the pay-versus-performance table.

Which topics are material comes from the industry library (``esg_material`` of each module matched to
the company, by segment when Stage 2 has the fit, else by SIC code; the generic module otherwise).
Governance is material everywhere. An E or S topic the 10-K discusses but the library does not hold
material for the industry is left out, and the agent's notes say so and why; the analyst can add it.

A document that cannot be read gives no facts, and the notes name it and the error. Nothing is guessed.
"""

from __future__ import annotations

from typing import Any

from erw.agents.base import AgentContext, register_extra
from erw.agents.stage2_research import evidence
from erw.domain.models import ClaimType, Proposal, StageId
from erw.domain.stages.stage2_business import EsgItem, SourceRef
from erw.ingest import industry_library as lib
from erw.services import esg_governance as eg

VOTE_8K_TRIES = 3


class Doc:
    def __init__(self, form: str, filed: str, url: str, accession: str, text: str = "") -> None:
        self.form, self.filed, self.url, self.accession, self.text = form, filed, url, accession, text

    @property
    def label(self) -> str:
        return f"{self.form} filed {self.filed}"


class EsgAgent:
    agent_id = "stage2-esg"
    stage = StageId.BUSINESS
    item_keys = {"esg_items": ("topic", "name")}  # see erw.services.agent_runs.item_key

    def __init__(self, client: Any = None) -> None:
        self.client = client

    def propose(self, ctx: AgentContext) -> list[Proposal]:
        notes: list[str] = []
        props = self.run(ctx.input.effective().get("brief", {}), ctx.current_payload or {}, notes)
        ctx.notes.extend(notes)
        return props

    # ------------------------------------------------------------------ the run
    def run(self, brief: dict[str, Any], payload: dict[str, Any], notes: list[str]) -> list[Proposal]:
        from erw.agents.stage2_sources import filing_text
        from erw.ingest.sec import SecError, filing_url, pad_cik
        from erw.services.report_draft.text import names_of

        company = brief.get("company") or {}
        query = str(company.get("cik") or company.get("ticker") or "").strip()
        if not query:
            notes.append(
                "ESG and governance: no ticker or CIK in the brief to look the company up on SEC EDGAR."
            )
            return []
        client = self.client
        try:
            if client is None:
                from erw.ingest.sec import default_client

                client = default_client()
            match = client.resolve(query)
            if match is None:
                raise SecError(f"no EDGAR company matches {query!r}")
            sub = client.submissions(match.cik)
        except Exception as exc:  # noqa: BLE001 - reported, nothing proposed from EDGAR
            notes.append(
                f"ESG and governance: could not reach SEC EDGAR ({type(exc).__name__}: {exc}); no proxy, "
                "8-K or 10-K facts were read."
            )
            return []
        cik = pad_cik(sub.get("cik") or match.cik)
        name = str(company.get("name") or sub.get("name") or query)
        ticker = str(company.get("ticker") or "").upper()
        short = next(
            (n for n in reversed(names_of(name, ticker)) if not n.isupper() or len(n) > 5), name or ticker
        )
        recent = (sub.get("filings") or {}).get("recent") or {}
        forms = list(recent.get("form") or [])

        def col(key: str, i: int) -> str:
            vals = recent.get(key) or []
            return str(vals[i]) if i < len(vals) and vals[i] is not None else ""

        def doc(i: int) -> Doc:
            acc = col("accessionNumber", i)
            return Doc(forms[i], col("filingDate", i), filing_url(cik, acc, col("primaryDocument", i)), acc)

        def read(d: Doc, what: str) -> bool:
            try:
                d.text = filing_text(client, d.url, f"doc_{d.accession}")
                return bool(d.text.strip())
            except Exception as exc:  # noqa: BLE001 - reported, never guessed around
                notes.append(
                    f"ESG and governance: could not read the {what} ({d.label}: {type(exc).__name__}: {exc})."
                )
                return False

        mods = eg.industry_modules(payload, str(sub.get("sic") or ""))
        material = eg.material_topics(mods)
        industry = " and ".join(m.label for m in mods) or "this industry"
        have = {
            (str(i.get("topic")), str(i.get("name")))
            for i in payload.get("esg_items") or []
            if isinstance(i, dict)
        }
        items: list[tuple[EsgItem, ClaimType]] = []

        def add(f: eg.Finding, src: SourceRef) -> None:
            topic_meta = lib.esg_topics().get(f.topic) or {}
            is_mat = bool(eg.is_material(f.topic, material, lib.esg_topics()))
            why = (
                material.get(f.topic)
                or material.get(f.topic.split("_turnover")[0])
                or (
                    "Governance: the board, pay and ownership are material for every company"
                    if f.pillar == eg.G and f.topic not in lib.esg_topics()
                    else ""
                )
            )
            item = EsgItem(
                name=f.name,
                pillar=f.pillar,
                topic=f.topic,
                topic_label=str(topic_meta.get("label") or f.name),
                detail=f.text,
                material=is_mat,
                why=why or f"Not among the material ESG topics for {industry} in the industry library",
                value=f.value,
                extra=f.extra,
                sources=[src],
            )
            items.append((item, ClaimType.REPORTED_FACT))

        names = names_of(name, ticker)
        # proxy statement
        proxy_i = next((i for i, f in enumerate(forms) if f == "DEF 14A"), None)
        proxy = doc(proxy_i) if proxy_i is not None else None
        if proxy is None:
            notes.append(
                "ESG and governance: SEC EDGAR lists no proxy statement (DEF 14A) in the recent filings."
            )
        elif read(proxy, "proxy statement"):
            label = f"proxy statement ({proxy.label})"
            r = eg.proxy(proxy.text, names, label)
            for f in r.findings:
                add(f, self._src(proxy, name, "Proxy statement", f))
            if r.not_found:
                notes.append(
                    "ESG and governance, not found in the proxy text: " + "; ".join(r.not_found) + "."
                )
        # say on pay: the 8-K Item 5.07 after the proxy (the meeting it called), else the latest one before
        votes = [i for i, f in enumerate(forms) if f == "8-K" and "5.07" in col("items", i)]
        after = sorted(
            (i for i in votes if proxy and col("filingDate", i) >= proxy.filed),
            key=lambda i: col("filingDate", i),
        )
        before = [i for i in votes if i not in after]
        found_vote = False
        for i in (after + before)[:VOTE_8K_TRIES]:
            d = doc(i)
            if not read(d, "8-K with the annual meeting's vote results"):
                break
            vote = eg.vote_8k(d.text)
            if vote:
                add(vote, self._src(d, name, "8-K Item 5.07 (vote results)", vote))
                found_vote = True
                break
        if not votes:
            notes.append(
                "ESG and governance: SEC EDGAR lists no 8-K with Item "
                "5.07 (vote results) in the recent filings."
            )
        elif not found_vote:
            notes.append(
                "ESG and governance: the say-on-pay result was not found in the 8-K vote results read."
            )
        # 10-K
        tenk_i = next((i for i, f in enumerate(forms) if f in ("10-K", "10-K405")), None)
        if tenk_i is None:
            notes.append("ESG and governance: SEC EDGAR lists no 10-K in the recent filings.")
        else:
            d = doc(tenk_i)
            if read(d, "10-K"):
                from erw.services.report_draft.sources import tenk_parts

                topics = {k: v for k, v in lib.esg_topics().items()}
                r = eg.tenk(d.text, tenk_parts(d.text), short, d.label, topics)
                left: list[str] = []
                seen_topics = set()
                for f in r.findings:
                    if eg.is_material(f.topic, material, topics) is None:
                        left.append(str(topics[f.topic].get("label") or f.topic))
                        continue
                    seen_topics.add(f.topic)
                    add(f, self._src(d, name, "10-K", f))
                if left:
                    notes.append(
                        "ESG and governance, left out: the 10-K discusses "
                        + ", ".join(left)
                        + f", but the industry library does not hold these material for {industry}. "
                        "Add one by hand if it matters for this company."
                    )
                missing = [
                    str((topics.get(t) or {}).get("label") or t) for t in material if t not in seen_topics
                ]
                if missing:
                    notes.append(
                        f"ESG and governance, material for {industry} but not found in the 10-K text: "
                        + ", ".join(missing)
                        + ". Add the company's sustainability report as a document if you have it."
                    )
                if r.not_found:
                    notes.append(
                        "ESG and governance, not found in the 10-K text: " + "; ".join(r.not_found) + "."
                    )
        # XBRL pay versus performance
        try:
            facts = client.companyfacts(cik)
        except Exception as exc:  # noqa: BLE001 - reported, nothing proposed from XBRL
            notes.append(
                f"ESG and governance: could not read SEC companyfacts (XBRL) for pay versus performance "
                f"({type(exc).__name__}: {exc})."
            )
            facts = None
        if facts is not None:
            found, meta = eg.pay_vs_performance(facts)
            if not found:
                notes.append(
                    "ESG and governance: the company tags no pay-versus-performance table (XBRL ECD)."
                )
            for f in found:
                src = SourceRef(
                    source_type="xbrl",
                    title=(
                        f"{name} proxy statement filed {meta.get('filed', '')}, pay versus performance (XBRL)"
                    ),
                    url=filing_url(cik, str(meta.get("accn") or "")) if meta.get("accn") else "",
                    ref=str(meta.get("accn") or ""),
                    locator=f"Pay versus performance table ({f.extra.get('tag', '')})",
                    published=str(meta.get("filed") or ""),
                    claim_type=ClaimType.REPORTED_FACT,
                )
                add(f, src)
        out = []
        for item, claim in items:
            if (item.topic, item.name) in have:
                continue
            out.append(
                Proposal(
                    agent_id=self.agent_id,
                    target_path="esg_items[]",
                    proposed_value=item.model_dump(mode="json"),
                    rationale=(
                        f"{eg.PILLARS.get(item.pillar, item.pillar)} · "
                        + ("material" if item.material else "not material")
                        + f": {item.why}."
                    ),
                    evidence=[evidence(s) for s in item.sources],
                    claim_type=claim,
                    confidence=0.85,
                )
            )
        return out

    @staticmethod
    def _src(d: Doc, company: str, where: str, f: eg.Finding) -> SourceRef:
        return SourceRef(
            source_type=d.form,
            title=f"{company} {d.label}".strip(),
            url=d.url,
            ref=d.accession,
            locator=f"{where} > {f.name}",
            quote=f.quote[:500],
            published=d.filed,
            claim_type=ClaimType.REPORTED_FACT,
        )


register_extra(EsgAgent())
