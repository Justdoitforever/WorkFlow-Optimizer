"""Write docs/templates/terminal_export_template.xlsx (run after changing erw.ingest.terminal_export)."""

from pathlib import Path

from erw.ingest.terminal_export import make_template

out = Path(__file__).resolve().parents[1] / "docs" / "templates" / "terminal_export_template.xlsx"
out.parent.mkdir(parents=True, exist_ok=True)
out.write_bytes(make_template())
print(f"Wrote {out}")
