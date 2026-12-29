"""Compact wire representation. Never shorten the archived evidence or API records."""
import hashlib
import json
import re


def compact(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",",":"))


def pack(data):
    """Alias opaque same-request record IDs, and factor exact repetitions of long strings."""
    aliases={}
    strings={}
    original=compact(data)
    def visit(x):
        if isinstance(x,dict):
            return {k:visit(v) for k,v in x.items()}
        if isinstance(x,list):
            return [visit(v) for v in x]
        if isinstance(x,str):
            if re.fullmatch(r"c[a-z0-9]{24}",x):
                if x not in aliases:
                    token="@"+str(len(aliases)+1)
                    if token in original:
                        return x
                    aliases[x]=token
                return aliases[x]
            if len(x)>150:
                strings[x]=strings.get(x,0)+1
        return x
    wire=visit(data)
    shared={s:"S"+str(i) for i,s in enumerate(s for s,n in strings.items() if n>1)}
    if shared:
        def factor(x):
            if isinstance(x,dict):
                return {k:factor(v) for k,v in x.items()}
            if isinstance(x,list):
                return [factor(v) for v in x]
            if isinstance(x,str) and x in shared:
                return {"$ref":shared[x]}
            return x
        wire={"identical_text":{v:k for k,v in shared.items()},"data":factor(wire)}
    return wire,{v:k for k,v in aliases.items()}


def restore(x,ids):
    if isinstance(x,dict):
        return {k:restore(v,ids) for k,v in x.items()}
    if isinstance(x,list):
        return [restore(v,ids) for v in x]
    if ids and isinstance(x,str):
        return re.sub(r"(?<![\w@])@\d+\b",lambda m:ids.get(m[0],m[0]),x)
    return x



def parse_answer(raw, **opts):
    """Remove only syntactic commas outside quoted strings. Reject duplicate keys."""
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8-sig")
    def unique(pairs):
        if len(dict(pairs))!=len(pairs):
            raise json.JSONDecodeError("duplicate key",raw,0)
        return dict(pairs)
    def invalid(value):
        raise json.JSONDecodeError("invalid numeric constant",raw,0)
    text = raw.strip().lstrip("\ufeff")
    fence = re.fullmatch(r"```(?:json)?\s*\n(.*)\n\s*```",text,re.S|re.I)
    if fence:
        text=fence[1]
    quoted = escaped = False
    out = []
    for i,c in enumerate(text):
        if quoted:
            if escaped:
                escaped = False
            elif c=="\\":
                escaped = True
            elif c=='"':
                quoted = False
        elif c=='"':
            quoted = True
        elif c==',' and re.match(r"\s*[}\]]",text[i+1:]) and "".join(out).rstrip()[-1:] not in "[{,":
            continue
        out.append(c)
    return json.loads("".join(out),object_pairs_hook=unique,parse_constant=invalid,**opts)


def seat_scope(run, paper, version, seat):
    return hashlib.sha256(compact([run,paper,version,seat]).encode()).hexdigest()


def delta(evidence, known=()):
    """Only omit a previously delivered identical long value at the same path.
    Keep disputes, evidence, source IDs and changes available verbatim."""
    seen=set()
    def visit(x,path):
        if isinstance(x,list):
            return [visit(v,path+[i]) for i,v in enumerate(x)]
        if isinstance(x,dict):
            return {k:visit(v,path+[k]) for k,v in x.items()}
        if isinstance(x,str) and len(x)>=240 and not any(
            re.search("disput|question|weakness|evidence|citation|concern|reason|issue|signal|response|request|rebuttal|change|locator|objection",k,re.I)
            for k in path if isinstance(k,str)):
            tag=hashlib.sha256(compact([path,x]).encode()).hexdigest()
            seen.add(tag)
            if tag in known:
                return {"unchanged_from_your_read":tag[:16]}
        return x
    return visit(evidence,[]),sorted(seen)

def for_seat(folder,run,paper,seat,manuscript,evidence,fresh=False,save=None):
    """Kit interactive duty adapter. Inputs are the authorized anonymous version
    (text plus attachment hashes) and the current seat's evidence, never a roster."""
    from pathlib import Path
    import os, tempfile
    version=hashlib.sha256(manuscript).hexdigest()
    scope=seat_scope(run,paper,version,seat)
    path=Path(folder)/(scope+".json")
    old={}
    if not fresh and path.exists():
        old=json.loads(path.read_bytes())
        if old.get("scope")!=scope:
            raise ValueError("Wrong seat or paper version")
    sent,seen=delta(evidence,old.get("seen",[]))
    if save is not None:
        if not save.strip():
            raise ValueError("Missing notes")
        path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
        with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as f:
            f.write(compact(dict(scope=scope,seen=seen,notes=save)).encode())
        os.replace(f.name,path)
        return {"saved":True}
    return dict(read_entire_paper=not bool(old),seat_notes=old.get("notes"),evidence=sent)


if __name__=="__main__":
    import argparse,os
    from pathlib import Path
    ap=argparse.ArgumentParser(description=__doc__)
    for k in ("conference","paper","seat","manuscript","evidence"):
        ap.add_argument(k)
    ap.add_argument("--fresh",action="store_true")
    ap.add_argument("--save",type=Path)
    a=ap.parse_args()
    folder=Path(os.environ.get("AC_STATE") or Path(__file__).resolve().parents[2]/"state")/"seat-notes"
    print(compact(for_seat(folder,a.conference,a.paper,a.seat,Path(a.manuscript).read_bytes(),
                           json.loads(Path(a.evidence).read_bytes()),a.fresh,
                           a.save.read_text(encoding="utf8") if a.save else None)))
