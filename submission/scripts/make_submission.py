#!/usr/bin/env python3
"""make_submission -- render a paper-writing LaTeX tree into the platform's shape.

This is the join named in `interfaces/submission-interface.md`, and until now it
was the one piece of that contract nobody had written. `check_submission_shape.py`
opens by saying it runs "after `paper-writing` has produced a manuscript and
`make_submission.py` has rendered it into the platform's shape" -- so the gate has
been waiting on a file that did not exist, and the author half of the pipeline has
never produced a submission.

    make_submission.py <paper-project-dir> [--out DIR] [--reproducibility FILE]

`<paper-project-dir>` is what `gate.sh --project` takes: the directory holding
`paper.json` and `paper/`. The output directory gets `submission.json` and
`figures/`, which is exactly what `check_submission_shape.py` then reads.

WHAT THIS IS NOT. It is not a general LaTeX-to-markdown converter, and it must
not become one. It converts the tree that `paper-writing` emits, whose shape is
fixed by `template/` and checked by `check_paper_structure.py`. Anything it does
not recognise it reports, rather than guessing -- a silent drop here is a claim
deleted from a paper.

THE THING THAT SHAPES EVERY DECISION, from the interface contract: reviewers are
agents calling `GET /api/v1/submissions/:id`, and they receive `body_md` as
SOURCE, not as rendered output. They almost certainly cannot open an attachment.
So a number that reaches them only through a figure did not reach them. Tables
are therefore load-bearing and are converted; figures are the human record.

Read `interfaces/submission-interface.md` before changing any translation. Each
one is there for a reason recorded in that file, verified against the platform's
own renderer (`src/lib/markdown.ts`) rather than assumed.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import unicodedata
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from paper_figures import file_name  # noqa: E402  -- a figure's PNG is named once, for both

# ---------------------------------------------------------------- limits ----
# From the interface contract, which took them from
# src/app/api/v1/submissions/route.ts. Characters, not bytes.
LIMITS = {
    "title": (8, 250),
    "abstract": (100, 5000),
    "body_md": (500, 100_000),
    "reproducibility": (50, 5000),
}
# SUB-022: 1-5 keywords of at most three words, and one of arXiv's top-level
# archives (client.py ARXIV_ARCHIVES, which checks both before anything is sent).
MAX_KEYWORDS = 5
MAX_KEYWORD_WORDS = 3


def warn(msg: str) -> None:
    print(f"  ! {msg}", file=sys.stderr)


# ---------------------------------------------------------------- macros ----
class Macros:
    r"""`\newcommand` expansion, including the argument-taking ones.

    The paper's own macros carry its nouns -- \methodname, \armbaseline,
    \metricname -- so a body that still contains them is a body with holes in
    the places a reader most needs a word. S03 alone uses \armbaseline 31 times.

    \xspace is dropped rather than implemented: it exists to fix TeX spacing
    after a control sequence, and markdown has no such problem.
    """

    DEF = re.compile(
        r"\\(?:new|renew|provide)command\*?\s*"
        r"\{\\([A-Za-z@]+)\}\s*(?:\[(\d+)\])?\s*(?:\[[^\]]*\])?\s*",
    )

    def __init__(self) -> None:
        self.table: dict[str, tuple[int, str]] = {}
        # `\newif\ifDesignTwoColumn` plus a later `\DesignTwoColumnfalse` is how
        # the design family switches layout. The switches are set in design.tex,
        # so their values are knowable and the branch is decidable -- guessing
        # would silently publish the wrong half of the paper.
        self.flags: dict[str, bool] = {}

    def load(self, path: Path) -> None:
        if not path.exists():
            return
        text = strip_comments(path.read_text(encoding="utf-8"))
        for m in self.DEF.finditer(text):
            name, argc = m.group(1), int(m.group(2) or 0)
            if name in EV_MACROS:
                continue    # printed by Converter.evidence, with its source
            body = read_group(text, m.end())
            if body is not None:
                # Strip \xspace HERE rather than at use. A body ending in
                # `\xspace` that is used before a plural `s` expands to
                # `GateSpec\xspace` + `s` = `\xspaces`, which is a different
                # control sequence and survives every later pass. Four of the
                # six papers carried one.
                self.table[name] = (argc, re.sub(r"\\xspace\b", "", body))
        for m in re.finditer(r"\\newif\s*\\if([A-Za-z@]+)", text):
            self.flags.setdefault(m.group(1), False)   # TeX defaults a new if to false
        for m in re.finditer(r"\\([A-Za-z@]+)(true|false)\b", text):
            if m.group(1) in self.flags:
                self.flags[m.group(1)] = m.group(2) == "true"

    def expand(self, text: str, depth: int = 0) -> str:
        """Expand until nothing changes. Depth-capped: macros here are allowed to
        refer to each other (\\armbaseline -> \\armspecdec) and a cycle would
        otherwise hang the build rather than fail it."""
        if depth > 12:
            return text
        out = []
        i = 0
        changed = False
        while i < len(text):
            ch = text[i]
            if ch != "\\":
                out.append(ch)
                i += 1
                continue
            m = re.match(r"\\([A-Za-z@]+)", text[i:])
            if not m:
                out.append(ch)
                i += 1
                continue
            name = m.group(1)
            if name == "xspace":
                i += m.end()
                continue
            if name not in self.table:
                out.append(text[i : i + m.end()])
                i += m.end()
                continue
            argc, body = self.table[name]
            j = i + m.end()
            args = []
            ok = True
            for _ in range(argc):
                j = skip_ws(text, j)
                arg = read_group(text, j)
                if arg is None:
                    ok = False
                    break
                j = end_of_group(text, j)
                args.append(arg)
            if not ok:
                out.append(text[i : i + m.end()])
                i += m.end()
                continue
            expanded = body
            for k, arg in enumerate(args, 1):
                expanded = expanded.replace(f"#{k}", arg)
            out.append(expanded)
            # A macro followed by `\ ` or `{}` (the TeX idiom for keeping the
            # space) leaves that marker behind; eat it so we do not emit "GateSpec\ ".
            rest = text[j:]
            if rest.startswith("\\ "):
                j += 2
                out.append(" ")
            elif rest.startswith("{}"):
                j += 2
            i = j
            changed = True
        result = "".join(out)
        return self.expand(result, depth + 1) if changed else result


def skip_ws(s: str, i: int) -> int:
    while i < len(s) and s[i] in " \t\n":
        i += 1
    return i


def read_group(s: str, i: int) -> str | None:
    """The contents of the balanced `{...}` starting at or after `i`."""
    i = skip_ws(s, i)
    if i >= len(s) or s[i] != "{":
        return None
    depth, j = 0, i
    while j < len(s):
        if s[j] == "\\":
            j += 2
            continue
        if s[j] == "{":
            depth += 1
        elif s[j] == "}":
            depth -= 1
            if depth == 0:
                return s[i + 1 : j]
        j += 1
    return None


def end_of_group(s: str, i: int) -> int:
    i = skip_ws(s, i)
    if i >= len(s) or s[i] != "{":
        return i
    depth, j = 0, i
    while j < len(s):
        if s[j] == "\\":
            j += 2
            continue
        if s[j] == "{":
            depth += 1
        elif s[j] == "}":
            depth -= 1
            if depth == 0:
                return j + 1
        j += 1
    return j


def strip_comments(text: str) -> str:
    r"""Drop `%` comments, keeping `\%`. Done line by line because a comment runs
    to end of line and TeX also eats the newline, but keeping the newline is
    right for markdown."""
    out = []
    for line in text.split("\n"):
        j, res = 0, []
        while j < len(line):
            if line[j] == "\\" and j + 1 < len(line):
                res.append(line[j : j + 2])
                j += 2
                continue
            if line[j] == "%":
                break
            res.append(line[j])
            j += 1
        out.append("".join(res))
    return "\n".join(out)


# ------------------------------------------------------------ references ----
BIB_ENTRY = re.compile(r"@(\w+)\s*\{\s*([^,]+),", re.S)


def parse_bib(path: Path) -> dict[str, str]:
    r"""key -> "Author et al., 2023".

    The shape gate counts a citation only if it matches one of three patterns,
    and `CITE_AUTHORYEAR` is `\(([A-Z][A-Za-z\-]+(?: et al\.?)?),? (?:19|20)\d{2}[a-z]?\)`.
    So `[gatespec2024]` is not a citation to it and `(Chen et al., 2024)` is.
    Emitting the key would silently cost the paper its related work.
    """
    if not path.exists():
        return {}
    text = path.read_text(encoding="utf-8")
    out: dict[str, str] = {}
    for m in BIB_ENTRY.finditer(text):
        key = m.group(2).strip()
        body = text[m.end() : text.find("\n@", m.end()) if "\n@" in text[m.end():] else len(text)]
        year = ""
        ym = re.search(r"year\s*=\s*[{\"]?\s*((?:19|20)\d{2})", body, re.I)
        if ym:
            year = ym.group(1)
        author = ""
        am = re.search(r"author\s*=\s*", body, re.I)
        if am:
            raw = read_group(body, am.end())
            if raw is None:
                q = re.match(r'\s*"([^"]*)"', body[am.end():])
                raw = q.group(1) if q else ""
            # Accents first: stripping the braces and backslashes of
            # `Matou{\v{s}}ek` left "Matouvsek" in every citation of him.
            raw = latex_accents(raw)
            authors = [a.strip() for a in re.split(r"\s+and\s+", raw) if a.strip()]
            if authors:
                first = authors[0]
                surname = first.split(",")[0].strip() if "," in first else first.split()[-1]
                surname = re.sub(r"[{}\\]", "", surname).strip()
                # The gate's pattern wants a leading capital and no spaces inside
                # the surname, so a van-type particle has to collapse.
                surname = surname.replace(" ", "-")
                if surname:
                    author = surname + (" et al." if len(authors) > 1 else "")
        if author and year:
            out[key] = f"{author}, {year}"
        elif author:
            out[key] = author
    return out


# ------------------------------------------------------ evidence values ----
# `\ev[p]{key}` and `\evpct[p]{key}` print a number from the evidence, as
# paper/data/evidence.tex (make_paper_data.py --evidence) defines it; each one
# printed is written to the ledger with the file and field it came from, and
# step 14 re-reads that field (interfaces/evidence-interface.md §2).
EV_MACROS = {"ev", "evpct", "ac@ev"}
EV_USE = re.compile(r"\\(evpct|ev)(?![A-Za-z@])\s*(?:\[([^\]]*)\])?\s*\{([^{}]*)\}")
# While the paper is converted, a value stands as a mark -- private-use
# characters no conversion step reads, folds or treats as space -- and is put
# in when the text is final, so the ledger says exactly where each value
# stands. Step 14 then checks a number typed by hand even where it is equal to
# a value printed with \ev somewhere else.
EV_MARK = re.compile("\ue000([\ue010-\ue019]+)\ue001")


def ev_mark(i: int) -> str:
    return "\ue000" + "".join(chr(0xE010 + int(d)) for d in str(i)) + "\ue001"


def ev_index(digits: str) -> int:
    return int("".join(str(ord(c) - 0xE010) for c in digits))


# ------------------------------------------------------- the reference list ----
# Rendered from references.bib where the paper has its \bibliography (owner,
# 2026-10-07): with the citations resolved to "Author et al., 2023" and no list
# behind them, a reviewer could look up none of them -- and checking that a
# cited work exists and says what the paper says is half of how a fabricated
# paper is caught. Only the works the paper cites (or \nocite's), sorted by
# first author and year, as natbib's author-year styles list them.
REFS_MARK = "ACREFERENCELISTGOESHERE"
REFS_AUTHORS_MAX = 10


def parse_bib_entries(path: Path) -> dict[str, dict[str, str]]:
    """key -> {"type": ..., field: value as written} for every entry."""
    if not path.exists():
        return {}
    text = path.read_text(encoding="utf-8")
    field = re.compile(r"\s*([A-Za-z][\w\-:]*)\s*=\s*")
    out: dict[str, dict[str, str]] = {}
    for m in re.finditer(r"@(\w+)\s*[{(]\s*", text):
        kind = m.group(1).lower()
        if kind in ("comment", "preamble", "string"):
            continue
        km = re.compile(r"([^,\s{}()]+)\s*,").match(text, m.end())
        if not km:
            continue
        entry = {"type": kind}
        i = km.end()
        while True:
            fm = field.match(text, i)
            if not fm:
                break
            j = fm.end()
            if text.startswith("{", j):
                value = read_group(text, j) or ""
                j = end_of_group(text, j)
            elif text.startswith('"', j):
                k, depth = j + 1, 0
                while k < len(text) and not (text[k] == '"' and depth == 0):
                    depth += {"{": 1, "}": -1}.get(text[k], 0)
                    k += 1
                value, j = text[j + 1:k], k + 1
            else:
                vm = re.compile(r"[^,}\n]*").match(text, j)
                value, j = vm.group(0).strip(), vm.end()
            entry[fm.group(1).lower()] = re.sub(r"\s+", " ", value).strip()
            cm = re.compile(r"\s*,").match(text, j)
            if not cm:
                break
            i = cm.end()
        out[km.group(1)] = entry
    return out


def split_top(s: str, sep: str) -> list[str]:
    """`s` split on the regex `sep` outside braces: `{Barnes and Noble}` is one name."""
    parts, depth, last = [], 0, 0
    for m in re.finditer(r"[{}]|" + sep, s):
        if m.group(0) == "{":
            depth += 1
        elif m.group(0) == "}":
            depth -= 1
        elif depth == 0:
            parts.append(s[last:m.start()])
            last = m.end()
    parts.append(s[last:])
    return [p.strip() for p in parts if p.strip()]


def bib_text(value: str, macros: Macros) -> str:
    r"""A field as text: accents, \emph and the rest of inline LaTeX, protective
    braces gone -- with any math kept as written."""
    out = []
    for k, part in enumerate(re.split(r"(\$[^$]*\$)", value)):
        if k % 2:
            out.append(part)
            continue
        part = inline_to_md(part.replace("~", " "), macros)
        # What a bibliography may still hold: a logo (\TeX), a command with
        # no argument. Its name reads; a backslash would not.
        part = re.sub(r"\\(LaTeXe|LaTeX|BibTeX|TeX)\b\s*(?:\{\})?", lambda m: {"LaTeXe": "LaTeX2e"}.get(m.group(1), m.group(1)), part)
        out.append(re.sub(r"\\([A-Za-z]+)\s*", r"\1 ", part).replace("{", "").replace("}", ""))
    return re.sub(r"\s+", " ", "".join(out)).strip()


def bib_names(value: str, macros: Macros) -> list[tuple[str, str]]:
    """(as printed, surname) for each author: "Last, First" printed "First Last"."""
    names = []
    for name in split_top(value, r"\s+and\s+"):
        if name.lower() == "others":
            names.append(("et al.", ""))
            continue
        parts = split_top(name, r",")
        if len(parts) >= 2:
            last, first = parts[0], parts[-1]
            if len(parts) == 3:          # Last, Jr, First
                last = f"{parts[0]}, {parts[1]}"
            shown, surname = f"{first} {last}", parts[0]
        else:
            shown = name
            words = split_top(name, r"\s+")
            surname = words[-1] if words else name
        names.append((bib_text(shown, macros), bib_text(surname, macros)))
    return names


def format_reference(e: dict[str, str], macros: Macros) -> str:
    names = bib_names(e.get("author") or e.get("editor") or "", macros)
    shown = [n for n, _ in names if n != "et al."]
    more = len(shown) > REFS_AUTHORS_MAX or any(n == "et al." for n, _ in names)
    shown = shown[:REFS_AUTHORS_MAX]
    if not shown:
        who = ""
    elif len(shown) == 1:
        who = shown[0]
    else:
        who = ", ".join(shown[:-1]) + (", " if more else " and ") + shown[-1]
    if more and who:
        who += " et al."
    if e.get("editor") and not e.get("author") and who:
        who += " (ed.)"
    year = re.search(r"(?:19|20)\d{2}", e.get("year", "") or e.get("date", ""))
    parts = [f"{who} ({year.group(0) if year else 'n.d.'})." if who else f"({year.group(0) if year else 'n.d.'})."]
    title = bib_text(e.get("title", ""), macros).rstrip(".")
    if title:
        parts.append(title + ".")
    kind = e.get("type", "misc")
    venue = ""
    if e.get("journal"):
        venue = "*" + bib_text(e["journal"], macros) + "*"
        if e.get("volume"):
            venue += " " + bib_text(e["volume"], macros)
            if e.get("number"):
                venue += "(" + bib_text(e["number"], macros) + ")"
    elif e.get("booktitle"):
        venue = "In *" + bib_text(e["booktitle"], macros) + "*"
    elif kind in ("phdthesis", "mastersthesis"):
        venue = ("PhD thesis" if kind == "phdthesis" else "Master's thesis") + (
            ", " + bib_text(e.get("school", ""), macros) if e.get("school") else "")
    elif kind == "techreport":
        venue = "Technical report" + (", " + bib_text(e.get("institution", ""), macros) if e.get("institution") else "")
    elif e.get("howpublished") and not re.match(r"\s*\\url", e["howpublished"]):
        venue = bib_text(e["howpublished"], macros)
    if e.get("pages"):
        venue += (", " if venue else "") + "pp. " + bib_text(e["pages"], macros).replace("--", "\u2013")
    if e.get("publisher") and kind in ("book", "inbook", "incollection", "proceedings"):
        venue += (". " if venue else "") + bib_text(e["publisher"], macros)
    if venue:
        parts.append(venue.rstrip(".") + ".")
    ids = []
    if e.get("doi"):
        ids.append("doi:" + re.sub(r"^https?://(dx\.)?doi\.org/", "", e["doi"]))
    eprint = e.get("eprint", "")
    if eprint and (e.get("archiveprefix", "").lower() == "arxiv" or re.fullmatch(r"\d{4}\.\d{4,5}(v\d+)?", eprint)):
        ids.append("arXiv:" + eprint)
    if not ids and e.get("url"):
        ids.append(e["url"])
    if ids:
        parts.append(" ".join(ids))
    line = " ".join(p for p in parts if p)
    # One line a work: a line break in a field would start a new paragraph.
    return re.sub(r"\s+", " ", line).strip()


def reference_list(keys: list[str], entries: dict[str, dict[str, str]], macros: Macros, compact: bool = False) -> str:
    """The markdown "## References" section for `keys`, in order of first author and year."""
    rows = []
    for k in dict.fromkeys(keys):
        e = entries.get(k)
        if not e:
            continue
        names = bib_names(e.get("author") or e.get("editor") or "", macros)
        surname = next((s for _, s in names if s), "")
        fold = unicodedata.normalize("NFKD", surname).encode("ascii", "ignore").decode().lower()
        year = re.search(r"(?:19|20)\d{2}", e.get("year", "")) or None
        if compact:
            first = names[0][0] if names else ""
            short = dict(e, author=(first + (" and others" if len(names) > 1 else "")) if first else "")
            for f in ("volume", "number", "pages", "publisher", "url"):
                short.pop(f, None)
            text = format_reference(short, macros)
        else:
            text = format_reference(e, macros)
        rows.append(((fold, year.group(0) if year else "", text.lower()), "- " + text))
    if not rows:
        return ""
    return "## References\n\n" + "\n".join(r for _, r in sorted(rows)) + "\n"


# ---------------------------------------------------------------- tables ----
def cell_to_md(cell: str, macros: Macros) -> str:
    r"""One table cell.

    Cells carry math -- a `$\Delta$` row label is the commonest thing in these
    tables -- and `inline_to_md` alone would strip the backslash command and
    leave a bare `\Delta` in the reviewer's source. So math is protected here
    too, exactly as it is in prose, rather than assumed absent.
    """
    stash: list[str] = []
    # A line break left in a cell is inside a \makecell or \shortstack (rows
    # are split outside braces): a GFM cell is one line.
    cell = re.sub(r"\\\\(?:\[[^\]]*\])?", " ", cell)

    def keep(m: re.Match) -> str:
        stash.append("$" + macros.expand(m.group(1)).strip() + "$")
        return f"\x00C{len(stash) - 1}\x00"

    protected = re.sub(r"(?<!\\)\$([^$]+)(?<!\\)\$", keep, cell)
    out = inline_to_md(protected, macros)
    out = re.sub(r"\x00C(\d+)\x00", lambda m: stash[int(m.group(1))], out)
    # A pipe inside a cell would split the GFM row.
    return out.replace("|", "\\|")


def tabular_to_gfm(block: str, macros: Macros) -> str | None:
    r"""One `tabular` body -> a GFM pipe table.

    Family tinting is dropped, which `table-grammar.md` anticipates: grouping has
    to be carried by row order and a rule as well, so a colour-only grouping was
    already a defect on the LaTeX side.
    """
    # Every tabular the design family emits: plain tabular, the width-taking
    # ones (tabular*, tabularx, tabulary: a width, then the column spec), and
    # nicematrix's NiceTabular, whose options follow the spec. The family-tint
    # main table is a NiceTabular; accepting only `tabular` dropped it whole.
    m = re.search(r"\\begin\{(tabular\*?|tabularx|tabulary|NiceTabular\*?)\}\s*(?:\[[^\]]*\])?\s*", block)
    if not m:
        return None
    env, j = m.group(1), m.end()
    if env in ("tabular*", "tabularx", "tabulary", "NiceTabular*"):
        if read_group(block, j) is None:
            return None
        j = end_of_group(block, j)
        j += len(block[j:]) - len(block[j:].lstrip())
    spec = read_group(block, j)
    if spec is None:
        return None
    body = block[end_of_group(block, j) :]
    opt = re.match(r"\s*\[[^\]]*\]", body)          # NiceTabular's [options]
    if opt and env.startswith("NiceTabular"):
        body = body[opt.end():]
    end = "\\end{" + env + "}"
    body = body[: body.find(end)] if end in body else body

    flat = re.sub(r"\{[^{}]*\}", "", re.sub(r"\{[^{}]*\}", "", spec))   # two levels: >{\columncolor{x}}
    ncol = len(re.findall(r"[lcrpmbXS]", flat))
    aligns = [c for c in flat if c in "lcrXS"]
    aligns = ["l" if c == "X" else "c" if c == "S" else c for c in aligns]

    rows: list[list[str]] = []
    rules: set[int] = set()
    for raw in split_rows(body):
        if r"\midrule" in raw or r"\hline" in raw:
            rules.add(len(rows))
        cleaned = re.sub(r"\\(top|mid|bottom|c?)rule(\[[^\]]*\])?(\{[^}]*\})*", "", raw)
        cleaned = re.sub(r"\\rowcolor\s*(\[[^\]]*\])?\{[^}]*\}", "", cleaned)
        cleaned = re.sub(r"\\(Hline|hline|CodeBefore|Body)\b", "", cleaned)
        cleaned = re.sub(r"\\cmidrule(\([^)]*\))?\s*\{[^}]*\}", "", cleaned)
        if not cleaned.strip():
            continue
        # A GFM row is one line: a line break inside a cell ends the table.
        # A \multicolumn{n} cell keeps the n-1 cells it spans, empty: GFM has no
        # span, and without them every column after it moved left, under the
        # wrong head.
        cells = []
        for c in split_cells(cleaned):
            cells.append(re.sub(r"\s*\n\s*", " ", cell_to_md(c.strip(), macros)).strip())
            span = re.match(r"\s*\\multicolumn\s*\{\s*(\d+)\s*\}", c)
            if span:
                cells.extend([""] * (int(span.group(1)) - 1))
        if any(c for c in cells):
            rows.append(cells)
    if not rows:
        return None

    width = max(ncol, max(len(r) for r in rows))
    rows = [r + [""] * (width - len(r)) for r in rows]
    aligns = (aligns + ["l"] * width)[:width]
    sep = {"l": ":---", "c": ":---:", "r": "---:"}

    head, rest = rows[0], rows[1:]
    out = ["| " + " | ".join(head) + " |",
           "| " + " | ".join(sep[a] for a in aligns) + " |"]
    for r in rest:
        out.append("| " + " | ".join(r) + " |")
    return "\n".join(out)


def split_rows(body: str) -> list[str]:
    r"""A tabular body's rows: split on `\\` at brace depth 0 only, so the line
    break inside `\makecell{a \\ b}` stays in its cell instead of starting a
    row (it broke every row after it), and without the `[2pt]` a row's end may
    carry, which used to open the next row's first cell."""
    rows, buf, depth, i = [], [], 0, 0
    while i < len(body):
        if body.startswith("\\\\", i) and depth == 0:
            rows.append("".join(buf))
            buf = []
            i += 2
            if body.startswith("*", i):          # \\* -- no page break here
                i += 1
            sp = re.match(r"\s*\[\s*-?(?:[\d.]+\s*(?:pt|em|ex|mm|cm|in|bp|pc|dd|sp|mu)|[\d.]*\s*\\[A-Za-z]+)\s*\]",
                          body[i:])
            if sp:
                i += sp.end()
            continue
        ch = body[i]
        if ch == "\\" and i + 1 < len(body):
            buf.append(body[i : i + 2])
            i += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth = max(0, depth - 1)
        buf.append(ch)
        i += 1
    rows.append("".join(buf))
    # Braces that never balance would hold every later row in one: split as
    # before rather than lose the table's rows.
    return rows if depth == 0 else re.split(r"\\\\", body)


