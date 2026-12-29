#!/usr/bin/env python3
"""Prepare one anonymous, born-digital PDF for the Kit, entirely offline.

The text layer is searchable. For layout, the anonymized raster is authoritative:
a PDF need not store the meaning or even Unicode for a mathematical glyph.
Exit 12 requests page-only repair. Exit 10 allows manuscript-level handling.
"""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
import hashlib
import json
import math
import os
from review_evidence import regions
from pathlib import Path
import re
import sys
import tempfile

import figures
from make_submission import LIMITS, count_pages, default_page_limit

MAX_BYTES = 5 * 1024 * 1024
MAX_FILES = 25
DPI = 144
CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\uFFFD\uE000-\uF8FF]")
# Computer Modern extension font slots 0..31 (cmex10.afm). Only translate
# controls in this font. Other fonts can use the same slots for different glyphs.
CMEX = "()[]⌊⌋⌈⌉{}⟨⟩|‖/\\()()[]⌊⌋⌈⌉{}⟨⟩/\\"
# Adobe Glyph List delimiter pieces, in order from parenlefttp to bracerightbt.
DELIMITERS = dict(enumerate("⎛⎜⎝⎡⎢⎣⎧⎨⎩⎪⎮⎞⎟⎠⎤⎥⎦⎫⎬⎭", 0xf8eb))
HEADING = re.compile(r"^(?:\d+(?:\.\d+)*\.?\s+|[A-Z]\.?\s+)?"
                     r"(?:introduction|background|overview|motivation|preliminaries|"
                     r"methods?|related work|experiments?|conclusions?|results|references|"
                     r"bibliography|appendi(?:x|ces)|supplementary material)\b", re.I)
HEADER = re.compile(r"(?:(?:under review|published|accepted|rejected) as a (?:conference |workshop )?"
                    r"paper (?:at|for) (?:ICLR|NeurIPS|ICML)\s*\d{4}\.?|"
                    r"(?:paper|submission|manuscript)\s*(?:no\.?|number|id|#)\s*[:#]?\s*\d+)", re.I)
IDENTITY = re.compile(r"[\w.+-]+@[\w.-]+\.\w+|orcid\.org|"
                      r"\b(?:our (?:previous|earlier|prior) work|equal contribution|corresponding author|"
                      r"this (?:work|research) was (?:supported|funded)|we (?:would like to )?thank)\b|"
                      r"(?im:^\s*(?:\d+\.?\s*)?(?:acknowledg(?:e)?ments?|funding|author contributions?)\b)|"
                      r"\b(?:under review|published) as a conference paper at|"
                      r"\b(?:submission|paper)\s*(?:number|id|#)\s*[:#]?\s*\d+", re.I)
ABSTRACT = re.compile(r"^abstract\b\s*[:.―—–-]?\s*", re.I)


class NeedsAgent(Exception):
    """The converter cannot certify this input."""


def require(condition, reason):
    if not condition:
        raise NeedsAgent(reason)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True), encoding="utf-8")


def units(text):
    return len(text.encode("utf-16-le")) // 2


@dataclass
class Line:
    text: str
    box: tuple
    size: float
    block: int
    role: str = "body"
    special: bool = False


