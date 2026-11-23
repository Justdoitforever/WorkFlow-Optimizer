"""Call-detail view for one earnings call's FinBERT summary (``TranscriptSentiment.summary()``).

Used by the sentiment readers (Stages 2 and 3) and the Coverage company page, so a call reads the same
everywhere: headline tiles, the positive / neutral / negative mix, tone by section and by speaker, and
the most negative and positive sentences with the words that drove each score highlighted and a plain
"why" line. Works on older saved summaries too (fields they lack are left out).

Colours: diverging pair from the dataviz reference palette (blue = positive, red = negative, gray =
neutral); every coloured mark also carries its value or label in text.
"""

from __future__ import annotations

import re
from typing import Any

import dash_bootstrap_components as dbc
from dash import html


def fmt_tone(t: float | None) -> str:
    if t is None:
        return "n/a"
    return f"{0.0 if abs(t) < 0.005 else t:+.2f}"  # never "-0.00"


def lean(t: float) -> str:
    if t >= 0.15:
        return "Positive"
    if t <= -0.15:
        return "Negative"
    return "Neutral"


def tile(label: str, value: str, note: str = "", tone: float | None = None) -> html.Div:
    css = ""
    if tone is not None and abs(tone) >= 0.005:
        css = " erw-text-positive" if tone > 0 else " erw-text-negative"
    return html.Div(
        [
            html.Div(label, className="erw-tile-label"),
            html.Div(value, className="erw-tile-value" + css),
            html.Div(note, className="erw-tile-note"),
        ],
        className="erw-tile",
    )


def mix(shares: dict[str, float]) -> html.Div:
    parts = [
        ("positive", shares.get("positive", 0.0), "Positive"),
        ("neutral", shares.get("neutral", 0.0), "Neutral"),
        ("negative", shares.get("negative", 0.0), "Negative"),
    ]
    return html.Div(
        [
            html.Div(
                [
                    html.Div(
                        f"{share:.0%}" if share >= 0.08 else "",
                        className=f"erw-mix-part erw-tone-{key}",
                        style={"flexGrow": share},
                        title=f"{label}: {share:.0%} of sentences",
                    )
                    for key, share, label in parts
                    if share > 0
                ],
                className="erw-mix",
            ),
            html.Div(
                [
                    html.Span([html.Span(className=f"erw-swatch erw-tone-{key}"), f"{label} {share:.0%}"])
                    for key, share, label in parts
                ],
                className="erw-legend",
            ),
        ]
    )


def tone_rows(groups: list[dict[str, Any]], scale: float) -> html.Div:
    """Bars about zero, one per group dict ({name|speaker, role, sentences, tone, shares?})."""
    rows = []
    for g in groups:
        tone = float(g.get("tone") or 0.0)
        name = g.get("name") or g.get("speaker") or ""
        width = min(abs(tone) / scale, 1.0) * 50
        side = "erw-tone-positive" if tone >= 0 else "erw-tone-negative"
        style = {"width": f"{width}%", "left": "50%"} if tone >= 0 else {"width": f"{width}%", "right": "50%"}
        shares = g.get("shares") or {}
        tip = f"{name}: tone {fmt_tone(tone)} over {g.get('sentences', '?')} sentences"
        if shares:
            tip += (
                f" ({shares.get('positive', 0):.0%} positive, {shares.get('neutral', 0):.0%} neutral, "
                f"{shares.get('negative', 0):.0%} negative)"
            )
        rows.append(
            html.Div(
                [
                    html.Div(
                        [
                            html.Div(name, className="erw-tone-name"),
                            html.Div(g.get("role", ""), className="erw-tone-role"),
                        ],
                        className="erw-tone-label",
                    ),
                    html.Div(
                        [
                            html.Div(className="erw-tone-axis"),
                            html.Div(className=f"erw-tone-bar {side}", style=style),
                        ],
                        className="erw-tone-track",
                    ),
                    html.Div(
                        [fmt_tone(tone), html.Span(f" · {g.get('sentences', '')}", className="erw-muted")],
                        className="erw-tone-value",
                    ),
                ],
                className="erw-tone-row",
                title=tip,
            )
        )
    return html.Div(rows, className="erw-tone-chart")


def highlight(text: str, drivers: list[dict[str, Any]]) -> list[Any]:
    """The sentence with each driver word marked (colour by direction, impact in the tooltip)."""
    impacts = {d["word"]: float(d.get("impact", 0)) for d in drivers if d.get("word")}
    if not impacts:
        return [text]
    pattern = re.compile(
        r"(?<![\w])(" + "|".join(re.escape(w) for w in sorted(impacts, key=len, reverse=True)) + r")(?![\w])"
    )
    out: list[Any] = []
    last = 0
    for m in pattern.finditer(text):
        out.append(text[last : m.start()])
        v = impacts[m.group(1)]
        out.append(
            html.Mark(
                m.group(1),
                className="erw-hl-pos" if v > 0 else "erw-hl-neg",
                title=f"Pushes the score {'up' if v > 0 else 'down'} by {abs(v):.2f}",
            )
        )
        last = m.end()
    out.append(text[last:])
    return out


