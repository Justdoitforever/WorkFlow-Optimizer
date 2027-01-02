"""Back-test the forecast: what the workbench would have forecast on a past date, against what was then
reported (erw.services.backtest). Reads SEC EDGAR only: company facts, and for an industry with store figures
(retail) the annual reports and releases filed by the date. Creates no run and changes nothing in the
database.

    uv run python scripts/backtest.py PGR XOM MSFT --as-of 2022-12-31 --as-of 2023-12-31

Writes a Markdown report and the full results as JSON to data/backtests/ (or --out) and prints the
summary. A company EDGAR cannot be read for is listed as not read; nothing is scored for it.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def main(argv: list[str] | None = None, client: object = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("tickers", nargs="+", help="tickers or CIKs of SEC filers")
    parser.add_argument(
        "--as-of", action="append", required=True, help="cut-off date YYYY-MM-DD (repeatable)"
    )
    parser.add_argument("--out", default="", help="folder for the report (default data/backtests)")
    parser.add_argument(
        "--track-record",
        action="store_true",
        help="also save the result as the method's track record (src/erw/engine/track_record.json), which "
        "the Stage 4 reasonableness panel shows beside the cases",
    )
    args = parser.parse_args(argv)

    from erw.config import settings
    from erw.ingest.sec import default_client
    from erw.services import backtest as bt
    from erw.services import store_history

    sec = client or default_client()
    results: list[dict] = []
    unread: list[dict[str, str]] = []
    failed: list[dict[str, str]] = []
    for ticker in args.tickers:
        try:
            match = sec.resolve(ticker)  # type: ignore[attr-defined]
            if match is None:
                unread.append({"ticker": ticker, "why": "no SEC filer matches it"})
                continue
            facts = sec.companyfacts(match.cik)  # type: ignore[attr-defined]
        except Exception as exc:  # noqa: BLE001 - named in the report; nothing is scored for the company
            unread.append({"ticker": ticker, "why": f"{type(exc).__name__}: {exc}"[:200]})
            continue
        try:
            sub = sec.submissions(match.cik)  # type: ignore[attr-defined]
            sic = f"{sub.get('sic') or ''} {sub.get('sicDescription') or ''}".strip()
        except Exception:  # noqa: BLE001 - the industry is then "not known": the general build, said so
            sic = ""

        def stores(view: dict, module: str, day: str, name: str = str(match.name)) -> dict:
            return store_history.payload(sec, view, module, name, day)  # type: ignore[arg-type]

        for day in args.as_of:
            try:
                r = bt.run(
                    facts,
                    day,
                    sic=sic,
                    name=match.name,
                    ticker=str(match.ticker or ticker).upper(),
                    store_reader=stores,
                )
            except Exception as exc:  # noqa: BLE001 - one company's failure is reported, the rest still run
                failed.append(
                    {"ticker": f"{ticker} as of {day}", "why": f"{type(exc).__name__}: {exc}"[:200]}
                )
                continue
            results.append(r)
            n = len(r["scored"])
            print(
                f"{ticker} as of {day}: " + (f"{n} year(s) scored, build {r.get('build')}" if n else r["why"])
            )

    text = bt.report(results, unread, failed)
    folder = Path(args.out) if args.out else Path(settings().cache_dir).parent / "backtests"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    (folder / f"backtest-{stamp}.md").write_text(text, encoding="utf-8")
    (folder / f"backtest-{stamp}.json").write_text(
        json.dumps({"results": results, "unread": unread, "failed": failed}, indent=1, default=str),
        encoding="utf-8",
    )
    if args.track_record and results:
        from erw.engine import track_record

        record = track_record.build(results, datetime.now().strftime("%Y-%m-%d"))
        track_record.PATH.write_text(json.dumps(record, indent=1) + "\n", encoding="utf-8")
        print(f"Track record saved: {track_record.PATH} ({record['forecasts']} forecasts)")
    print()
    print(text.split("## By revenue build")[0])
    print(f"Report: {folder / f'backtest-{stamp}.md'}")
    return 0 if results else 1


if __name__ == "__main__":
    raise SystemExit(main())