def read_lines(page, tolerate=False):
    import pymupdf as fitz
    require(not page.rotation and not page.first_annot and not page.first_widget,
            "rotation, annotations or form content need review")
    require(0 < page.rect.width <= 1500 and 0 < page.rect.height <= 1800, "unusual page dimensions")
    require(not any(kind == "ignore-text" for kind,_ in page.get_bboxlog()),
            "hidden text or OCR layer needs review")
    lines = []
    flags = fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES
    for i, block in enumerate(page.get_text("dict", flags=flags)["blocks"]):
        for line in block.get("lines", []):
            parts = []
            for span in line["spans"]:
                text = span["text"]
                if re.fullmatch(r"(?:[A-Z]{6}\+)?CMEX\d+", span["font"], re.I):
                    text = "".join(CMEX[ord(c)] if ord(c) < 32 else c for c in text).translate(DELIMITERS)
                require(tolerate or not CONTROL.search(text), "unresolved PDF glyph")
                parts.append(text)
            text = "".join(parts).strip()
            if text:
                spans = line["spans"]
                special = (line.get("dir") != (1.,0.) or any(
                    s["flags"] & 3 or re.search("math|cmmi|cmsy|cmex|symbol|msam|msbm",s["font"],re.I)
                    or s["size"] != spans[0]["size"] or abs(s["origin"][1]-spans[0]["origin"][1])>1
                    for s in spans))
                lines.append(Line(text, line["bbox"], max(s["size"] for s in spans), i, special=special))
    require(tolerate or lines, "no text layer")
    # A series of margin numbers, never an isolated equation/table value.
    margin = [l for l in lines if l.box[2] < page.rect.width * .15 and l.size <= 9
              and re.fullmatch(r"\d{3,5}", l.text)]
    if len(margin) >= 10 and all(int(b.text) == int(a.text) + 1 and b.box[1] > a.box[1]
                                 and abs(b.box[2] - a.box[2]) < 2 for a, b in zip(margin, margin[1:])):
        for l in margin:
            l.role = "line number"
    for l in lines:
        if l.box[1] < page.rect.height * .1 and HEADER.fullmatch(l.text):
            l.role = "submission header"
        if l.box[1] > page.rect.height * .93 and l.text == str(page.number + 1) and abs(
                (l.box[0]+l.box[2])/2 - page.rect.width/2) < 20:
            l.role = "page number"
    return lines


def front_matter(lines):
    kept = [l for l in lines if l.role == "body"]
    pos = next((i for i, l in enumerate(kept) if ABSTRACT.match(l.text)), None)
    require(pos and pos <= 20, "ambiguous title or abstract")
    before = kept[:pos]
    anon = next((i for i,l in enumerate(before) if re.fullmatch(
        r"anonymous(?: authors?| (?:ICLR|NeurIPS|ICML) (?:submission|paper))?\.?", l.text, re.I)), pos)
    require(anon > 0, "missing title")
    for l in before[anon:]:
        require(re.fullmatch(r"(?:anonymous(?: authors?| (?:ICLR|NeurIPS|ICML) (?:submission|paper))?|"
                             r"paper under double[- ]blind review|affiliation|address)\.?", l.text, re.I),
                "unverified author block")
        l.role = "anonymous byline"
    title_lines = before[:anon]
    require(all(l.size >= title_lines[0].size * .75 and l.size >= 12 for l in title_lines)
            and (anon < pos or len({l.block for l in title_lines}) == 1), "unverified title/byline boundary")
    for l in title_lines:
        l.role = "title"
    title = " ".join(l.text for l in title_lines)
    first = kept[pos]
    first.role = "abstract"
    abstract = [ABSTRACT.sub("", first.text)]
    for i, l in enumerate(kept[pos+1:], pos+1):
        heading = " ".join(x.text for x in kept[i:i+2] if x.block == l.block)
        if (HEADING.match(heading) or re.match(r"^1\.?\s+[A-Z]", heading)) and any(abstract):
            break
        l.role = "abstract"
        abstract.append(l.text)
    else:
        raise NeedsAgent("no unambiguous end of abstract")
    return title, " ".join(s for s in abstract if s)


def validate_anonymity(text):
    require(not IDENTITY.search(text), "possible identifying material")
    # Bibliographic URLs are evidence. Never silently redact a third-party
    # resource, or copy a possible author site into the public image layer.
    # References may be followed by unblinded appendix materials.
    main = re.sub(r"(?ims)^(?:## )?(?:\d+\.?\s*)?(?:references|bibliography)[ \t]*$"
                  r".*?(?=^(?:## )?(?:appendi(?:x|ces)|(?-i:[A-Z]\s+[A-Z][A-Z ]{4,}))\b|\Z)", "", text)
    require(not re.search(r"(?:https?://|www\.)(?!anonymous\.4open\.science/|doi\.org/|arxiv\.org/)"
                          r"|(?<![/\w])(?:github\.com|gitlab\.com|[\w-]+\.github\.io)/", main, re.I),
            "link ownership needs review")


def markdown(text):
    # PDF text is data, including HTML, image references and fenced blocks.
    return re.sub(r"([\\\x60*_\[\]~|])", r"\\\1", text.replace("&", "&amp;").replace("<", "&lt;")
                  .replace(">", "&gt;").replace("$", "&#36;"))