def quotes(title: str, items: list[dict[str, Any]]) -> html.Div:
    if not items:
        body: Any = html.Div("None found.", className="erw-muted")
    else:
        lis = []
        for q in items:
            tone = q.get("tone")
            label = q.get("label") or ("negative" if (tone or 0) < 0 else "positive")
            meta = q.get("speaker", "")
            if q.get("location") and meta == q.get("section"):
                meta = ""  # written text has no speaker: the location already names the document
            if q.get("role"):
                meta += f", {q['role']}"
            if meta and q.get("group") in ("Management", "Analysts"):
                meta += f" ({q['group'].lower()})"
            if q.get("location"):  # where in the document (erw.nlp.call_analysis)
                meta = f"{meta} · {q['location']}" if meta else q["location"]
            elif q.get("section"):
                meta += f" · {'Q&A' if q['section'] == 'qa' else 'Prepared remarks'}"
            why = q.get("why")
            lis.append(
                html.Li(
                    [
                        html.Span(
                            fmt_tone(tone) if tone is not None else "",
                            className=f"erw-quote-tone erw-text-{label}",
                        ),
                        html.Div(
                            [
                                html.Div(["“", *highlight(q.get("text", ""), q.get("drivers") or []), "”"]),
                                html.Div(why, className="erw-why") if why else None,
                                html.Small(meta, className="erw-muted"),
                            ]
                        ),
                    ]
                )
            )
        body = html.Ul(lis, className="erw-quotes")
    return html.Div([html.Div(title, className="erw-label"), body])


def _sections(summary: dict[str, Any]) -> list[dict[str, Any]]:
    if summary.get("sections"):
        groups = list(summary["sections"])
    else:  # older summaries: name -> tone only
        groups = [
            {"name": k, "tone": v, "sentences": ""} for k, v in (summary.get("by_section") or {}).items()
        ]
    outlook = summary.get("outlook")
    if outlook:
        groups.append(outlook)
    elif summary.get("outlook_tone") is not None:
        groups.append({"name": "Outlook language", "tone": summary["outlook_tone"], "sentences": ""})
    return groups


def _topics(summary: dict[str, Any]) -> list[Any]:
    """Tone by topic and by who spoke, for summaries that carry them (erw.nlp.call_analysis)."""
    topics = [
        {**t, "role": t.get("origin", "")} for t in summary.get("by_topic") or [] if isinstance(t, dict)
    ]
    groups = list(summary.get("by_group") or [])
    if not topics and len(groups) < 2:
        return []
    scale = max([abs(float(g.get("tone") or 0)) for g in [*topics, *groups]] + [0.25])
    cols = []
    if topics:
        cols.append(
            dbc.Col(
                [
                    html.Div(
                        "Tone by topic (the run's drivers, KPIs and industry template)", className="erw-label"
                    ),
                    tone_rows(topics, scale),
                ],
                lg=7,
            )
        )
    if len(groups) >= 2:
        cols.append(
            dbc.Col(
                [html.Div("Management vs analysts", className="erw-label"), tone_rows(groups, scale)], lg=5
            )
        )
    return [dbc.Row(cols, className="g-4 mt-1")]


def detail(
    summary: dict[str, Any], previous: dict[str, Any] | None = None, extra: list[Any] | None = None
) -> html.Div:
    """Everything about one call. ``previous`` adds a "vs previous call" tile."""
    sections = _sections(summary)
    speakers = list(summary.get("by_speaker") or [])
    scale = max([abs(float(g.get("tone") or 0)) for g in [*sections, *speakers]] + [0.25])
    by_section = summary.get("by_section") or {}
    qa_gap = (
        by_section["Q&A"] - by_section["Prepared remarks"]
        if {"Q&A", "Prepared remarks"} <= by_section.keys()
        else None
    )
    tone = float(summary.get("tone") or 0.0)
    tiles = [
        tile("Net tone", fmt_tone(tone), f"{lean(tone)} · scale −1 to +1"),
        tile("Q&A minus prepared", fmt_tone(qa_gap), "Below zero: Q&A cooler than the script", qa_gap),
        tile(
            "Outlook language",
            fmt_tone(summary.get("outlook_tone")),
            "Guidance-type sentences"
            if summary.get("outlook_tone") is not None
            else "No guidance terms found",
        ),
    ]
    if previous is not None:
        change = tone - float(previous.get("tone") or 0.0)
        tiles.append(
            tile("vs previous call", fmt_tone(change), previous.get("source") or "earlier call", change)
        )
    tiles.append(tile("Sentences scored", f"{summary.get('sentences', 0):,}", summary.get("model", "")))
    return html.Div(
        [
            html.Div(tiles, className="erw-tiles"),
            html.Div("Sentence mix", className="erw-label mt-3"),
            mix(summary.get("shares") or {}),
            dbc.Row(
                [
                    dbc.Col(
                        [html.Div("Tone by section", className="erw-label"), tone_rows(sections, scale)], lg=6
                    ),
                    dbc.Col(
                        [
                            html.Div("Tone by speaker (sentences)", className="erw-label"),
                            tone_rows(speakers, scale),
                        ],
                        lg=6,
                    ),
                ],
                className="g-4 mt-1",
            ),
            *_topics(summary),
            dbc.Row(
                [
                    dbc.Col(
                        quotes("Most negative sentences, and why", summary.get("most_negative") or []), lg=6
                    ),
                    dbc.Col(
                        quotes("Most positive sentences, and why", summary.get("most_positive") or []), lg=6
                    ),
                ],
                className="g-4 mt-1",
            ),
            html.Small(
                "Highlighted words moved FinBERT's score most (integrated gradients): red pushed it "
                "negative, blue positive. This explains the model's reading of the wording, not the "
                "business itself.",
                className="erw-hint d-block mt-2",
            ),
            *(extra or []),
        ]
    )