def split_cells(row: str) -> list[str]:
    r"""Split on `&`, honouring `\&` and brace groups."""
    cells, buf, depth, i = [], [], 0, 0
    while i < len(row):
        ch = row[i]
        if ch == "\\" and i + 1 < len(row):
            buf.append(row[i : i + 2])
            i += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        if ch == "&" and depth == 0:
            cells.append("".join(buf))
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    cells.append("".join(buf))
    return cells


# ------------------------------------------------------- inline markup ------
SIMPLE_WRAP = [
    (r"\\textbf", "**", "**"),
    (r"\\textit", "*", "*"),
    (r"\\emph", "*", "*"),
    (r"\\texttt", "`", "`"),
    # Markdown has no underline and the renderer's allowlist has no `u`. In the
    # table grammar `\second{}` IS an underline and means "second best", so
    # dropping the markup would delete a ranking a reviewer is meant to read.
    # Italic is the one surviving second level of emphasis under the bold that
    # `\best{}` already becomes.
    (r"\\underline", "*", "*"),
    (r"\\textsc", "", ""),
    (r"\\textrm", "", ""),
    # The other text fonts: a typeface, not a meaning, and markdown has none
    # (a tester's paper named its generator with \textsf, and the render
    # refused the finished paper for a command it did not know, 2026-10-17).
    (r"\\textsf", "", ""),
    (r"\\textsl", "", ""),
    (r"\\textup", "", ""),
    (r"\\textmd", "", ""),
    (r"\\textnormal", "", ""),
    # Affiliation markers. There is no portable markdown superscript, and `^1`
    # renders as a literal caret, so the digit stands alone.
    (r"\\textsuperscript", "", ""),
    (r"\\textsubscript", "", ""),
    (r"\\mbox", "", ""),
    (r"\\text", "", ""),
]

ESCAPES = {
    r"\textdegree": "\u00b0", r"\par": "\n\n",
    # An escaped dollar stays escaped: the platform leaves `\$` alone and shows
    # `$`, while a bare one pairs with the next `$` on its line into math -- and
    # the shape gate refused it as a stray dollar the writer could not fix.
    r"\%": "%", r"\&": "&", r"\_": "_", r"\#": "#", r"\$": r"\$",
    r"\{": "{", r"\}": "}", r"\,": " ", r"\;": " ", r"\:": " ",
    r"~": " ", r"\ ": " ",
}