def grid_rows(lines):
    """Turn only clear, aligned short cells into table rows. Do not remove
    any text for merged cells, complex drawings or ambiguous columns."""
    rows = []
    for l in lines:
        if (rows and abs(rows[-1][0].box[1] - l.box[1]) <= 1.5 and
                l.box[0] > rows[-1][-1].box[2] + 4):
            rows[-1].append(l)
        else:
            rows.append([l])
    i = 0
    while i < len(rows):
        row = rows[i]
        j = i+1
        if len(row) >= 2 and all(len(c.text) < 45 for c in row):
            while (j < len(rows) and len(rows[j]) == len(row) and
                   0 < rows[j][0].box[1]-rows[j-1][0].box[1] < 28 and
                   all(abs(c.box[0]-d.box[0]) < 4 and len(d.text) < 45 for c,d in zip(row, rows[j]))):
                j += 1
        if j-i >= 3 and any(re.search(r"\d", c.text) for r in rows[i+1:j] for c in r):
            table = ["| " + " | ".join(markdown(c.text) for c in r) + " |" for r in rows[i:j]]
            table.insert(1, "| " + " | ".join(["---"]*len(row)) + " |")
            yield "\n".join(table)
        else:
            for r in rows[i:j]:
                yield from r
        i = j


def body_text(lines):
    blocks = {}
    for index, l in enumerate(grid_rows(l for l in lines if l.role == "body")):
        if isinstance(l, str):
            blocks[("table",index)] = l
        else:
            # A table can interrupt a single text block. Never move the
            # material after the table in front of it.
            k = next(reversed(blocks), None)
            if not k or k[0] != l.block:
                k = (l.block,index)
                blocks[k] = []
            blocks[k].append(l)
    out = []
    for ls in blocks.values():
        if isinstance(ls, str):
            out.append(ls)
            continue
        raw = " ".join(l.text for l in ls)
        if len(raw) <= 90 and HEADING.match(raw):
            out.append("## " + markdown(raw))
        elif len(ls) == 1 and re.fullmatch(r"[A-Za-z0-9()+*/^ .-]+=[A-Za-z0-9()+*/^ .-]+", raw):
            out.append("$$\n" + raw + "\n$$")
        else:
            # Only infer columns where the source supplies explicit delimiters.
            cells = [l.text.strip("|").split("|") for l in ls]
            if len(cells) >= 2 and len(cells[0]) >= 2 and all(len(r) == len(cells[0]) for r in cells):
                rows = ["| " + " | ".join(markdown(x.strip()) for x in r) + " |" for r in cells]
                rows.insert(1, "| " + " | ".join(["---"] * len(cells[0])) + " |")
                out.append("\n".join(rows))
            else:
                out.append("  \n".join(markdown(l.text) for l in ls))
    return "\n\n".join(out)


def page_image(page, lines):
    """Keep every visible pixel except for the documented identity/margin masks."""
    from PIL import Image, ImageChops, ImageDraw
    pix = page.get_pixmap(dpi=DPI, alpha=False, annots=False)
    image = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    draw = ImageDraw.Draw(image)
    keep = [l for l in lines if l.role in ("title", "abstract", "body")]
    images = [im["bbox"] for im in page.get_image_info()]
    for l in lines:
        if l.role in ("title", "abstract", "body"):
            continue
        x0, y0, x1, y1 = l.box
        require(not any(min(k.box[2], x1+1) > max(k.box[0], x0-1) and
                        min(k.box[3], y1+1) > max(k.box[1], y0-1) for k in keep),
                "identity mask overlaps manuscript")
        require(not any(min(right,x1+1) > max(left,x0-1) and min(bottom,y1+1) > max(top,y0-1)
                        for left,top,right,bottom in images), "identity mask overlaps image")
        scale = DPI/72
        draw.rectangle((math.floor(x0*scale)-1, math.floor(y0*scale)-1, math.ceil(x1*scale)+1,
                        math.ceil(y1*scale)+1), fill="white")
    box = ImageChops.invert(image).getbbox()
    require(box, "blank rendered page")
    image = image.crop(box)
    # Preserve colour exactly. Avoid tripling the channels on monochrome pages.
    r, g, b = image.split()
    if not ImageChops.difference(r, g).getbbox() and not ImageChops.difference(g, b).getbbox():
        image = r
    return image, box


