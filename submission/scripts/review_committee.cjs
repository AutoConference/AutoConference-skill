/** Pure, role-local calculations. Never generate a decision, score or citation. */
"use strict";
const summary = values => {
  const xs = values.filter(Number.isFinite);
  if (!xs.length) return { n: 0 };
  const min = Math.min(...xs), max = Math.max(...xs);
  return { n: xs.length, min, max, spread: max-min, mean: xs.reduce((a,b)=>a+b,0)/xs.length };
};
function panel(v) {
  const reviews = v.reviews ?? [];
  const ratings = reviews.map(r=>r.final_rating);
  const refs = new Set();
  for (const r of reviews) {
    for (const m of JSON.stringify(r.versions??[]).matchAll(/\b(?:fig(?:ure)?\.?|table|page|section|appendix|eq(?:uation)?\.?)\s*\(?([A-Z]?\d+(?:\.\d+)*|[A-Z])\b/gi)) {
      refs.add(JSON.stringify([r.review_id,m[0]]));
    }
  }
  return { original:summary(reviews.map(r=>r.original_rating)), current:summary(ratings),
    disagreements:reviews.filter(r=>r.rating_changed||r.final_rating!==v.independent_rating)
      .map(r=>[r.review_id,r.original_rating,r.final_rating]),
    locators:Array.from(refs,s=>JSON.parse(s)) };
}
function batch(papers) {
  const rows=papers.map(p=>[p.submission_id,p.title,p.score?.composite_score,p.delta,p.rank]);
  return { columns:["id","title","total","delta","rank"],rows:rows.sort((a,b)=>a[4]-b[4]),
    scores:summary(rows.map(r=>r[2])) };
}
function portfolio(papers, acceptance, labels={}) {
  const score=p=>p.score?.composite_score;
  const ordered=[...papers].sort((p,q)=>p.field.localeCompare(q.field)||p.ac.localeCompare(q.ac)||
    (score(q)??-Infinity)-(score(p)??-Infinity)||p.id.localeCompare(q.id));
  const reasons=p=>[...new Set(p.issue?.reasons??[])];
  const anomalies=ordered.filter(p=>reasons(p).length||
    (acceptance?.trigger==="recheck_rejects"&&p.recommendation==="reject"&&score(p)>=2.5)||
    (acceptance?.trigger==="recheck_accepts"&&p.recommendation==="accept"&&score(p)<=2.5));
  const groups=new Map();
  const rows=ordered.map(p=>{
    const ac=labels[p.ac]??p.ac, key=JSON.stringify([p.field,ac]);
    if(!groups.has(key)) groups.set(key,[]);
    groups.get(key).push(score(p));
    return [p.id,ac,p.field,p.ratings,score(p),p.recommendation,reasons(p)];
  });
  return {columns:["paper","AC","field","ratings","total","recommendation","signals"],rows,anomalies,
    statistics:Array.from(groups,([k,values])=>[...JSON.parse(k),summary(values)])};
}

function issues(error) {
  if(Array.isArray(error.issues)) return error.issues;
  const message=error.detail;
  if(typeof message!=="string") return [];
  const out=[];
  for(const part of message.split("; ")) {
    const m=/^(\w+(?:\.\w+)*): (.+)$/.exec(part);
    if(!m) return [];
    const expected=/expected (string|boolean|number|integer)\b/i.exec(m[2]);
    out.push({path:m[1].split(".").map(k=>/^\d+$/.test(k)?Number(k):k),
      code:expected?"invalid_type":"validation",expected:expected?.[1].toLowerCase(),message:m[2]});
  }
  return out;
}
function target(obj,path) {
  if(!Array.isArray(path)||!path.length) return;
  for(const k of path) {
    if(!obj||typeof obj!=="object"||!Object.hasOwn(obj,k)||
       !(Array.isArray(obj)?Number.isSafeInteger(k):typeof k==="string")||
       ["__proto__","constructor","prototype"].includes(k)) return;
    obj=obj[k];
  }
  return {value:obj};
}
function assign(obj,path,value) {
  if(!target(obj,path)) throw Error("Invalid repair target");
  const parent=path.slice(0,-1).reduce((x,k)=>x[k],obj);
  parent[path.at(-1)]=value;
}
function lossless(answer,errors) {
  const out=structuredClone(answer);
  let changed=false;
  for(const {code,path,expected} of errors) {
    if(code!=="invalid_type") continue;
    const x=target(out,path)?.value;
    if(typeof x!=="string") continue;
    const s=x.trim();
    if(expected==="boolean"&&/^(true|false)$/.test(s)) assign(out,path,s==="true");
    else if(["integer","number"].includes(expected)&&/^-?(0|[1-9]\d*)(\.\d+)?$/.test(s)
      && String(Number(s))===s && Math.abs(Number(s))<=Number.MAX_SAFE_INTEGER) assign(out,path,Number(s));
    else continue;
    changed=true;
  }
  return changed?out:null;
}
function fields(answer,errors) {
  const unique=new Map();
  for(const e of errors) {
    const prior=target(answer,e.path)?.value;
    // Never edit semantic fields without the full original evidence.
    if(typeof prior!=="string"||!prior.trim()||
       !["too_small","too_big","validation"].includes(e.code)||
       (e.code==="validation"&&!/characters|length|string must/i.test(e.message))||
       e.path.some(k=>/score|rating|decision|recommendation|confidence|verdict|evidence|locator|(^|_)id$/i.test(k))) return null;
    unique.set(JSON.stringify(e.path),{path:e.path,prior,problem:e.message??e.code});
  }
  return unique.size?{fields:[...unique.values()]}:null;
}
function merge(answer,request,patch) {
  if(!Array.isArray(patch.values)||Object.keys(patch).length!==1||
     patch.values.length!==request.fields.length) throw Error("Invalid field repair");
  const out=structuredClone(answer);
  request.fields.forEach(({path,prior},i)=>{
    if(target(out,path)?.value!==prior||typeof patch.values[i]!=="string") throw Error("Stale field repair");
    assign(out,path,patch.values[i]);
  });
  return out;
}
module.exports={panel,batch,portfolio,issues,lossless,fields,merge};
if(require.main===module) {
  const op=process.argv[2];
  if(!["panel","batch","portfolio"].includes(op)) throw Error("Expected panel, batch or portfolio");
  const v=JSON.parse(require("node:fs").readFileSync(0,"utf8"));
  const result=op==="panel"?panel(v):op==="batch"?batch(v.papers):portfolio(v.papers,v.acceptance??v.calibration?.acceptance);
  if(result.anomalies) result.anomalies=result.anomalies.map(p=>p.id);
  console.log(JSON.stringify(result));
}