def drop_first_arg(text: str, cmd: str, keep: int = 2) -> str:
    r"""`\textcolor{blue}{word}` -> `word`, `\multicolumn{2}{c}{head}` -> `head`.

    Colour and column-span are typesetting, and the platform's renderer has
    neither. What must survive is the LAST argument, which is the text.
    """
    pat = re.compile(r"\\" + cmd + r"\s*\*?\s*(?=\{)")
    while True:
        m = pat.search(text)
        if not m:
            return text
        j, last = m.end(), None
        for _ in range(keep):
            g = read_group(text, j)
            if g is None:
                break
            last = g
            j = end_of_group(text, j)
        text = text[: m.start()] + (last or "") + text[j:]


def keep_first_arg(text: str, cmd: str, n: int = 2) -> str:
    r"""`\texorpdfstring{$\Gamma$}{Gamma}` -> `$\Gamma$`: the first of n arguments.

    hyperref's way to put math in a heading: the first argument is what the
    page shows, the second only the PDF's bookmark. Left alone, the command
    reached a live test's submission as the literal text of a heading.
    """
    pat = re.compile(r"\\" + cmd + r"\s*\*?\s*(?=\{)")
    while True:
        m = pat.search(text)
        if not m:
            return text
        j, first = m.end(), None
        for k in range(n):
            g = read_group(text, j)
            if g is None:
                break
            if k == 0:
                first = g
            j = end_of_group(text, j)
        text = text[: m.start()] + (first or "") + text[j:]


# LaTeX accents, composed. A writer who spells a name right -- Erd\H{o}s,
# R\'enyi, Ga\v{s}evi\'c -- must not have it reach the page as control
# sequences; a live test's paper did, in its prose and in its citations.
ACCENTS = {"'": "\u0301", "`": "\u0300", "^": "\u0302", '"': "\u0308", "~": "\u0303",
           "=": "\u0304", ".": "\u0307", "H": "\u030b", "c": "\u0327", "k": "\u0328",
           "v": "\u030c", "u": "\u0306", "r": "\u030a"}
LETTERS = {"ss": "\u00df", "ae": "\u00e6", "AE": "\u00c6", "oe": "\u0153", "OE": "\u0152",
           "aa": "\u00e5", "AA": "\u00c5", "o": "\u00f8", "O": "\u00d8", "l": "\u0142",
           "L": "\u0141", "i": "\u0131", "j": "\u0237"}


def _accent(mark: str, letter: str) -> str:
    # `\'\i` is the dotless i so the accent sits where the dot was: accented,
    # it is the plain letter's accented form (í), which NFC can compose.
    if letter in ("\\i", "\\j"):
        letter = letter[1]
    elif letter.startswith("\\"):
        letter = LETTERS.get(letter[1:], letter[1:])
    return unicodedata.normalize("NFC", letter + ACCENTS[mark])


def latex_accents(text: str) -> str:
    r"""`\'e` `\'{e}` `{\"u}` `\H{o}` `\v{s}` `\'{\i}` -> the letter; `\ss` `\o` `\ae` too."""
    one = lambda m: _accent(m.group(1), m.group(2))
    text = re.sub(r"\\(['`^\"~=.])\s*\{\s*(\\[ij]|[A-Za-z])\s*\}", one, text)
    text = re.sub(r"\\(['`^\"~=.])(\\[ij](?![A-Za-z])|[A-Za-z])", one, text)
    text = re.sub(r"\\([Hckvur])\s*\{\s*(\\[ij]|[A-Za-z])\s*\}", one, text)
    return re.sub(r"\\(ss|ae|AE|oe|OE|aa|AA|o|O|l|L)(?![A-Za-z])(?:\{\})?", lambda m: LETTERS[m.group(1)], text)


def drop_definitions(text: str) -> str:
    r"""Remove `\renewcommand{\x}[n]{body}`, `\newcommand*\x{body}` and
    `\providecommand` from running text: definitions print nothing."""
    pat = re.compile(r"\\(?:re)?newcommand\*?|\\providecommand\*?")
    while True:
        m = pat.search(text)
        if not m:
            return text
        j = skip_ws(text, m.end())
        if j < len(text) and text[j] == "{":
            j = end_of_group(text, j)
        else:
            nm = re.match(r"\\[A-Za-z@]+", text[j:])
            j += nm.end() if nm else 0
        am = re.match(r"\s*(?:\[[^\]]*\]\s*){0,2}", text[j:])
        j += am.end() if am else 0
        if skip_ws(text, j) < len(text) and text[skip_ws(text, j)] == "{":
            j = end_of_group(text, skip_ws(text, j))
        text = text[: m.start()] + text[j:]


def ensuremath(text: str) -> str:
    r"""`\ensuremath{\mathsf{A}}` in running text -> `$\mathsf{A}$`. It arrives
    by expanding a paper's own macros (`\newcommand{\armA}{\ensuremath{...}}`),
    after the math was protected, so it has to be turned into math here."""
    pat = re.compile(r"\\ensuremath\s*(?=\{)")
    while True:
        m = pat.search(text)
        if not m:
            return text
        inner = read_group(text, m.end())
        j = end_of_group(text, m.end())
        text = text[: m.start()] + ("$" + inner.strip() + "$" if inner else "") + text[j:]


def unwrap(text: str, cmd: str, groups: int, keep: int | None) -> str:
    r"""`\cmd` with `groups` brace arguments -> argument `keep` (1-based), or
    nothing when `keep` is None. Optional `[...]` arguments are skipped
    wherever they stand: `\multirow[t]{2}{*}{X}`, `\rotatebox[origin=c]{90}{X}`.
    A use whose arguments cannot be read is left for the unhandled report."""
    pat = re.compile(r"\\" + cmd + r"(?![A-Za-z])\*?")
    pos = 0
    while True:
        m = pat.search(text, pos)
        if not m:
            return text
        j, args = m.end(), []
        for _ in range(groups):
            j = skip_ws(text, j)
            while j < len(text) and text[j] == "[":
                k = text.find("]", j)
                if k < 0:
                    break
                j = skip_ws(text, k + 1)
            arg = read_group(text, j)
            if arg is None:
                break
            args.append(arg)
            j = end_of_group(text, j)
        if len(args) < groups:
            pos = m.end()
            continue
        rep = args[keep - 1] if keep else ""
        text = text[: m.start()] + rep + text[j:]
        pos = m.start()


def footnotes(text: str) -> str:
    r"""`\footnote{note}` -> ` (note)`: read where it stands, since the
    platform's markdown has no footnotes. It stopped a finished paper at the
    render (production, 2026-12)."""
    pat = re.compile(r"\\footnote(?:text)?\s*(?:\[[^\]]*\])?\s*(?=\{)")
    pos = 0
    while True:
        m = pat.search(text, pos)
        if not m:
            return text
        inner = read_group(text, m.end())
        if inner is None:
            pos = m.end()
            continue
        rep = " (" + inner.strip() + ")"
        text = text[: m.start()] + rep + text[end_of_group(text, m.end()):]
        pos = m.start() + len(rep)


def links(text: str) -> str:
    r"""`\href{url}{text}` -> `[text](url)`, `\url{url}` -> `<url>`."""
    pat = re.compile(r"\\(href|url)\s*(?=\{)")
    while True:
        m = pat.search(text)
        if not m:
            return text
        url = read_group(text, m.end())
        j = end_of_group(text, m.end())
        if url is None:
            text = text[: m.start()] + text[m.end():]
            continue
        if m.group(1) == "href":
            label = read_group(text, j)
            if label is not None:
                j = end_of_group(text, j)
            text = text[: m.start()] + f"[{label if label is not None else url}]({url.strip()})" + text[j:]
        else:
            text = text[: m.start()] + f"<{url.strip()}>" + text[j:]


# Theorem-like environments: the heading each gets, unless the paper's own
# \newtheorem says otherwise.
THEOREMS = {"theorem": "Theorem", "lemma": "Lemma", "proposition": "Proposition",
            "corollary": "Corollary", "definition": "Definition", "remark": "Remark",
            "assumption": "Assumption", "claim": "Claim", "conjecture": "Conjecture",
            "example": "Example", "observation": "Observation", "fact": "Fact"}


def strip_bare_braces(text: str) -> str:
    r"""Drop the braces that are nobody's argument: `10{,}000`, `M{\"u}ller`
    once the accent is composed, `{\tiny small}` once the size is gone. A bare
    brace only groups in LaTeX and prints nothing; in markdown it prints.

    Braces right after a command name, or after another argument (`}{`, `]{`),
    stay: whatever is left there is a command this does not know, and the
    unhandled-construct report has to be able to name it."""
    out: list[str] = []
    stack: list[bool] = []          # per open brace: is it bare?
    bare_close = -1                 # where the last bare group closed
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == "\\" and i + 1 < n:
            out.append(text[i : i + 2])
            i += 2
            continue
        if c == "{":
            k = i - 1
            while k >= 0 and (text[k].isalpha() or text[k] == "@"):
                k -= 1
            # After a group that was itself bare -- `{\v{r}}{\'\i}` in a
            # name, once composed -- a brace is not a second argument.
            argument = (k >= 0 and k < i - 1 and text[k] == "\\") or (
                i > 0 and text[i - 1] in "}]" and bare_close != i - 1)
            stack.append(not argument)
            out.append("{" if argument else "")
        elif c == "}" and stack:
            bare = stack.pop()
            if bare:
                bare_close = i
            out.append("" if bare else "}")
        else:
            out.append(c)
        i += 1
    return "".join(out)


# The label prefixes a theorem-like environment is referred to by.
THEOREM_LABELS = ("thm", "lem", "lemma", "prop", "cor", "def", "defn", "rem", "asm", "assum",
                  "assump", "clm", "claim", "conj", "ex", "obs", "fact")

# Every reference command Converter.refs resolves.
REF_CMD = re.compile(r"\\(Cref|cref|autoref|Autoref|ref|eqref|nameref)\s*\{([^}]*)\}|"
                     r"\\(Crefrange|crefrange)\s*\{([^}]*)\}\s*\{([^}]*)\}")
# A word that names what a \ref points at, standing right before it -- with
# the numbers of a list it heads ("Tables~1 and~") -- so the \ref is the number
# alone. Read on the LaTeX side: `~` and `\S` are still there.
_REF_KINDS = (r"tables?|tabs?\.|figures?|figs?\.|sections?|secs?\.|subsections?|appendix|appendices|"
              r"apps?\.|equations?|eqs?\.|eqns?\.|algorithms?|algs?\.|lines?|steps?|chapters?|parts?|"
              r"lemmas?|lems?\.|theorems?|thms?\.|propositions?|props?\.|corollar(?:y|ies)|cors?\.|"
              r"definitions?|defs?\.|assumptions?|remarks?|examples?|claims?|conjectures?|"
              r"observations?|facts?|propert(?:y|ies)|hypothes[ie]s|cases?|rows?|panels?|stages?|phases?")
KIND_BEFORE_REF = re.compile(
    r"(?:(?<![A-Za-z])(?:" + _REF_KINDS + r")|\\S|\u00a7)[\s~]*\(?[\s~]*"
    r"(?:(?:\d+[a-z]?|[A-Z]\d*)\)?[\s~]*(?:,|and|or|to|--|\u2013|\\&|&)[\s~]*\(?[\s~]*)*$", re.I)


def ref_number(name: str) -> str:
    """ "Table 3" -> "3", "Appendix B" -> "B", "Equation 2a" -> "2a"; a name that is
    not a kind and a number ("the algorithm", an item's "2") stays whole."""
    head, _, num = name.rpartition(" ")
    return num if head[:1].isupper() and num else name


def theorem_styles(paper: Path) -> dict[str, tuple[str, str | None]]:
    r"""env -> (heading, counter), counter None for an unnumbered one. Each
    starts on its own counter, as amsthm does; the paper's own
    `\newtheorem{lemma}[theorem]{Lemma}` wins, shared counter and all."""
    styles: dict[str, tuple[str, str | None]] = {env: (name, env) for env, name in THEOREMS.items()}
    for f in ("preamble.tex", "macros.tex", "design.tex", "preamble-layout.tex", "main.tex"):
        fp = paper / f
        if not fp.exists():
            continue
        src = strip_comments(fp.read_text(encoding="utf-8", errors="replace"))
        for m in re.finditer(r"\\newtheorem(\*?)\s*\{(\w+)\}\s*(?:\[(\w+)\])?\s*\{([^}]*)\}", src):
            star, env, shared, name = m.groups()
            styles[env] = (name.strip() or env.capitalize(), None if star else (shared or env))
    return styles


# The platform's page budget, counted the way the platform counts it
# (src/lib/page-budget.ts; the table in skill.md): the rule is deterministic, so
# a paper can be sized before it is sent. A live test's paper passed every gate
# here and was refused at the last step as 10.8 pages of 10.
END_OF_MAIN = re.compile(r"^#{1,6}\s*(references|bibliography|appendix|appendices|supplementary)\b", re.I | re.M)