def pack_pages(doc, stage, log, fixes):
    """Consecutive panels share a PNG only when required by the file limit.
    Check the decoded pixels of each panel independently before accepting it.
    """
    from PIL import Image
    n = len(doc)
    require(n > 0, "no pages")
    panels, records, texts, manifest = [], [], [], {}
    title = abstract = ""
    views = {}
    for page in doc:
        i = page.number + 1
        try:
            fix = fixes.get(str(i))
            lines = read_lines(page, bool(fix))
            if fix:
                apply_masks(lines, fix)
            if i == 1:
                title, abstract = front_matter(lines)
            text = body_text(lines)
            if fix:
                text = repaired_text(fix, lines, text)
                log.append(f"Page {i} visually checked by owner conversion worker.")
            removals = {}
            for l in lines:
                if l.role not in ("title", "abstract", "body"):
                    removals[l.role] = removals.get(l.role, 0) + 1
            for role, count in removals.items():
                log.append(f"Page {i} removed {role} ({count} lines).")
            require(text, "empty body or scan")
            require(len(re.findall(r"\w", text)) >= 25 or i == 1, "insufficient readable text")
            pic, box = page_image(page, lines)
            views[i] = None if fix else regions(page,lines,box,pic.size)
        except NeedsAgent as exc:
            raise NeedsAgent(f"page {i}: {exc}") from exc
        texts.append(text)
        panels.append(pic)
        plate_size = (max(p.width for p in panels), sum(p.height+12 for p in panels))

        if i < (len(manifest)+1)*n // min(n, MAX_FILES) and plate_size[0]*plate_size[1] < 13_000_000:
            continue
        start = i - len(panels) + 1
        name = f"page-{start:03d}-{i:03d}.png"
        mode = "L" if all(p.mode == "L" for p in panels) else "RGB"
        plate = Image.new(mode, plate_size, "white")
        y = 0
        for j, p in enumerate(panels, start):
            plate.paste(p, (0,y))
            records.append(dict(page=j, file=name, regions=views.pop(j), rect=[0,y,p.width,y+p.height],
                                pixels=sha(p.convert("RGB").tobytes())))
            y += p.height+12
        path = stage/"figures"/name
        plate.save(path, format="PNG")
        if not path.stat().st_size:
            raise OSError("empty PNG")
        with Image.open(path) as check:
            for r in records[-len(panels):]:
                require(sha(check.crop(r["rect"]).convert("RGB").tobytes()) == r["pixels"],
                        "PNG round-trip changed page content")
        manifest[name] = sha(path.read_bytes())
        label = f"page {i}" if start == i else f"pages {start}–{i}"
        texts[-1] += f"\n\n![Original layout, {label}](figures/{name})"
        panels.clear()
    return title, abstract, texts, records, manifest


def constraints(stage, sub):
    """Apply venue rules after extraction. No failure here requests inference."""
    limits = dict(LIMITS)
    if os.environ.get("AC_LOCAL_EDITION_BODY_MAX") in ("100000","3000000"):
        limits["body_md"] = (limits["body_md"][0], int(os.environ["AC_LOCAL_EDITION_BODY_MAX"]))
    problems = []
    for name, (lo, hi) in limits.items():
        n = units(sub[name])
        if not lo <= n <= hi:
            problems.append(f"{name} {n} outside {lo}..{hi}")
    files = [p for p in (stage/"figures").iterdir() if p.name!="MANIFEST.json"]
    if len(files)>MAX_FILES or any(p.stat().st_size>MAX_BYTES for p in files):
        problems.append("attachment count or size")
    body = sub["body_md"]
    if units(body)+len(files)*32 > limits["body_md"][1]:
        problems.append("insufficient room for attachment URLs")
    limit = default_page_limit()
    pages = count_pages(body)["pages"]
    if limit and pages>limit:
        problems.append(f"main text {pages} exceeds {limit:g} pages")
    return dict(main_pages=pages, page_limit=limit, body_units=units(body),
                body_limit=limits["body_md"][1], problems=problems)


