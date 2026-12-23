"""
Draw the two charts in the README. Standard library only.

    python scripts/make_readme_charts.py

Every square is one test and every tick is one SQL statement. The numbers come
from the tables in docs/CASE_STUDY.md, so change them there and here together.
"""
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "docs" / "images"
FONT = "Inter,-apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif"
THEMES = {
    "light": dict(stage="#f1f1f0", card="#ffffff", ink="#17181a", mute="#8b8d91", line="#e4e4e3", ok="#2f6fed", bad="#f0532d", off="#dcdddf"),
    "dark": dict(stage="#161b22", card="#1f252d", ink="#f0f3f6", mute="#8d96a0", line="#343b44", ok="#5b8dff", bad="#ff6a45", off="#38404a"),
}

# commit, what it did, passed, failed
COMMITS = [
    ("f8fea12", "first version", 1, 43),
    ("987ad2e", "tests can run", 41, 3),
    ("bc3ab4e", "75 more tests", 56, 63),
    ("59a23ca", "fixes", 119, 0),
    ("47fa2b2", "migrations", 121, 0),
    ("809ce63", "second pass", 142, 0),
]
# list request, statements before, statements after
QUERIES = [("contacts", 18, 6), ("accounts", 17, 5), ("opportunities", 17, 5), ("leads", 8, 5)]

CELL, PITCH, WIDE = 9, 11, 8  # square size, square plus gap, squares per row


def text(x, y, s, size, fill, weight=400, anchor="start", extra=""):
    return f'<text x="{x}" y="{y}" font-size="{size}" fill="{fill}" font-weight="{weight}" text-anchor="{anchor}"{extra}>{s}</text>'


def card(t, w, h, pad, body, title):
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" role="img" font-family="{FONT}">'
        f"<title>{title}</title>"
        f'<rect width="{w}" height="{h}" rx="28" fill="{t["stage"]}"/>'
        f'<rect x="{pad}" y="{pad}" width="{w - 2 * pad}" height="{h - 2 * pad}" rx="20" fill="{t["card"]}"/>'
        f"{''.join(body)}</svg>\n"
    )


def stack(x, base, count, up, fill):
    """`count` squares in rows of WIDE, growing away from the baseline."""
    out = []
    for i in range(count):
        row, col = divmod(i, WIDE)
        y = base - 6 - CELL - row * PITCH if up else base + 7 + row * PITCH
        out.append(f'<rect x="{x + col * PITCH}" y="{y}" width="{CELL}" height="{CELL}" rx="2" fill="{fill}"/>')
    return "".join(out)


def tests_chart(t, w=880, h=552, pad=24):
    left, right, base = pad + 36, w - pad - 36, 346
    step = (right - left - (WIDE * PITCH - (PITCH - CELL))) / (len(COMMITS) - 1)
    p = [text(left, 74, "Tests passing", 16, t["ink"], 500),
         text(left, 118, "142", 42, t["ink"], 600, extra=' letter-spacing="-1"'),
         text(left + 74, 118, "of 142", 16, t["mute"]),
         f'<line x1="{left}" x2="{right}" y1="{base}" y2="{base}" stroke="{t["line"]}"/>']
    for i, (sha, what, ok, bad) in enumerate(COMMITS):
        x = round(left + i * step, 1)
        top = base - 6 - -(-ok // WIDE) * PITCH
        p.append(stack(x, base, ok, True, t["ok"]) + stack(x, base, bad, False, t["bad"]))
        p.append(text(x, top - 7, ok, 13, t["ok"], 600))
        if bad:
            p.append(text(x, base + 7 + -(-bad // WIDE) * PITCH + 13, f"{bad} failing", 13, t["bad"], 600))
        p.append(text(x, 488, what, 13, t["ink"], 500))
        p.append(text(x, 506, sha, 12, t["mute"], extra=' font-family="ui-monospace,SFMono-Regular,Consolas,monospace"'))
    return card(t, w, h, pad, p, "Tests passing and failing at each commit, from 1 of 44 to 142 of 142")


def queries_chart(t, w=880, h=290, pad=24):
    left, right = pad + 36, w - pad - 36
    x0, pitch = left + 124, 30
    p = [text(left, 74, "SQL statements to list one page", 16, t["ink"], 500)]
    for i, (name, before, after) in enumerate(QUERIES):
        y = 100 + i * 38
        p.append(text(left, y + 17, name, 14, t["ink"]))
        for k in range(before):
            p.append(f'<rect x="{x0 + k * pitch}" y="{y}" width="{pitch - 4}" height="24" rx="4" fill="{t["ok"] if k < after else t["off"]}"/>')
        p.append(text(right, y + 17, f'<tspan fill="{t["mute"]}" font-weight="400">{before} to</tspan> {after}', 15, t["ink"], 600, "end"))
    return card(t, w, h, pad, p, "SQL statements per list request: contacts 18 to 6, accounts 17 to 5, opportunities 17 to 5, leads 8 to 5")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    for name, theme in THEMES.items():
        (OUT / f"tests-{name}.svg").write_text(tests_chart(theme), encoding="utf-8", newline="\n")
        (OUT / f"queries-{name}.svg").write_text(queries_chart(theme), encoding="utf-8", newline="\n")
    print("wrote", *sorted(p.name for p in OUT.glob("*.svg")))