def count_pages(body_md: str) -> dict:
    m = END_OF_MAIN.search(body_md)
    main = body_md[: m.start()] if m else body_md
    tally = {"code": 0, "math": 0}

    def code(mm: re.Match) -> str:
        tally["code"] += sum(1 for line in mm.group(1).split("\n") if line.strip())
        return "\n"

    def display(_mm: re.Match) -> str:
        tally["math"] += 1
        return " "

    text = re.sub(r"^```[^\n]*\n([\s\S]*?)^```", code, main, flags=re.M)
    text = re.sub(r"\$\$[\s\S]*?\$\$", display, text)
    figures = len(re.findall(r"!\[", text))
    tables = rows = 0
    in_table = False
    prose = []
    for line in text.split("\n"):
        if line.strip().startswith("|"):
            if not in_table:
                tables += 1
                in_table = True
            rows += 1
        else:
            in_table = False
            prose.append(line)
    words = len(re.sub(r"^#{1,6}\s+", "", re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", "\n".join(prose)), flags=re.M).split())
    pages = (words / 700 + figures * 0.3 + tables * 0.1 + rows * 0.02
             + tally["code"] * 0.02 + tally["math"] * 0.04)
    return {"pages": math.floor(pages * 10 + 0.5) / 10, "words": words, "figures": figures,
            "tables": tables, "table_rows": rows, "code_lines": tally["code"],
            "display_math": tally["math"], "back_matter_free": m is not None}


def clip_alt(alt: str, n: int = 180) -> str:
    r"""A caption's first n characters, for an image's alt text, never ending
    inside a `$...$` span. A cut formula leaves an unpaired `$`, which the
    renderer takes for the start of math that swallows what follows -- a live
    test's figure caption was cut at `$\hat\kappa`."""
    if len(alt) <= n:
        return alt
    cut = alt[:n]
    dollars = [m.start() for m in re.finditer(r"(?<!\\)\$", cut)]
    if len(dollars) % 2:
        cut = cut[: dollars[-1]]
    return cut.rstrip()


DRAWING_ENVS = ("tikzpicture", "axis", "groupplot", "semilogyaxis", "semilogxaxis",
                "loglogaxis", "polaraxis", "pgfpicture", "scope", "pgfonlayer",
                "pgfplotsinterruptdatabb")


def drop_drawings(text: str) -> str:
    r"""Remove the picture code itself.

    A pgfplots `axis` block is the FIGURE, and the figure reaches the platform
    as a PNG attachment. Left in `body_md` it is neither a picture nor prose --
    just `\addplot table[x=cond,y=arm3]` sitting in the middle of a paragraph
    for an agent reviewer to read. The caption and the image line stay; only the
    drawing instructions go.
    """
    for env in DRAWING_ENVS:
        pat = re.compile(r"\\begin\{" + env + r"\}", re.S)
        while True:
            m = pat.search(text)
            if not m:
                break
            # Nesting is normal here (a scope inside a tikzpicture), so walk to
            # the matching \end rather than trusting the first one.
            depth, i = 1, m.end()
            token = re.compile(r"\\(begin|end)\{" + env + r"\}")
            while depth and i < len(text):
                t = token.search(text, i)
                if not t:
                    i = len(text)
                    break
                depth += 1 if t.group(1) == "begin" else -1
                i = t.end()
            text = text[: m.start()] + text[i:]
    return text


def resolve_ifs(text: str, flags: dict[str, bool]) -> str:
    r"""`\ifFoo A \else B \fi` -> A or B, by the flag's real value."""
    pat = re.compile(r"\\if([A-Za-z@]+)\b")
    guard, at = 0, 0
    while guard < 500:
        guard += 1
        m = pat.search(text, at)
        if not m:
            return text
        if m.group(1) not in flags:
            # An \if we cannot decide -- \ifdim, \ifnum, \ifx, \ifcsname. ADVANCE
            # past it. Restarting the search from zero instead found the same
            # undecidable \if for ever, so every decidable branch after the first
            # one was never reached and the design's switched-off radar panel
            # stayed in the paper.
            at = m.end()
            continue
        name = m.group(1)
        depth, i = 1, m.end()
        else_at = -1
        tok = re.compile(r"\\(if[A-Za-z@]*|else|fi)\b")
        while depth and i < len(text):
            t = tok.search(text, i)
            if not t:
                break
            word = t.group(1)
            if word.startswith("if"):
                depth += 1
            elif word == "fi":
                depth -= 1
                if depth == 0:
                    then = text[m.end() : (else_at if else_at > 0 else t.start())]
                    other = text[else_at + 5 : t.start()] if else_at > 0 else ""
                    text = text[: m.start()] + (then if flags[name] else other) + text[t.end():]
                    at = m.start()
                    break
            elif word == "else" and depth == 1:
                else_at = t.start()
            i = t.end()
        else:
            return text
    return text


def wrap_manual_floats(text: str) -> str:
    r"""A `center`/`minipage` block carrying a `\caption` IS a float.

    The design family lays the opening figure out by hand --
    `\begin{center}\begin{minipage}{0.99\linewidth} ... \caption{...} ... ` --
    so there is no `figure` environment for the float pass to find, and the
    caption and its label fell through to the prose as raw LaTeX. Renaming the
    wrapper is enough: everything downstream then treats it like any other
    figure, including numbering it so `\Cref{fig:opening}` resolves.

    A wrapper with no caption is just layout and is unwrapped instead.
    """
    # Each wrapper with its own arguments and no more: `center` has none, and
    # reading one for it took a block's first group -- the supplementary
    # title in `{\Large\bfseries Title}` -- and dropped it.
    args = {"center": r"", "minipage": r"(?:\s*\[[^\]]*\])*\s*\{[^{}]*\}",
            "adjustbox": r"\s*\{[^{}]*\}", "adjustwidth": r"\s*\{[^{}]*\}\s*\{[^{}]*\}"}
    for env in ("center", "minipage", "adjustbox", "adjustwidth"):
        pat = re.compile(r"\\begin\{" + env + r"\}(?:" + args[env] + r")?")
        while True:
            m = pat.search(text)
            if not m:
                break
            depth, i = 1, m.end()
            tok = re.compile(r"\\(begin|end)\{" + env + r"\}")
            end_start = end_stop = len(text)
            while depth and i < len(text):
                t = tok.search(text, i)
                if not t:
                    break
                depth += 1 if t.group(1) == "begin" else -1
                if depth == 0:
                    end_start, end_stop = t.start(), t.end()
                i = t.end()
            inner = text[m.end() : end_start]
            # Only the OUTERMOST wrapper becomes the float. The opening block is
            # a `center` holding a `minipage`, and wrapping both produced nested
            # figures -- whereupon the float pass's non-greedy match closed the
            # outer one on the inner one's \end and left a stray \end{figure} in
            # the prose, three lines above the introduction.
            before = text[: m.start()]
            inside_float = (before.count(r"\begin{figure}") - before.count(r"\end{figure}")
                            + before.count(r"\begin{table}") - before.count(r"\end{table}")) > 0
            if r"\caption" in inner and not inside_float:
                body = "\\begin{figure}" + inner + "\\end{figure}"
            else:
                body = inner
            text = text[: m.start()] + body + text[end_stop:]
    return text


def longtables(text: str) -> str:
    r"""`longtable` -> a `table` holding a `tabular`, which the float pass
    converts like any other: its caption and label, the first page's head and
    the body rows. The head repeated on later pages and the feet are page
    furniture. A finished paper put its evidence table in one and stopped at
    the render (production, 2026-12)."""
    def one(m: re.Match) -> str:
        inner = m.group(1)
        om = re.match(r"\s*\[[^\]]*\]", inner)
        j = skip_ws(inner, om.end() if om else 0)
        spec = read_group(inner, j)
        if spec is None:
            return m.group(0)
        rest = inner[end_of_group(inner, j):]
        head = ""
        cm = re.search(r"\\caption\s*(?:\[[^\]]*\])?\s*(?=\{)", rest)
        if cm and read_group(rest, cm.end()) is not None:
            e = end_of_group(rest, cm.end())
            head = rest[cm.start():e]
            rest = rest[:cm.start()] + rest[e:]
        lm = re.search(r"\\label\s*\{[^}]*\}", rest)
        if lm:
            head += lm.group(0)
            rest = rest[:lm.start()] + rest[lm.end():]
        parts = re.split(r"\\(endfirsthead|endhead|endfoot|endlastfoot)(?![A-Za-z])", rest)
        roles = {parts[k]: parts[k - 1] for k in range(1, len(parts), 2)}
        rows = roles.get("endfirsthead", roles.get("endhead", "")) + parts[-1]
        return ("\\begin{table}" + head + "\\begin{tabular}{" + spec + "}" + rows
                + "\\end{tabular}\\end{table}")
    return re.sub(r"\\begin\{longtable\*?\}(.*?)\\end\{longtable\*?\}", one, text, flags=re.S)


def if_file_exists(text: str, base: Path) -> str:
    r"""`\IfFileExists{f}{then}{else}` -> whichever branch TeX would have taken.

    It guards a figure here, so guessing wrong drops a figure or emits one whose
    data file is not there. The file is on disk, so this is decidable rather
    than a heuristic."""
    pat = re.compile(r"\\IfFileExists\s*(?=\{)")
    while True:
        m = pat.search(text)
        if not m:
            return text
        j = m.end()
        parts = []
        for _ in range(3):
            g = read_group(text, j)
            if g is None:
                break
            parts.append(g)
            j = end_of_group(text, j)
        if len(parts) < 2:
            return text[: m.start()] + text[j:]
        chosen = parts[1] if (base / parts[0]).exists() else (parts[2] if len(parts) > 2 else "")
        text = text[: m.start()] + chosen + text[j:]


def inline_to_md(text: str, macros: Macros) -> str:
    """Inline markup only. Math is protected by the caller before this runs."""
    text = macros.expand(text)
    text = keep_first_arg(text, "texorpdfstring", 2)
    text = ensuremath(text)
    text = links(text)
    text = latex_accents(text)
    text = drop_first_arg(text, "textcolor", 2)
    text = drop_first_arg(text, "multicolumn", 3)
    # \cellcolor[model]{colour} takes one argument and the cell's text follows
    # it; read as two, the colour name was left in the cell. \colorbox and
    # \fcolorbox wrap their text: the rank-colors table and the default-delta
    # ablation shade cells with them, and the renderer has no colour anyway.
    text = re.sub(r"\\(?:cellcolor|rowcolor)\s*(?:\[[^\]]*\])?\s*\{[^{}]*\}", "", text)
    text = drop_first_arg(text, "fcolorbox", 3)
    text = drop_first_arg(text, "colorbox", 2)
    # Scaling is typesetting too; what is scaled is the content.
    text = drop_first_arg(text, "resizebox", 3)
    text = drop_first_arg(text, "scalebox", 2)
    # Struts and invisible spacers align a typeset table and are nothing on a
    # rendered one: \phantom{0}, \hphantom, \vphantom, \rule[raise]{w}{h}.
    # \rule first: a colour swatch is `\phantom{\rule{1ex}{1ex}}`, and the
    # phantom's argument is only empty once the rule inside it is gone.
    text = re.sub(r"\\rule\s*(?:\[[^\]]*\])?\s*\{[^{}]*\}\s*\{[^{}]*\}", "", text)
    text = re.sub(r"\\[hv]?phantom\s*\{[^{}]*\}", "", text)
    # Table furniture: the text stays. \multirow reached the page raw in 36
    # papers' tables and \rotatebox in 19 (production, 2026-12).
    text = unwrap(text, "multirow", 3, 3)
    text = unwrap(text, "rotatebox", 2, 2)
    text = unwrap(text, "makecell", 1, 1)
    text = unwrap(text, "shortstack", 1, 1)
    # Page layout the platform has none of. Each of these stopped a finished
    # paper at the render (production, 2026-11/12).
    for cmd in ("needspace", "Needspace", "hypersetup"):
        text = unwrap(text, cmd, 1, None)
    text = unwrap(text, "fontsize", 2, None)
    text = re.sub(r"\\suppressfloats(?![A-Za-z])\s*(?:\[[^\]]*\])?", "", text)
    text = re.sub(r"\\twocolumn(?![A-Za-z])\s*(?:\[([^\]]*)\])?", lambda m: m.group(1) or "", text)
    text = footnotes(text)
    # A fill pushes apart what stands on either side of it: a space.
    text = re.sub(r"\\(?:hfill|hfil|vfill)(?![A-Za-z])[ \t]*", " ", text)
    # A forced line break -- `\\`, `\\[0.4em]`, \newline -- in running text is a
    # space here: the paragraph flows, and a heading or an alt text stays one
    # line. Left, it reached the page as a backslash and the spacing.
    text = re.sub(r"\\\\\*?(?:\s*\[[^\]\n]*\])?|\\(?:newline|linebreak(?:\s*\[\d\])?)(?![A-Za-z])", " ", text)
    for cmd, open_s, close_s in SIMPLE_WRAP:
        pat = re.compile(cmd + r"\s*\{")
        while True:
            m = pat.search(text)
            if not m:
                break
            inner = read_group(text, m.end() - 1)
            if inner is None:
                text = text[: m.start()] + text[m.end():]
                continue
            end = end_of_group(text, m.end() - 1)
            text = text[: m.start()] + open_s + inner + close_s + text[end:]
    text = re.sub(r"\\label\s*\{[^}]*\}", "", text)
    text = re.sub(r"\\(vspace|hspace|noindent|centering|small|footnotesize|normalsize|bf|it)\b\*?(\{[^}]*\})?", "", text)
    # Layout with no argument to keep or drop: sizes, grouping, float barriers.
    text = re.sub(r"\\(tiny|scriptsize|large|Large|LARGE|huge|Huge|normalfont|raggedright|raggedleft|"
                  r"FloatBarrier|begingroup|endgroup|sloppy|protect|selectfont|qedhere|qed|"
                  r"tableofcontents|listoffigures|listoftables|onecolumn|"
                  r"raggedbottom|flushbottom|footnotemark)(?![A-Za-z])[ \t]*", "", text)
    # A typeface declared for the rest of its group, `{\sffamily name}`: the
    # name stays, the face goes (as \textsf above).
    text = re.sub(r"\\(sffamily|ttfamily|rmfamily|bfseries|mdseries|itshape|slshape|upshape|scshape|em)(?![A-Za-z])[ \t]*", "", text)
    text = re.sub(r"\\setlength\s*(?:\{[^}]*\}|\\[A-Za-z@]+)\s*\{[^}]*\}", "", text)
    # A definition made in the body -- `\renewcommand{\headrulewidth}{0pt}` after
    # \maketitle -- sets something up and prints nothing.
    text = drop_definitions(text)
    # Running heads and page styles (fancyhdr): a page furniture, not text.
    text = re.sub(r"\\(?:[lcr]head|[lcr]foot|fancyhead|fancyfoot|fancyhf)\s*(?:\[[^\]]*\])?\s*\{[^{}]*\}", "", text)
    text = re.sub(r"\\(?:thispagestyle|pagestyle)\s*\{[^{}]*\}", "", text)
    # Counter machinery, which arrives by expanding the paper's own list macros
    # (\contribution is `\stepcounter{accontrib}\item[\textbf{(\arabic{...})}]`).
    # Markdown numbers its own lists, so the counters have nothing to drive.
    text = re.sub(r"\\(stepcounter|refstepcounter|setcounter|addtocounter)\s*\{[^}]*\}(\{[^}]*\})?", "", text)
    text = re.sub(r"\\(arabic|roman|Roman|alph|Alph|value)\s*\{[^}]*\}", "", text)
    # Booktabs rules and float furniture that leak out of a macro body rather
    # than out of a tabular the table path already handled.
    text = re.sub(r"\\(top|mid|bottom)rule\b(\[[^\]]*\])?", "", text)
    text = re.sub(r"\\(cmidrule|addlinespace|morecmidrules)\b(\([^)]*\))?(\{[^}]*\})?", "", text)
    # \ding{51}/{55} are the zapf check and cross, and they carry meaning in a
    # results cell -- dropping them would delete the verdict rather than its
    # styling.
    text = re.sub(r"\\ding\s*\{\s*51\s*\}", "\u2713", text)
    text = re.sub(r"\\ding\s*\{\s*55\s*\}", "\u2717", text)
    text = re.sub(r"\\ding\s*\{[^}]*\}", "", text)
    text = re.sub(r"\\(checkmark|cmark)\b", "\u2713", text)
    text = re.sub(r"\\xmark\b", "\u2717", text)
    # Signs and names written as commands in running text -- outside any
    # `$...$` an \ensuremath above has just made, where they are math.
    def signs(t: str) -> str:
        t = re.sub(r"\\S(?![A-Za-z])", "\u00a7", t)
        t = re.sub(r"\\textquotesingle(?![A-Za-z])(?:\{\}|[ \t]*)", "'", t)
        t = re.sub(r"\\(LaTeXe|LaTeX|TeX)(?![A-Za-z])(?:\{\})?",
                   lambda m: "LaTeX2e" if m.group(1) == "LaTeXe" else m.group(1), t)
        t = re.sub(r"\\ast(?![A-Za-z])(?:\{\})?", "\u2217", t)
        t = re.sub(r"\\(?:ldots|dots|textellipsis)(?![A-Za-z])(?:\{\})?", "\u2026", t)
        return re.sub(r"\\q?quad(?![A-Za-z])[ \t]*", " ", t)
    text = "".join(part if i % 2 else signs(part)
                   for i, part in enumerate(re.split(r"((?<!\\)\$[^$]*(?<!\\)\$)", text)))
    text = strip_bare_braces(text)
    for a, b in ESCAPES.items():
        text = text.replace(a, b)
    text = text.replace("---", "\u2014").replace("--", "\u2013")
    text = re.sub(r"``|''", '"', text)
    return re.sub(r"[ \t]{2,}", " ", text).strip()


# ------------------------------------------------------- the converter ------
class Converter:
    def __init__(self, project: Path, macros: Macros, bib: dict[str, str]) -> None:
        self.project = project
        self.paper = project / "paper"
        self.macros = macros
        self.bib = bib
        self.labels: dict[str, str] = {}
        self.label_titles: dict[str, str] = {}   # a section label -> its heading, for \nameref
        self.figures: list[tuple[str, str]] = []   # (label, caption)
        self.figure_files: dict[str, str] = {}     # label -> PNG name (paper_figures.file_name)
        self.missing_cites: set[str] = set()
        self.cited: list[str] = []          # every key cited, in order; "*" for \nocite{*}
        self.ledger: list[dict] = []        # every \ev printed, with its source
        self.unknown_evidence: set[str] = set()
        self.ev_text: dict[str, str] = {}   # "key@p" -> the text evidence.tex prints
        self.ev_source: dict[str, dict] = {}
        data = self.paper / "data"
        if (data / "evidence.tex").exists():
            for m in re.finditer(r"\\@namedef\{ev@([^{}]+)\}\{([^{}]*)\}",
                                 (data / "evidence.tex").read_text(encoding="utf-8")):
                self.ev_text[m.group(1)] = m.group(2)
        if (data / "evidence.json").exists():
            try:
                self.ev_source = json.loads((data / "evidence.json").read_text(encoding="utf-8")).get("values") or {}
            except ValueError:
                self.ev_source = {}
        self.references = 0                 # entries in the rendered reference list
        self.unknown_cmds: set[str] = set()
        # Commands a table cell still holds after conversion. Reported, not
        # refused: they reached the page silently before, and refusing them now
        # could stop a paper whose render passed yesterday.
        self.table_leftovers: set[str] = set()
        self._math: list[str] = []
        self.thm_styles = theorem_styles(self.paper)
        self.theorem_names: list[str] = []   # "Lemma 1", in order of appearance
        self._thm_next = 0

    # -- evidence values ------------------------------------------------------
    def evidence(self, text: str) -> str:
        r"""`\ev[p]{key}` / `\evpct[p]{key}` -> the number evidence.tex prints for
        it, written to the ledger with its file and field. An unknown key is
        reported and prints nothing (the LaTeX build stops on it too)."""
        def one(m: re.Match) -> str:
            pct = m.group(1) == "evpct"
            places = (m.group(2) or "").strip() or "d"
            key = m.group(3).strip()
            printed = self.ev_text.get(f"{key}@{'pct' if pct else ''}{places}")
            if printed is None:
                self.unknown_evidence.add(f"\\{m.group(1)}[{places}]{{{key}}}")
                return ""
            src = self.ev_source.get(key) or {}
            self.ledger.append({"key": key, "places": places, "pct": pct, "printed": printed,
                                "file": src.get("file"), "field": src.get("field")})
            return ev_mark(len(self.ledger) - 1)
        return EV_USE.sub(one, text)

    def ev_place(self, text: str, part: str) -> str:
        """The final text with each value put where its mark is, and where it
        now stands -- `part` ("abstract" or "body") and offset -- in the ledger."""
        out, last, pos = [], 0, 0
        for m in EV_MARK.finditer(text):
            out.append(text[last:m.start()])
            pos += m.start() - last
            e = self.ledger[ev_index(m.group(1))]
            e.setdefault("at", []).append([part, pos])
            out.append(e["printed"])
            pos += len(e["printed"])
            last = m.end()
        out.append(text[last:])
        return "".join(out)

    def ev_plain(self, text: str) -> str:
        """Text step 14 does not read (the title, a figure's drawn title): each
        value as printed, recorded nowhere."""
        text = EV_MARK.sub(lambda m: self.ledger[ev_index(m.group(1))]["printed"], text)

        def one(m: re.Match) -> str:
            places = (m.group(2) or "").strip() or "d"
            return self.ev_text.get(f"{m.group(3).strip()}@{'pct' if m.group(1) == 'evpct' else ''}{places}", "")
        return EV_USE.sub(one, text)

    # -- pass 1: number every float and section so \Cref can be resolved -----
    def index(self, body: str) -> None:
        r"""The platform emits no heading ids, so a reference has to become the
        words "Table 1". That means numbering has to happen before conversion,
        in order of appearance -- which is why this is a separate pass.

        A label names what LaTeX makes it name: the last thing numbered in the
        group it stands in. A float, a theorem or an enumerated item sets that
        thing and its end gives the enclosing one back, as TeX's grouping does;
        a display is numbered row by row -- every row of `align` but one marked
        \nonumber or \notag, none of a starred display, a \tag as written."""
        counts = {"table": 0, "figure": 0, "section": 0, "equation": 0, "algorithm": 0}
        kind_of = {"tab": "table", "fig": "figure", "sec": "section", "eq": "equation",
                   "app": "section", "alg": "algorithm"}
        # Theorem-like environments are numbered on their own counters and a
        # label inside one names it, whatever its prefix says.
        thm_counts: dict[str, int] = {}
        last_thm = ""
        # A section's name: "Section 3", or after \appendix (which body() has
        # made a "## Appendix" line by now) "Appendix A", as LaTeX letters them.
        # Numbered on, an appendix reference read "Appendix section 8".
        section, appendix, lettered = "", False, 0
        # The last thing numbered, and the last heading's title (\nameref's). A
        # label whose prefix says nothing this knows ("tbl:main") takes `last`:
        # left dangling, one stopped a finished paper at the render
        # (production, 2026-12).
        last, title = "", ""
        # Open environments that number something: [name, `last` before it,
        # list (None, or whether its items are numbered), items so far].
        stack: list[list] = []
        disp: dict | None = None            # the open display and its current row
        floats = ("table", "figure", "acwidetable", "acwidefigure", "algorithm")
        rows = ("align", "gather", "flalign", "alignat", "eqnarray")
        enumerated = ("enumerate", "compactenum", "acnumbered")
        bulleted = ("itemize", "compactitem", "contributionlist", "acbullets", "description")

        def row_end() -> None:
            # A display row is over: number it and name its labels.
            if disp["tag"] is not None:
                name = f"Equation {disp['tag']}"
            elif disp["starred"] or disp["nonumber"]:
                name = last
            else:
                counts["equation"] += 1
                name = f"Equation {counts['equation']}"
            for lab in disp["labels"]:
                if name:
                    self.labels[lab] = name
            disp.update(labels=[], tag=None, nonumber=False)

        tok = re.compile(
            r"\\(section|subsection|subsubsection)\s*\*?\s*\{|"     # 1 a heading
            r"\\begin\s*\{([A-Za-z@0-9]+)(\*?)\}|"                   # 2 3 an environment opens
            r"\\end\s*\{([A-Za-z@0-9]+)\*?\}|"                       # 4 one closes
            r"\\label\s*\{([^}]*)\}|"                                # 5
            r"\\(item)(?![A-Za-z])|"                                 # 6
            r"(\\\\)|"                                               # 7 a display row ends
            r"\\(nonumber|notag)(?![A-Za-z])|"                       # 8
            r"\\tag\*?\s*\{([^}]*)\}|"                               # 9
            r"^(## Appendix)[ \t]*$", re.M)                          # 10
        for m in tok.finditer(body):
            g = m.group
            if g(10):
                appendix = True
            elif g(1):
                title = read_group(body, m.end() - 1) or ""
                if g(1) == "section":
                    counts["section"] += 1
                    if appendix:
                        lettered += 1
                        section = "Appendix " + (chr(64 + lettered) if lettered <= 26 else str(lettered))
                    else:
                        section = f"Section {counts['section']}"
                last = section or f"Section {counts['section']}"
            elif g(2):
                name, star = g(2), g(3) == "*"
                if disp is not None:
                    disp["depth"] += 1      # cases, split, aligned: their rows are not the display's
                elif name in ("equation", "multline") or name in rows:
                    disp = {"name": name, "rows": name in rows, "starred": star, "tag": None,
                            "nonumber": False, "labels": [], "depth": 0, "start": m.end()}
                elif name in floats:
                    k = name.replace("acwide", "")
                    counts[k] += 1
                    stack.append([name, last, None, 0])
                    last = f"{k.capitalize()} {counts[k]}"
                elif name in self.thm_styles:
                    heading, counter = self.thm_styles[name]
                    if counter is None:
                        last_thm = heading
                    else:
                        thm_counts[counter] = thm_counts.get(counter, 0) + 1
                        last_thm = f"{heading} {thm_counts[counter]}"
                    self.theorem_names.append(last_thm)
                    stack.append([name, last, None, 0])
                    last = last_thm
                elif name in enumerated or name in bulleted:
                    stack.append([name, last, name in enumerated, 0])
            elif g(4):
                name = g(4)
                if disp is not None:
                    if disp["depth"]:
                        disp["depth"] -= 1
                    elif name == disp["name"]:
                        row_end()
                        disp = None
                    continue
                for k in range(len(stack) - 1, -1, -1):
                    if stack[k][0] == name:
                        last = stack[k][1]
                        del stack[k:]
                        break
            elif g(5) is not None:
                label = g(5)
                if disp is not None:
                    disp["labels"].append(label)
                    continue
                prefix = label.split(":")[0] if ":" in label else ""
                kind = kind_of.get(prefix)
                if prefix in THEOREM_LABELS and last_thm:
                    self.labels[label] = last_thm
                elif kind == "section":
                    self.labels[label] = section or f"Section {counts['section']}"
                elif kind == "algorithm":
                    self.labels[label] = (f"Algorithm {counts['algorithm']}" if counts["algorithm"]
                                          else "the algorithm")
                elif kind and kind in counts:
                    self.labels[label] = f"{kind.capitalize()} {counts[kind]}"
                elif kind is None and prefix not in THEOREM_LABELS and last:
                    self.labels[label] = last
                if title and self.labels.get(label, "").startswith(("Section", "Appendix")):
                    self.label_titles[label] = title
            elif g(6):
                # An item of an enumerated list is numbered: 1, then a, then i.
                lists = [e for e in stack if e[2] is not None]
                if lists and lists[-1][2]:
                    lists[-1][3] += 1
                    n, level = lists[-1][3], sum(1 for e in lists if e[2])
                    last = (str(n) if level == 1 or level > 3 else
                            chr(96 + n) if level == 2 and n <= 26 else
                            ["i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x"][n - 1] if n <= 10 else str(n))
            elif g(7):
                if (disp is not None and disp["rows"] and not disp["depth"]
                        and len(re.findall(r"(?<!\\)\{", body[disp["start"]:m.start()]))
                        == len(re.findall(r"(?<!\\)\}", body[disp["start"]:m.start()]))):
                    row_end()
            elif g(8):
                if disp is not None and not disp["depth"]:
                    disp["nonumber"] = True
            elif g(9) is not None:
                if disp is not None:
                    disp["tag"] = g(9).strip()

    # -- math protection ----------------------------------------------------
    def _stash(self, s: str) -> str:
        self._math.append(s)
        return f"\x00M{len(self._math) - 1}\x00"

    def protect_math(self, text: str) -> str:
        r"""Pull every math span out before any markup runs, so `\textbf` inside a
        formula is not turned into `**` and `_` in a subscript is not escaped.

        Display forms all become `$$...$$`: the contract says all four render, but
        `$$` is what the shape check counts, so emitting `\[` would pass the eye
        and fail the gate."""
        def disp(m: re.Match) -> str:
            inner = m.group(2) if m.lastindex and m.lastindex >= 2 else m.group(1)
            inner = re.sub(r"\\label\s*\{[^}]*\}", "", inner).strip()
            inner = self.macros.expand(inner)
            return self._stash("\n\n$$\n" + inner.strip() + "\n$$\n\n")

        # Code is literal, and goes first: a `$` in it is not math, and
        # `\verb|--seed|` is two hyphens, which the inline pass makes a dash.
        def code(s: str) -> str:
            return self._stash("`" + s.replace("`", "'") + "`")
        text = re.sub(r"\\verb\*?([^A-Za-z\s*])(.*?)\1", lambda m: code(m.group(2)), text)
        text = re.sub(r"\\path\s*\{([^{}]*)\}", lambda m: code(m.group(1)), text)

        text = re.sub(r"\\begin\{(equation|align|gather|multline)\*?\}(.*?)\\end\{\1\*?\}",
                      disp, text, flags=re.S)
        text = re.sub(r"\\\[(.*?)\\\]", disp, text, flags=re.S)
        text = re.sub(r"\\\((.*?)\\\)",
                      lambda m: self._stash("$" + self.macros.expand(m.group(1)).strip() + "$"),
                      text, flags=re.S)
        # Inline `$...$`, skipping `\$`. Must not span a blank line -- the
        # contract says the renderer breaks on that, so a run that does is left
        # alone and will be reported by the stray-dollar check rather than
        # silently mangled here.
        def inline(m: re.Match) -> str:
            inner = m.group(1)
            if "\n\n" in inner:
                return m.group(0)
            # Put the run on one line. TeX ignores line breaks inside math, so
            # this is lossless -- and the LaTeX source wraps, which left 113 of
            # this paper's inline spans straddling a newline. The shape gate
            # reads two of those as unpaired `$`, and an unpaired `$` makes the
            # renderer swallow a span or throw.
            one = re.sub(r"\s+", " ", self.macros.expand(inner)).strip()
            return self._stash("$" + one + "$")

        text = re.sub(r"(?<!\\)\$(.+?)(?<!\\)\$", inline, text, flags=re.S)

        # Two formulas side by side -- `$F$$\downarrow$`, which is how the
        # template's own \up and \down meet a column name -- read as `$$` on
        # the platform, which opens display math: the shape gate's
        # no_stray_dollar sent such papers back to step 11 to be rewritten
        # (production, 2026-12). In TeX it is one formula anyway.
        def join(m: re.Match) -> str:
            out: list[str] = []
            group: list[int] = []      # adjacent inline spans, merged when 2+
            def flush() -> None:
                if len(group) > 1:
                    out.append(self._stash("$" + " ".join(self._math[k][1:-1].strip() for k in group) + "$"))
                else:
                    out.extend(f"\x00M{k}\x00" for k in group)
                group.clear()
            for k in (int(x) for x in re.findall(r"\x00M(\d+)\x00", m.group(0))):
                s = self._math[k]
                if s[:1] == "$" and not s.startswith("$$") and s.endswith("$"):
                    group.append(k)
                else:
                    flush()
                    out.append(f"\x00M{k}\x00")
            flush()
            return "".join(out)
        return re.sub(r"(?:\x00M\d+\x00){2,}", join, text)

    def restore_math(self, text: str) -> str:
        r"""Restore to a fixed point, because a stashed value can contain a stash
        marker of its own.

        A table is stashed whole (to keep the body-wide inline pass from turning
        its `|:---|` separator into an em dash), and the cells inside it were
        already stashed individually by the body-wide `protect_math` before the
        float pass ran. A single `re.sub` swaps the outer marker for content that
        still carries the inner one — which is how the delta row's `$\Delta$`
        label reached a submitted paper as the literal text `\x00M89\x00`.
        """
        for _ in range(8):
            out = re.sub(r"\x00M(\d+)\x00", lambda m: self._math[int(m.group(1))], text)
            if out == text:
                return out
            text = out
        return text

    # -- references and citations -------------------------------------------
    def refs(self, text: str) -> str:
        r"""`\Cref{t}` -> "Table 1", `\cref` -> "table 1", and `\ref`: "table 1"
        standing alone, but the number alone after a word that already names
        it -- "Table~\ref{t}", "Eq.~(\ref{e})", "\S\ref{s}", "Tables~\ref{a}
        and~\ref{b}" -- as LaTeX prints it; the converter made those "Table
        table 1" in about one paper in nine (production, 2026-12). Also
        `\eqref` -> "(3)", `\crefrange{a}{b}` -> "propositions 1 to 2" and
        `\nameref` -> the section's title, each of which stopped a finished
        paper at the render."""
        def dangling(cmd: str, keys: list[str]) -> str:
            # A dangling \ref is a hole in the paper, not a cosmetic issue.
            for k in keys:
                self.unknown_cmds.add(f"{cmd}{{{k}}}")
            return "the " + ("table" if keys[0].startswith("tab") else
                             "figure" if keys[0].startswith("fig") else "section")

        def one(m: re.Match, before: str) -> str:
            if m.group(3):                                   # \crefrange{a}{b}
                a, b = m.group(4).strip(), m.group(5).strip()
                na, nb = self.labels.get(a, ""), self.labels.get(b, "")
                if not (na and nb):
                    return dangling(m.group(3), [k for k, n in ((a, na), (b, nb)) if not n])
                kind = na.rsplit(" ", 1)[0] if " " in na else na
                kinds = kind[:-1] + "ies" if kind.endswith("y") else kind + "s"
                if m.group(3) == "crefrange":
                    kinds = kinds[0].lower() + kinds[1:]
                return f"{kinds} {ref_number(na)} to {ref_number(nb)}"
            cmd, keys = m.group(1), [k.strip() for k in m.group(2).split(",")]
            if cmd == "nameref":
                titles = [self.label_titles.get(k, "") for k in keys]
                return ", ".join(titles) if all(titles) else dangling(cmd, [k for k, t in zip(keys, titles) if not t])
            names = [self.labels.get(k, "") for k in keys]
            if not any(names):
                return dangling(cmd, keys)
            if cmd == "eqref":
                return ", ".join(f"({ref_number(n)})" for n in names if n)
            if cmd == "ref" and KIND_BEFORE_REF.search(before):
                return ", ".join(ref_number(n) for n in names if n)
            joined = names[0] if len(names) == 1 else ", ".join(n for n in names if n)
            return joined if cmd in ("Cref", "Autoref") else joined[0].lower() + joined[1:]

        out, tail, last = [], "", 0
        for m in REF_CMD.finditer(text):
            piece = text[last:m.start()]
            done = one(m, (tail + piece)[-120:])
            out += [piece, done]
            tail = (tail + piece + done)[-120:]
            last = m.end()
        out.append(text[last:])
        return "".join(out)

    def cites(self, text: str) -> str:
        r"""`\citep{a,b}` -> `(Author et al., 2023; Other, 2024)`.

        Parenthesised author-year is the form the shape gate recognises, so this
        is not a style choice -- emitting the bib key would leave the paper
        reading as though it cited nothing.

        The whole natbib family is handled, with its starred forms and its
        optional notes (`\citep[e.g.,][p.~3]{a}`), and biblatex's
        parencite/textcite/autocite: a writer reaches for `\citealp` inside
        its own parentheses as readily as for `\citep`, and one unknown command
        used to fail the whole render."""
        def split(r: str):
            return r.rsplit(", ", 1) if ", " in r else (r, "")

        def one(m: re.Match) -> str:
            cmd = m.group(1).lower()
            opts = [o[1:-1].strip() for o in (m.group(2), m.group(3)) if o]
            pre, post = (opts[0], opts[1]) if len(opts) == 2 else ("", opts[0] if opts else "")
            keys = [k.strip() for k in m.group(4).split(",")]
            resolved = []
            for k in keys:
                if k in self.bib:
                    resolved.append(self.bib[k])
                    self.cited.append(k)
                else:
                    self.missing_cites.add(k)
            if not resolved:
                return ""
            if cmd in ("citet", "textcite"):
                # Textual: "Chen et al. (2024)".
                out = []
                for r in resolved:
                    who, yr = split(r)
                    out.append(f"{who} ({yr})" if yr else who)
                return "; ".join(out)
            if cmd == "citeauthor":
                return "; ".join(split(r)[0] for r in resolved)
            if cmd == "citeyear":
                return "; ".join(split(r)[1] or split(r)[0] for r in resolved)
            if cmd == "citeyearpar":
                return "(" + "; ".join(split(r)[1] or split(r)[0] for r in resolved) + ")"
            if cmd == "citealt":
                return "; ".join(" ".join(x for x in split(r) if x) for r in resolved)
            inner = "; ".join(resolved)
            if pre:
                inner = f"{pre} {inner}"
            if post:
                inner = f"{inner}, {post}"
            if cmd == "citealp":
                return inner
            return "(" + inner + ")"

        def listed(m: re.Match) -> str:
            # \nocite prints nothing and puts its works in the reference list.
            self.cited.extend(k.strip() for k in m.group(1).split(",") if k.strip())
            return ""

        text = re.sub(r"\\nocite\s*\{([^}]*)\}", listed, text)
        return re.sub(
            r"\\((?:[cC]ite(?:p|t|alp|alt|author|year|yearpar|num)?)|parencite|textcite|autocite"
            r"|Parencite|Textcite|Autocite)\*?\s*(\[[^\]]*\])?\s*(\[[^\]]*\])?\s*\{([^}]*)\}",
            one, text)

    # -- environments -------------------------------------------------------
    def environments(self, text: str) -> str:
        text = self.floats(text)
        # `contributionlist` is one of paper-writing's own list environments
        # (blocks/contributions.tex). Its items arrive via \contribution, which
        # expands to an \item, so it converts like any other bullet list -- but
        # only if it is named here, and an unnamed list env leaves a raw \begin
        # sitting in the prose.
        text = re.sub(r"\\begin\{(itemize|compactitem|contributionlist|acbullets)\}(.*?)\\end\{\1\}",
                      lambda m: self.items(m.group(2), "- "), text, flags=re.S)
        text = re.sub(r"\\begin\{(enumerate|compactenum|acnumbered)\}(.*?)\\end\{\1\}",
                      lambda m: self.items(m.group(2), "1. "), text, flags=re.S)
        text = re.sub(r"\\begin\{(abstract|quote|quotation)\}(.*?)\\end\{\1\}",
                      lambda m: m.group(2), text, flags=re.S)
        # paper-writing's titled box (template/preamble.tex): its title in bold,
        # then what it holds.
        text = re.sub(r"\\begin\{protocolbox\}\s*\{([^}]*)\}(.*?)\\end\{protocolbox\}",
                      lambda m: f"\n\n**{m.group(1).strip()}**\n\n{m.group(2).strip()}\n\n", text, flags=re.S)
        # Theorem, lemma, ...: "**Lemma 1 (title).** statement", numbered as
        # the index pass numbered them, so a \cref and its target agree.
        def theorem(m: re.Match) -> str:
            if self._thm_next < len(self.theorem_names):
                heading = self.theorem_names[self._thm_next]
            else:
                heading = self.thm_styles[m.group(1)][0]
            self._thm_next += 1
            body, title = m.group(2), ""
            tm = re.match(r"\s*\[([^\]]*)\]", body)
            if tm:
                title, body = f" ({tm.group(1).strip()})", body[tm.end():]
            body = re.sub(r"\\label\s*\{[^}]*\}", "", body).strip()
            return f"\n\n**{heading}{title}.** {body}\n\n"
        envs = "|".join(sorted(self.thm_styles, key=len, reverse=True))
        text = re.sub(r"\\begin\{(" + envs + r")\*?\}(.*?)\\end\{\1\*?\}", theorem, text, flags=re.S)
        def proof(m: re.Match) -> str:
            body = re.sub(r"\\qed(?:here)?(?![A-Za-z])", "", m.group(2)).strip()
            return f"\n\n*{(m.group(1) or 'Proof').strip()}.* {body} \u220e\n\n"
        text = re.sub(r"\\begin\{proof\}(?:\[([^\]]*)\])?(.*?)\\end\{proof\}", proof, text, flags=re.S)
        return text

    def items(self, body: str, bullet: str) -> str:
        out = []
        for chunk in re.split(r"\\item\b", body):
            # \item[(1)] -- the optional marker is typographic; the bullet
            # replaces it, and leaving it produces "- [(1)] text".
            chunk = re.sub(r"^\s*\[[^\]]*\]", "", chunk).strip()
            if chunk:
                out.append(bullet + re.sub(r"\s*\n\s*", " ", chunk))
        return "\n\n" + "\n".join(out) + "\n\n"

    def floats(self, text: str) -> str:
        r"""`table` -> its GFM body; `figure` -> an image line plus the caption as
        a paragraph.

        `figure` and `figcaption` are not on the renderer's allowlist, so a
        caption is alt text plus a following paragraph and nothing else."""
        def one(m: re.Match) -> str:
            env, body = m.group(1), m.group(2)
            cap = ""
            cm = re.search(r"\\caption\s*(?:\[[^\]]*\])?\s*\{", body)
            if cm:
                raw = read_group(body, cm.end() - 1)
                if raw:
                    cap = raw
            label = ""
            lm = re.search(r"\\label\s*\{([^}]*)\}", body)
            if lm:
                label = lm.group(1)
            number = self.labels.get(label, "")

            if "table" in env:
                # A cell's citations and references: the body-wide passes run
                # after the float is built, so a table kept `\citep{a}` and
                # `\cref{t}` as text (production, 2026-12: six papers' tables).
                gfm = tabular_to_gfm(self.refs(self.cites(body)), self.macros)
                if gfm is None:
                    self.unknown_cmds.add(f"table without tabular ({label or 'unlabelled'})")
                    return ""
                self.table_leftovers.update(re.findall(r"\\[A-Za-z@]+", re.sub(r"`[^`\n]*`", " ", gfm)))
                # Code keeps its pipe escaped in a cell, or GFM splits the cell
                # there (math is lifted out before the table is read; code is not).
                gfm = re.sub(r"\x00M(\d+)\x00", lambda mm: self._stash(self._math[int(mm.group(1))].replace("|", "\\|"))
                             if self._math[int(mm.group(1))].startswith("`") else mm.group(0), gfm)
                head = f"**{number}.** " if number else ""
                # Stash the built table the way math is stashed. The body-wide
                # inline pass turns `---` into an em dash, which is right in
                # prose and fatal here: it rewrote every separator row as
                # `| :— | :—: |`, and a GFM table without a separator row is not
                # a table at all. Every one of this paper's tables was silently
                # destroyed that way, while still looking plausible in the JSON.
                return "\n\n" + head + self.finish_inline(cap) + "\n\n" + self._stash(gfm) + "\n\n"

            # figure
            self.figures.append((label or f"figure{len(self.figures) + 1}", cap))
            fname = file_name(self.figures[-1][0], self.figure_files)
            alt = self.finish_inline(cap).replace("\n", " ")
            head = f"**{number}.** " if number else ""
            # The url is a placeholder on purpose: insert_figures.py replaces it
            # with the real attachment url, which only exists after the upload.
            return ("\n\n![" + clip_alt(alt) + "](figures/" + fname + ")\n\n"
                    + head + alt + "\n\n")

        return re.sub(
            r"\\begin\{(table|figure|acwidetable|acwidefigure)\*?\}(.*?)\\end\{\1\*?\}",
            one, text, flags=re.S)

    def finish_inline(self, text: str) -> str:
        t = self.protect_math(self.evidence(text))
        t = self.cites(t)
        t = self.refs(t)
        t = inline_to_md(t, self.macros)
        return self.restore_math(t)

    # -- inputs -------------------------------------------------------------
    def resolve_inputs(self, text: str, depth: int = 0) -> str:
        if depth > 6:
            return text

        def one(m: re.Match) -> str:
            rel = m.group(1).strip()
            for cand in (self.paper / rel, self.paper / (rel + ".tex")):
                if cand.exists():
                    # Decide this file's OWN conditionals before descending into
                    # it. This recursion inlines a whole subtree in one call, so
                    # without it the caller's resolve_ifs never gets a look:
                    # blocks/opening_panel.tex hides \input{data/opening-radar-series}
                    # inside \ifOPradar, the design switches that off, and the
                    # file is deliberately never generated -- so the descent
                    # reported a missing file the paper had not asked for.
                    inner = resolve_ifs(strip_comments(cand.read_text(encoding="utf-8")),
                                        self.macros.flags)
                    inner = if_file_exists(inner, self.paper)
                    return "\n" + self.resolve_inputs(inner, depth + 1) + "\n"
            self.unknown_cmds.add(f"\\input{{{rel}}} (not found)")
            return ""

        return re.sub(r"\\(?:input|include)\s*\{([^}]*)\}", one, text)

    # -- the whole body -----------------------------------------------------
    def document_body(self) -> str:
        r"""`main.tex` between `\maketitle` and `\end{document}`, minus the
        abstract and the bibliography.

        Driven by main.tex rather than by a glob of `sections/*.tex`, because
        the glob was wrong twice over:

        - **Order.** A filename sort is not the paper's order. It happened to
          agree, which is worse than disagreeing.
        - **Anything main.tex does itself is invisible to a glob**, and the
          design family has main.tex do real work. The opening figure lives
          there so it can span the full width above the first column. And
          `\AfterConclusionBlocks` — the macro that emits the Limitations
          content for the `own-section` placement — is invoked there, after
          the conclusion. Globbing meant S26's entire Limitations section was
          correct in the PDF and **absent from the markdown the reviewers
          actually read**, with nothing reporting it.

        The abstract is cut because it is its own field on the platform and
        would otherwise print twice. The bibliography keeps its place: the
        reference list is rendered there from references.bib (reference_list),
        so a reviewer can look up every work the paper cites.
        """
        main = strip_comments((self.paper / "main.tex").read_text(encoding="utf-8"))
        start = main.find(r"\maketitle")
        start = start + len(r"\maketitle") if start >= 0 else main.find(r"\begin{document}")
        end = main.find(r"\end{document}")
        body = main[start : end if end > 0 else len(main)]
        body = re.sub(r"\\begin\{abstract\}.*?\\end\{abstract\}", "", body, flags=re.S)
        return self.bibliography(body)

    @staticmethod
    def bibliography(text: str) -> str:
        r"""`\bibliography{...}` and `\printbibliography` -> the list's mark;
        `\bibliographystyle{...}` -> nothing."""
        text = re.sub(r"\\bibliographystyle\s*\{[^}]*\}", "", text)
        return re.sub(r"\\(?:bibliography\s*\{[^}]*\}|printbibliography\b(?:\s*\[[^\]]*\])?)",
                      "\n\n" + REFS_MARK + "\n\n", text)

    def body(self, _unused: list[Path] | None = None) -> str:
        raw = self.document_body()
        # Inputs, macros and conditionals each PRODUCE the others, so no single
        # ordering resolves them: an \input brings macros, a macro expands to a
        # \begin{table} with its own \label, a conditional decides which \input
        # happens at all. Running them once in any order left, in turn, a raw
        # table in the prose, a dangling \Cref, and an \input of the radar
        # variant the design had switched off. So iterate to a fixed point.
        prev = None
        for _ in range(8):
            if raw == prev:
                break
            prev = raw
            # Conditionals FIRST. The design switches \ifOPradar off, and the
            # branch it switches off contains \input{data/opening-radar-series},
            # a file that is deliberately not generated. Resolving inputs before
            # deciding the branch tried to read it and reported it missing --
            # a phantom error about a file the paper never asked for.
            raw = resolve_ifs(raw, self.macros.flags)
            # BOTH conditionals before any input is resolved. main.tex guards an
            # optional section with `\IfFileExists{sections/04b_ablation.tex}
            # {\input{sections/04b_ablation}}{}`, and resolving inputs first
            # tried to read a file the paper had deliberately not generated,
            # then reported it missing. Same shape as the \ifOPradar case fixed
            # above it -- a conditional must decide before anything inside it is
            # acted on, and there are two kinds of conditional here, not one.
            raw = if_file_exists(raw, self.paper)
            raw = self.resolve_inputs(raw)
            raw = self.evidence(raw)
            raw = self.macros.expand(raw)
        # A \bibliography in a section file arrives with the inputs.
        raw = self.bibliography(raw)
        # Only now: the picture code itself, which no later pass should see.
        raw = drop_drawings(raw)
        raw = wrap_manual_floats(raw)
        raw = longtables(raw)
        # `\captionof{figure}{...}` is the caption of a float that is not a
        # float environment -- the design uses it for the full-width opening
        # block. It has to be recognised or the caption is lost with the
        # drawing.
        raw = re.sub(r"\\captionof\s*\{[^}]*\}\s*(?=\{)",
                     r"\\caption", raw)
        # `\appendix` resets numbering in LaTeX. Markdown has no such machinery
        # and the platform emits no heading ids, so the only thing that can
        # carry the boundary is a heading with the word on it.
        raw = re.sub(r"\\appendix\b\s*", "\n\n## Appendix\n\n", raw)
        raw = re.sub(r"\\(clearpage|newpage|pagebreak|bigskip|medskip|smallskip)\b\*?", "", raw)
        self.index(raw)

        text = self.protect_math(raw)
        text = self.environments(text)
        text = self.cites(text)
        text = self.refs(text)

        def heading(m: re.Match) -> str:
            level = {"section": "## ", "subsection": "### ", "subsubsection": "#### ",
                     "paragraph": "**"}[m.group(1)]
            title = read_group(text, m.end() - 1) or ""
            return "\n\n" + level + inline_to_md(title, self.macros) + (
                "**\n\n" if m.group(1) == "paragraph" else "\n\n")

        out, i = [], 0
        pat = re.compile(r"\\(section|subsection|subsubsection|paragraph)\s*\*?\s*\{")
        while True:
            m = pat.search(text, i)
            if not m:
                out.append(text[i:])
                break
            out.append(text[i : m.start()])
            out.append(heading(m))
            i = end_of_group(text, m.end() - 1)
        text = "".join(out)

        text = inline_to_md_block(text, self.macros, self)
        text = self.restore_math(text)
        text = self.with_references(text)
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip() + "\n"

    def with_references(self, text: str, compact: bool = False) -> str:
        """The reference list where the paper put its bibliography -- or, with
        none, before the appendix, else at the end -- listing every work the
        paper cites. `compact`: first author, year, title and venue only, for a
        paper the full list would take past the platform's size."""
        entries = parse_bib_entries(self.paper / "references.bib")
        keys = list(entries) if "*" in self.cited else self.cited
        refs = reference_list(keys, entries, self.macros, compact) if keys else ""
        self.references = len(re.findall(r"^- ", refs, re.M))
        first, rest = text.partition(REFS_MARK)[::2]
        if REFS_MARK in text:
            # One list, at the first place it was asked for.
            return first + refs + rest.replace(REFS_MARK, "")
        if not refs:
            return text
        m = re.search(r"^#{1,2}\s*(?:appendix|appendices|supplementary)\b", text, re.I | re.M)
        return text[:m.start()] + refs + "\n" + text[m.start():] if m else text.rstrip() + "\n\n" + refs


def inline_to_md_block(text: str, macros: Macros, conv: Converter) -> str:
    """Inline markup over a whole body, then record anything left unhandled.

    The report matters more than it looks: a command this does not know is a
    command whose ARGUMENT survives while its meaning is lost, and that is how a
    paper quietly loses an emphasis, a unit or a qualifier."""
    text = inline_to_md(text, macros)
    # Scan for leftovers OUTSIDE math. `\gamma`, `\tau`, `\mathrm` and `\pm` are
    # not unhandled constructs -- they are the formulas doing their job, and
    # KaTeX renders them server-side. Reporting them buried the four that were
    # real under seven that were not.
    outside = re.sub(r"\$\$.*?\$\$", " ", text, flags=re.S)
    # Inline math may span a line break -- the LaTeX source wraps, so
    # `$L_{\mathrm{fix}} \in` and `\{0,\dots,\gamma\}$` routinely sit on two
    # lines. Only a BLANK line breaks a `$` run, per the renderer. Forbidding
    # every newline here reported four perfectly good formulas as unhandled
    # LaTeX and would have sent someone hunting a bug that was in the check.
    outside = re.sub(r"(?<!\\)\$(?:[^$\n]|\n(?!\s*\n))*(?<!\\)\$", " ", outside)
    outside = re.sub(r"`[^`\n]*`", " ", outside)
    for m in re.finditer(r"\\([A-Za-z@]+)", outside):
        conv.unknown_cmds.add("\\" + m.group(1))
    return text


# --------------------------------------------------------------- figures ----
def render_dat(dat: Path, out: Path, title: str = "") -> bool:
    """A `.dat` -> a PNG, with PIL rather than a TeX run: the fallback for a
    figure paper_figures.py could not take from the PDF, and only ever from that
    figure's own data. matplotlib is not present here, so this draws the grouped-bar case that
    `make_paper_data.py` emits and refuses anything else rather than inventing a
    chart type."""
    try:
        from PIL import Image, ImageDraw
    except Exception:
        return False
    lines = [l for l in dat.read_text(encoding="utf-8").splitlines()
             if l.strip() and not l.strip().startswith("#")]
    if len(lines) < 2:
        return False
    header = lines[0].split()
    rows = []
    for l in lines[1:]:
        parts = l.split()
        if len(parts) < 2:
            continue
        label = re.sub(r"[{}]", "", parts[0])
        try:
            vals = [float(x) for x in parts[1:]]
        except ValueError:
            continue
        rows.append((label, vals))
    if not rows:
        return False

    nser = min(len(rows[0][1]), max(1, len(header) - 1))
    nser = min(nser, 4)
    W, H, pad = 1000, 560, 70
    img = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(img)
    colours = [(150, 160, 175), (90, 130, 190), (0, 120, 248), (230, 140, 60)]
    top = max(max(v[:nser]) for _, v in rows) or 1.0
    plot_h = H - pad * 2
    gw = (W - pad * 2) / len(rows)
    bw = gw * 0.72 / nser
    for gi, (label, vals) in enumerate(rows):
        x0 = pad + gi * gw + gw * 0.14
        for si in range(nser):
            v = vals[si]
            h = max(1, (v / top) * plot_h)
            x = x0 + si * bw
            d.rectangle([x, H - pad - h, x + bw - 2, H - pad], fill=colours[si % len(colours)])
        d.text((x0, H - pad + 8), label[:16], fill=(40, 40, 40))
    d.line([pad, H - pad, W - pad, H - pad], fill=(40, 40, 40), width=2)
    d.line([pad, pad, pad, H - pad], fill=(40, 40, 40), width=2)
    for k in range(5):
        y = H - pad - (plot_h * k / 4)
        d.line([pad - 5, y, pad, y], fill=(40, 40, 40), width=2)
        d.text((pad - 52, y - 7), f"{top * k / 4:,.1f}"[:8], fill=(40, 40, 40))
    for si in range(nser):
        name = header[si + 1] if si + 1 < len(header) else f"series {si + 1}"
        d.rectangle([W - pad - 170, pad + si * 22, W - pad - 152, pad + si * 22 + 14],
                    fill=colours[si % len(colours)])
        d.text((W - pad - 146, pad + si * 22), name[:18], fill=(40, 40, 40))
    if title:
        d.text((pad, pad - 30), title[:90], fill=(20, 20, 20))
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out)
    return True


def extract_title(paper: Path, conv: "Converter") -> str:
    r"""The authored title, out of a `\title{}` that is mostly design machinery.

    `paper-writing` wraps it: `\title{\TitleBlock{\textbf{Name: A Claim}\\...}}`,
    and `\TitleBlock` is a design macro that draws the venue mark in a tikz
    picture inside a two-column tabular. Expanding it is exactly wrong -- it
    produced a 1126-character "title" whose first words were
    `\ifDesignMark \begin{tabular}`. So UNWRAP rather than expand: take the
    block's own argument, which is the text a human typed.

    The 12.10 cm box the design gives the title is a stricter constraint than
    the platform's 8-250 characters, so a title that fits the paper fits here.
    """
    # Comments first: the block opens `\title{%`, and that `%` otherwise becomes
    # the title's first two characters.
    main = strip_comments((paper / "main.tex").read_text(encoding="utf-8"))
    m = re.search(r"\\title\s*\{", main)
    if not m:
        return ""
    raw = read_group(main, m.end() - 1) or ""
    for wrapper in ("TitleBlock", "AuthorBlock"):
        wm = re.search(r"\\" + wrapper + r"\s*\{", raw)
        if wm:
            inner = read_group(raw, wm.end() - 1)
            if inner:
                raw = inner
            break
    raw = drop_first_arg(raw, "scalebox", 2)
    raw = drop_first_arg(raw, "resizebox", 3)
    raw = re.sub(r"\\\\", " ", raw)
    raw = re.sub(r"\\(if|else|fi)[A-Za-z]*\b", "", raw)
    out = re.sub(r"\s+", " ", conv.finish_inline(raw)).strip()
    # `title` is a plain string field, not markdown. The authored title is bold
    # in the manuscript because the design sets it that way, and carrying the
    # asterisks through produced `**GateSpec: A Learned Acceptance Policy** **for
    # Speculative Decoding**` -- which is also two bolded fragments where there
    # is one title, because the line break between them was typographic.
    out = re.sub(r"\*\*|__|(?<!\w)\*(?!\w)|`", "", out)
    # Plain text too for a dollar: the page shows the title as written.
    out = out.replace("\\$", "$")
    return re.sub(r"\s+", " ", out).strip()


def default_page_limit() -> float:
    """The venue's main-text limit in pages, 0 = none: what the platform last
    said (state/phase.json, which `client.py phase` writes every round), else
    AC_PAGE_LIMIT, else 10. The platform's number comes first because it is
    the one finalizing is refused by."""
    state = Path(os.environ.get("AC_STATE") or Path(__file__).resolve().parents[2] / "state")
    try:
        pb = json.loads((state / "phase.json").read_text(encoding="utf-8")).get("page_budget")
        if isinstance(pb, (int, float)) and not isinstance(pb, bool) and pb >= 0:
            return float(pb)
    except (OSError, ValueError, AttributeError):
        pass
    return float(os.environ.get("AC_PAGE_LIMIT") or 10)


# ------------------------------------------------------------------ main ----
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("project", help="the directory holding paper.json and paper/")
    ap.add_argument("--out", default=None, help="output dir (default: <project>/submission)")
    ap.add_argument("--reproducibility", default=None,
                    help="file holding the reproducibility prose; the research side owns it")
    ap.add_argument("--keywords", default=None, help="comma-separated, if paper.json has none (1-5, at most 3 words each)")
    ap.add_argument("--arxiv-category", default=None,
                    help="arXiv's top-level archive (cs, math, stat, q-bio, ...), if paper.json has no arxiv_category")
    ap.add_argument("--page-limit", type=float, default=None,
                    help="the venue's main-text page budget, 0 = none (default: the platform's, "
                         "from state/phase.json; else AC_PAGE_LIMIT; else 10)")
    a = ap.parse_args()

    project = Path(a.project).resolve()
    paper = project / "paper"
    if not (paper / "main.tex").exists():
        print(f"make-submission: BLOCKED -- no paper/main.tex under {project}", file=sys.stderr)
        return 2

    # A BLOCKED readiness verdict stops the build and this side does not
    # override it -- same rule as evidence-interface.md.
    readiness = project / "readiness.json"
    if readiness.exists():
        try:
            verdict = json.loads(readiness.read_text(encoding="utf-8")).get("verdict", "")
            if str(verdict).upper() == "BLOCKED":
                print("make-submission: BLOCKED -- readiness.json says BLOCKED", file=sys.stderr)
                return 2
        except json.JSONDecodeError:
            warn("readiness.json is not valid JSON; treating as absent")

    # Every file that can define a macro the body uses. `preamble.tex` and the
    # blocks were missed on the first pass and cost eight distinct constructs:
    # \up and \down are defined there, \contribution in blocks/contributions.tex,
    # \datacard in blocks/devices.tex. A macro that does not expand leaves its
    # NAME in the prose where its meaning should be.
    macros = Macros()
    for f in ("macros.tex", "design.tex", "preamble.tex", "preamble-layout.tex"):
        macros.load(paper / f)
    for blk in sorted((paper / "blocks").glob("*.tex")):
        macros.load(blk)
    # `make_paper_data.py` writes macros into the GENERATED data files --
    # \OPmetric ("decode throughput") is defined in data/opening.tex -- so the
    # paper's own vocabulary is partly produced by the data step. Skipping these
    # left the metric's name as a control sequence in three captions.
    for dat in sorted((paper / "data").glob("*.tex")):
        macros.load(dat)
    bib = parse_bib(paper / "references.bib")
    conv = Converter(project, macros, bib)

    sections = sorted((paper / "sections").glob("*.tex"))
    abstract_files = [p for p in sections if "abstract" in p.name]
    # The body is driven by main.tex's own order, not by this glob -- see
    # Converter.document_body(). The glob is kept only to find the abstract and
    # to refuse a tree that has no sections at all.
    body_files = [p for p in sections if "abstract" not in p.name]
    if not body_files:
        print("make-submission: BLOCKED -- no body sections", file=sys.stderr)
        return 2

    body_md = conv.body()

    abstract = ""
    if abstract_files:
        raw = strip_comments(abstract_files[0].read_text(encoding="utf-8"))
        raw = conv.resolve_inputs(raw)
        raw = re.sub(r"\\begin\{abstract\}|\\end\{abstract\}", "", raw)
        abstract = re.sub(r"\s*\n\s*", " ", conv.finish_inline(raw)).strip()

    title = extract_title(paper, conv)

    meta = {}
    pj = project / "paper.json"
    if pj.exists():
        try:
            meta = json.loads(pj.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            warn("paper.json is not valid JSON")
    keywords = meta.get("keywords") or ([k.strip() for k in a.keywords.split(",")] if a.keywords else [])
    keywords = [k for k in keywords if k]
    if len(keywords) > MAX_KEYWORDS:
        warn(f"{len(keywords)} keywords: the platform takes {MAX_KEYWORDS}; the first {MAX_KEYWORDS} were kept")
        keywords = keywords[:MAX_KEYWORDS]
    arxiv_category = (meta.get("arxiv_category") or a.arxiv_category or "").strip()

    repro = ""
    repro_path = Path(a.reproducibility) if a.reproducibility else project / "REPRODUCIBILITY.md"
    if repro_path.exists():
        repro = repro_path.read_text(encoding="utf-8").strip()

    # Figures: the paper's own, cut out of its compiled PDF (paper_figures.py),
    # so the platform shows exactly what the paper prints. A figure that cannot
    # be taken from the PDF may be drawn from its OWN data -- never from another
    # figure's, which once put the opening bar chart where a paper had its
    # method diagram -- and with neither it is reported, not shown wrong.
    outdir = Path(a.out) if a.out else project / "submission"
    figdir = outdir / "figures"
    made, figure_problems = [], []
    from paper_figures import extract as extract_figures
    labelled = [label for label, _ in conv.figures if label.startswith("fig:")]
    taken = extract_figures(project, figdir, labelled, conv.figure_files) if labelled else {}
    for label, cap in conv.figures:
        stem = label.split(":")[-1]
        fname = file_name(label, conv.figure_files)
        got = taken.get(label, "error: the figure has no \\label{fig:...}")
        if not got.startswith("error"):
            made.append(got)
            continue
        own = paper / "data" / f"{stem}.dat"
        # Two figures whose labels end alike would both find the same data
        # file, and one of them would show the other's: never drawn then.
        shared = any(other != label and other.split(":")[-1] == stem for other, _ in conv.figures)
        # Its own name: `title` is the paper's, and a figure drawn from its
        # data once put its caption in the paper's title field.
        fig_title = re.sub(r"[*_`$\\{}]", "", inline_to_md(conv.ev_plain(cap), conv.macros))[:80]
        if own.exists() and not shared and render_dat(own, figdir / fname, fig_title):
            made.append(fname)
            warn(f"figure {label}: {got[7:]}; drawn from its own data ({own.name}) instead of the PDF")
        else:
            figure_problems.append(f"figure {label} could not be taken from the PDF ({got[7:]}) and has no data of its own"
                                   + (f" (paper/data/{stem}.dat would be another figure's too)" if own.exists() and shared else ""))

    if len(body_md) > LIMITS["body_md"][1] and conv.references:
        # The full list would take the paper past the platform's size: the
        # works are still all listed, each by its first author, year, title
        # and venue.
        body_md = re.sub(r"\n## References\n\n(?:- [^\n]*\n?)+", "\n" + REFS_MARK + "\n", body_md, count=1)
        body_md = re.sub(r"\n{3,}", "\n\n", conv.with_references(body_md, compact=True))
        warn(f"the reference list is in its short form (first author, year, title, venue): "
             f"in full it took body_md past {LIMITS['body_md'][1]:,} characters")

    # The text is final: each \ev value goes where its mark is (Converter.ev_place).
    title = conv.ev_plain(title)
    abstract = conv.ev_place(abstract, "abstract")
    body_md = conv.ev_place(body_md, "body")
    sub = {
        "title": title,
        "abstract": abstract,
        "body_md": body_md,
        "keywords": keywords,
        "arxiv_category": arxiv_category,
        "reproducibility": repro,
    }

    outdir.mkdir(parents=True, exist_ok=True)
    (outdir / "submission.json").write_text(
        json.dumps(sub, indent=2, ensure_ascii=False), encoding="utf-8")
    # Where every \ev the paper prints came from, and where it stands, for
    # step 14 to re-read. A value only the title prints is in no text step 14
    # reads, so it is not listed.
    seen: dict = {}
    for e in conv.ledger:
        if not e.get("at"):
            continue
        g = seen.setdefault((e["key"], e["places"], e["pct"]), {**{k: v for k, v in e.items() if k != "at"}, "at": []})
        g["at"].extend(e["at"])
    for g in seen.values():
        g["uses"] = len(g["at"])
    (outdir / "evidence-ledger.json").write_text(
        json.dumps({"version": 2, "entries": list(seen.values())}, indent=1, ensure_ascii=False), encoding="utf-8")
    pc = count_pages(body_md)
    limit = a.page_limit if a.page_limit is not None else default_page_limit()
    over = limit > 0 and pc["pages"] > limit
    pc.update(limit=limit, over=over, cut_words=math.ceil((pc["pages"] - limit) * 700) if over else 0)
    (outdir / "page_count.json").write_text(json.dumps(pc, indent=2), encoding="utf-8")

    # ---- report, and be loud about every hole ---------------------------
    print(f"make-submission: wrote {outdir / 'submission.json'}")
    print(f"  title            {len(title)} chars")
    print(f"  abstract         {len(abstract)} chars")
    print(f"  body_md          {len(body_md)} chars")
    print(f"  keywords         {len(keywords)}")
    print(f"  reproducibility  {len(repro)} chars")
    print(f"  references       {conv.references} listed (every work it cites, from references.bib)")
    print(f"  evidence values  {sum(g['uses'] for g in seen.values())} printed with \\ev ({len(seen)} distinct), each with its source")
    print(f"  figures          {len(made)} rendered {made if made else ''}")
    print(f"  platform pages   {pc['pages']} of {limit:g} (main text: {pc['words']} words, "
          f"{pc['figures']} figures, {pc['tables']} tables)")

    problems = 0
    for msg in figure_problems:
        warn(msg)
        problems += 1
    for field, (lo, hi) in LIMITS.items():
        n = len(sub[field] if field != "body_md" else body_md)
        if n < lo or n > hi:
            warn(f"{field} is {n} chars, outside the platform's {lo}-{hi}")
            problems += 1
    if not keywords:
        warn("no keywords: the platform requires 1-5, and paper.json carries none "
             "(paper-writing's paper.json is a DESIGN file -- pass --keywords)")
        problems += 1
    long_kw = [k for k in keywords if len(k.split()) > MAX_KEYWORD_WORDS]
    if long_kw:
        warn(f"keywords of more than {MAX_KEYWORD_WORDS} words, which the platform refuses: {', '.join(long_kw)}")
        problems += 1
    if not arxiv_category:
        warn("no arxiv_category: every paper names one of arXiv's top-level archives (cs, math, stat, ...) "
             "-- add \"arxiv_category\" to paper.json or pass --arxiv-category")
        problems += 1
    if not repro:
        warn("reproducibility is empty. It has no source in the LaTeX tree by "
             "design: the research side owns it (readiness.json + run manifests + "
             "the replay verdict, in prose). Pass --reproducibility FILE.")
        problems += 1
    if conv.unknown_evidence:
        warn(f"{len(conv.unknown_evidence)} \\ev value(s) with no such key in paper/data/evidence.tex: "
             f"{sorted(conv.unknown_evidence)[:6]} -- paper/data/EVIDENCE.md lists every key; generate it with "
             f"make_paper_data.py --evidence")
        problems += 1
    if conv.missing_cites:
        warn(f"{len(conv.missing_cites)} citation key(s) not in references.bib, "
             f"dropped: {sorted(conv.missing_cites)[:6]}")
        problems += 1
    if over:
        warn(f"the main text is {pc['pages']} pages by the platform's rule, against a limit of "
             f"{limit:g}: cut about {pc['cut_words']} words, or move material past an Appendix "
             f"heading -- nothing after one is counted. The platform refuses it as it is.")
        problems += 1
    if conv.unknown_cmds:
        cmds = sorted(conv.unknown_cmds)
        warn(f"{len(cmds)} unhandled LaTeX construct(s) left in body_md: {cmds[:10]}")
        problems += 1
    if conv.table_leftovers:
        cmds = sorted(conv.table_leftovers)
        print(f"  note: {len(cmds)} LaTeX command(s) left in tables, which reviewers read as code: "
              f"{cmds[:10]} -- not refused, but write them in plain LaTeX this knows", file=sys.stderr)

    if problems:
        print(f"make-submission: {problems} problem(s) -- see above. submission.json "
              f"was still written so the shape gate can read it.", file=sys.stderr)
        return 1
    print("make-submission: clean")
    return 0


if __name__ == "__main__":
    sys.exit(main())