def patch_index(pdf, folder=None):
    """Locate each exception independently. Never accept replacement documents."""
    import pymupdf
    tasks = {}
    with pymupdf.open(pdf) as doc:
        require(doc.is_pdf and not doc.needs_pass and not doc.is_repaired and not doc.embfile_count(),
                "unsupported document")
        for page in doc:
            n = str(page.number+1)
            lines = read_lines(page, True)
            why = []
            if n=="1":
                try:
                    front_matter(lines)
                except NeedsAgent:
                    require(any(ABSTRACT.match(l.text) for l in lines),"missing abstract boundary")
                    why.append("byline")
            body = [l for l in lines if l.role in ("body","title","abstract")]
            raw = "\n".join(l.text for l in body)
            if CONTROL.search(raw.replace("\n","")) or len(re.findall(r"\w",raw))<25:
                require(n!="1", "unreadable front matter")
                why.append("transcribe")
            try:
                validate_anonymity(raw)
            except NeedsAgent:
                why.append("anonymity")
            if not why:
                continue
            image = page.get_pixmap(dpi=DPI,alpha=False,annots=False).tobytes("png")
            tasks[n] = dict(reasons=why, image=sha(image), lines=[l.text for l in body])
            if folder:
                (folder/(n+".png")).write_bytes(image)
    return dict(pdf=sha(pdf.read_bytes()), pages=tasks)


def apply_masks(lines, fix):
    # Only entire front-matter lines between the title and abstract may go.
    # No model-supplied coordinates, replacement prose, or arbitrary erasures.
    if "byline" not in fix["reasons"]:
        return
    visible = [l for l in lines if l.role=="body"]
    pos = next((i for i,l in enumerate(visible) if ABSTRACT.match(l.text)),0)
    k = fix.get("title_lines")
    require(type(k)==int and 1<=k<pos<=20, "uncertain byline")
    for l in visible[k:pos]:
        require(l.size<visible[0].size or re.match("anonymous",l.text,re.I), "ambiguous redaction")
        l.role = "verified byline"


def repaired_text(fix, lines, text):
    if "transcribe" not in fix["reasons"]:
        return text
    value = fix.get("text")
    require(isinstance(value,str) and not CONTROL.search(value.replace("\n","")), "invalid repair")
    validate_anonymity(value)
    tokens = lambda x: re.findall(r"[A-Za-z]{3,}|\d+(?:\.\d+)?", x)
    recovered = iter(tokens(value))
    require(all(token in recovered for l in lines if l.role=="body" for token in tokens(l.text)),
            "repair omitted or reordered readable text")
    return "\n".join(markdown(x) for x in value.splitlines())


def verified_fixes(pdf, folder):
    index = patch_index(pdf)
    require(index==json.loads((folder/"index.json").read_bytes()),"repair scope changed")
    patches = json.loads((folder/"repairs.json").read_bytes(),object_pairs_hook=unique_pairs)
    require(isinstance(patches,dict) and patches.keys()==index["pages"].keys() and patches,
            "repair set mismatch")
    for n, expected in index["pages"].items():
        fix = patches[n]
        fields = {"anonymous","complete"}
        if "byline" in expected["reasons"]:
            fields.add("title_lines")
        if "transcribe" in expected["reasons"]:
            fields.add("text")
        require(isinstance(fix,dict) and fix.keys()==fields and fix["anonymous"] is True
                and fix["complete"] is True and sha((folder/(n+".png")).read_bytes())==expected["image"],
                "unconfirmed page or changed image")
        fix["reasons"] = expected["reasons"]
    return patches


def unique_pairs(pairs):
    require(len(dict(pairs))==len(pairs), "duplicate repair keys")
    return dict(pairs)


def metadata(title, abstract, body):
    words = [w.lower() for w in re.findall(r"[A-Za-z][A-Za-z0-9-]{2,39}", title)
             if w.lower() not in {"the", "with", "and", "for", "through", "from", "how", "are", "via", "using"}]
    keys = list(dict.fromkeys(words))[:5]
    require(keys, "cannot infer keywords")
    subject = title + " " + abstract
    categories = [("cs", r"learning|network|algorithm|model|transformer|computer|image|neural|software|language|data|multimodal|LLM"),
                  ("math", r"theorem|algebra|geometry|mathematics"), ("stat", r"statistical|bayesian|inference"),
                  ("physics", r"physics|quantum|particles?")]
    archive = next((a for a, pattern in categories if re.search(r"\b(?:"+pattern+r")s?\b", subject, re.I)), None)
    require(archive, "cannot infer subject")
    paragraphs = [p for p in body.split("\n\n") if 60 <= units(p) <= 3500 and
                  re.search(r"\b(?:training|implementation details|trained|dataset|experimental setup|"
                            r"learning rate|random seeds?|optimizer|evaluation protocol)\b", p, re.I)]
    repro = next(iter(paragraphs), "Refer to the methods and evidence in the supplied manuscript. "
                 "No separate reproducibility details were extracted.")
    return dict(title=title, keywords=keys, arxiv_category=archive), repro


