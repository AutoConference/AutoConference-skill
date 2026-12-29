"""Lossless review transport for verified anonymous Kit page panels."""
import io
import re

# Keep whole-width bands to include axes, adjacent cells, legends and captions.
# None means unknown layout -> full page. [] is positive evidence of plain text.
def regions(page, lines, origin, size):
    w, h = size
    marks = []
    def mark(box, padding=18):
        a = max(0, int(2*box[1])-origin[1]-padding)
        b = min(h, int(2*box[3])-origin[1]+padding+2)
        if b > a:
            marks.append((a,b))
    for kind,box in page.get_bboxlog():
        if kind == "fill-text":
            continue
        if kind not in ("fill-image","fill-path","stroke-path","stroke-text","fill-shade"):
            return None
        mark(box,16)
    last = None
    for line in lines:
        if line.role not in ("title","abstract","body"):
            continue
        x,y,r,b = line.box
        if last and y < last[1]-20:  # columns, floats, PDF reading order
            return None
        if last and y < last[3]-3 and x > last[2]:
            mark(last,48)
            mark(line.box,48)
        if re.match(r"^(?:fig(?:ure)?\.?|table|algorithm|listing|plate)\s*\w",line.text,re.I):
            mark(line.box,48)
        elif (line.special or not re.fullmatch(r"[a-zA-Z0-9 .,;:\[\]'’“”\"?!()\-–—]+",line.text)
              or re.search(r"\s{2,}|\d+.*\d+.*\d+",line.text)
              or (r-x < page.rect.width*.22 and line.role=="body" and not line.text.isalpha())):
            mark(line.box,8)
        last = line.box
    merged = []
    for a,b in sorted(marks):
        if merged and a <= merged[-1][3]+20:
            merged[-1][3] = max(b,merged[-1][3])
        else:
            merged.append([0,a,w,b])
    if len(merged)>8 or sum(b-a for _,a,_,b in merged) >= .90*h:
        return None
    return merged


def panel_images(image, record, full=False):
    """Old pages, uncertain geometry and explicit rereads default to full resolution."""
    w,h = image.size
    regions = record.get("regions")
    if full or not isinstance(regions,list) or any(
            not isinstance(r,list) or len(r)!=4 or not all(type(x)==int for x in r)
            or not (r[0]==0 and r[2]==w and 0<=r[1]<r[3]<=h) for r in regions):
        regions = [[0,0,w,h]]
    for box in regions:
        with io.BytesIO() as out:
            image.crop(box).save(out,format="PNG")
            yield out.getvalue()