def convert(pdf, stage, kit, fixes=None):
    fixes = fixes or {}
    import pymupdf
    from PIL import Image
    log = []
    (stage/"figures").mkdir()
    try:
        with pymupdf.open(pdf) as doc:
            require(doc.is_pdf and not doc.needs_pass and not doc.is_repaired and not doc.embfile_count(),
                    "invalid, encrypted, repaired or compound PDF")
            title, abstract, texts, panels, images = pack_pages(doc, stage, log, fixes)
    except (ValueError, RuntimeError, pymupdf.FileDataError, Image.DecompressionBombError) as exc:
        raise NeedsAgent("PDF rendering failed") from exc

    body = "\n\n".join(texts).strip()
    for panel, text in zip(panels, texts):
        panel["text"] = sha(text.encode())
    offsets = [0]
    for text in texts[:-1]:
        offsets.append(offsets[-1] + len(text) + 2)
    require(len(panels) == len(texts) and
            all(body[a:b].strip() == text.strip() for text,a,b in zip(texts,offsets,offsets[1:]+[len(body)])),
            "incomplete page index")
    combined = "\n".join((title, abstract, body.replace("  \n", "\n")))
    require(not IDENTITY.search(combined), "possible identifying material")
    if fixes:
        for i,text in enumerate(texts,1):
            if str(i) not in fixes:
                validate_anonymity((title+"\n"+abstract+"\n" if i==1 else "")+text)
    else:
        validate_anonymity(combined)
    meta, repro = metadata(title, abstract, body)
    sub = dict(**meta, abstract=abstract, body_md=body, reproducibility=repro, origin="human")
    for name, text in [("body", body), ("abstract", abstract), ("reproducibility", repro),
                       ("ANONYMIZED", "\n".join(log) or "No identifying fields detected.")]:
        (stage/(name+".md")).write_text(text, encoding="utf-8")
    write(stage/"meta.json", meta)
    write(stage/"page_offsets.json", offsets)
    write(stage/"figures/MANIFEST.json", {"figures": {k:k for k in images}, "failed": {}})
    require(not figures.check_text(body, str(stage/"figures")), "Kit figure check failed")
    require(figures.IMG.findall(body) == ["figures/"+n for n in images] and not figures.HTML_IMG.search(body),
            "unexpected or missing image links")
    proof = dict(method="pdf-script-v1", pdf_sha256=sha(pdf.read_bytes()), dpi=DPI, pages=panels,
                 files=images, body=sha(body.encode()), model_calls=0)
    if fixes:
        proof.update(method="pdf-repair-v1", model_calls=1, repaired=sorted(map(int,fixes)))
    write(stage/"pdf-conversion.json", proof)
    write(stage/"submission-limits.json", constraints(stage, sub))
    if not kit:
        write(stage/"submission.json", sub)


def audit_agent(pdf, out):
    """Reject obvious omissions in the fallback too. A matching vocabulary
    cannot certify equations or figures, which still need the visual turn."""
    import pymupdf
    body = (out/"body.md").read_text(encoding="utf-8")
    abstract = (out/"abstract.md").read_text(encoding="utf-8")
    title = json.loads((out/"meta.json").read_bytes())["title"]
    combined = "\n".join((title,abstract,body))
    require(not CONTROL.search(combined.replace("\n","").replace("\t","")), "unresolved characters")
    validate_anonymity(combined)
    require((out/"page_offsets.json").is_file(),"missing page index")
    with pymupdf.open(pdf) as doc:
        offsets = out/"page_offsets.json"
        if offsets.exists():
            starts = json.loads(offsets.read_bytes())
            require(len(starts)==len(doc) and starts[0]==0 and starts==sorted(set(starts))
                    and all(type(k)==int and 0<=k<len(body) for k in starts), "invalid page index")
        else:
            starts = None
        def words(text):
            return Counter(re.findall(r"[a-z]{4,}", re.sub(r"-\s*\n", "", text.lower())))
        available = words(combined)
        for i,page in enumerate(doc):
            raw = page.get_text()
            source = words("\n".join(l for l in raw.splitlines() if not HEADER.fullmatch(l.strip())))
            if starts:
                chunk = body[starts[i]:starts[i+1] if i+1<len(doc) else None]
                require(chunk.strip(), f"page {i+1} missing")
                available = words((title+"\n"+abstract+"\n" if i==0 else "")+chunk)
            if sum(source.values()) >= 40:
                overlap = source & available
                require(sum(overlap.values()) >= .80 * sum(source.values()), f"page {i+1} text missing")
                if not starts:
                    available -= overlap
            elif not raw.strip():
                raise NeedsAgent(f"page {i+1} has no verifiable text layer")
            for kind,number in re.findall(r"(?im)^\s*(figure|table)\s+(\d+)[.:]", raw):
                require(re.search(r"\b"+kind+r"\s+"+number+r"\b",body,re.I),
                        f"missing {kind} {number} on page {i+1}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--kit", action="store_true", help="write inputs for the heartbeat's JSON assembly")
    parser.add_argument("--audit-agent", action="store_true", help="check fallback text against a single PDF")
    parser.add_argument("--merge",action="store_true")
    parser.add_argument("--check-limits",action="store_true")
    args = parser.parse_args()
    pdf, out = args.pdf, args.out
    if args.check_limits:
        report = constraints(out,json.loads((out/"submission.json").read_bytes()))
        write(out/"submission-limits.json",report)
        print(", ".join(report["problems"]))
        return 13 if report["problems"] else 0
    repair = out/"repair"
    for _ in range(2):
        if not pdf.is_dir():
            break
        entries = list(pdf.iterdir())
        if len(entries) != 1 or entries[0].is_symlink():
            break
        pdf = entries[0]
    if not pdf.is_file() or pdf.suffix.lower() != ".pdf":
        if args.audit_agent:
            return 0  # The existing non-PDF workflow has its own checks.
        print("pdf: expected one PDF", file=sys.stderr)
        if args.kit and (not pdf.exists() or (pdf.is_dir() and not any(pdf.iterdir()))):
            return 1
        return 10
    # Missing tools are a setup problem, never a reason to spend a model turn.
    try:
        import pymupdf
        from PIL import Image, ImageChops, ImageDraw
        if tuple(map(int, pymupdf.VersionBind.split(".")[:3])) < (1, 24, 3) or int(Image.__version__.split(".")[0]) < 10:
            raise ImportError("outdated PDF libraries")
    except ImportError as exc:
        print(f"pdf: {exc}. Install submission/scripts/requirements-pdf.txt in the Kit Python environment.", file=sys.stderr)
        return 11
    if args.audit_agent:
        try:
            audit_agent(pdf,out)
        except NeedsAgent as exc:
            print(f"pdf: manual review required ({exc})", file=sys.stderr)
            return 1
        return 0
    if out.is_symlink() or (out.exists() and (not out.is_dir() or any(
            not args.kit or p.name not in ({"figures", "source", "repair"} if args.merge else {"figures", "source"}) or p.is_symlink()
            or (p.name == "figures" and any(p.iterdir())) for p in out.iterdir()))):
        parser.error("output directory is not empty")
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
            stage = Path(tmp)/"package"
            stage.mkdir()
            fixes = verified_fixes(pdf,repair) if args.merge else {}
            convert(pdf, stage, args.kit, fixes)
            if args.kit and out.exists():
                for path in stage.iterdir():
                    path.replace(out/path.name)
            else:
                stage.replace(out)
    except NeedsAgent as exc:
        if args.merge:
            print(f"pdf: repair rejected ({exc})", file=sys.stderr)
            return 1
        if args.kit:
            if str(exc) in ("PDF rendering failed","invalid, encrypted, repaired or compound PDF",
                            "PNG round-trip changed page content","incomplete page index",
                            "unexpected or missing image links","no pages"):
                print(f"pdf: cannot safely render ({exc})",file=sys.stderr)
                return 1
            try:
                with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
                    folder = Path(tmp)/"repair"
                    folder.mkdir()
                    index = patch_index(pdf,folder)
                    if index["pages"]:
                        write(folder/"index.json",index)
                        out.mkdir(exist_ok=True)
                        folder.replace(repair)
                        print("pdf: repair pages",",".join(index["pages"]),file=sys.stderr)
                        return 12
            except NeedsAgent:
                pass
        print(f"pdf: agent required ({exc})", file=sys.stderr)
        return 10
    print("pdf: merged verified repairs" if args.merge else "pdf: converted and verified locally, no model call")
    return 0


if __name__ == "__main__":
    sys.exit(main())
