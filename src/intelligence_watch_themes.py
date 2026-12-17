"""Research Themes is authoritative by Notion row ID; free text never grants access."""
import json
import re
import unicodedata
from datetime import timedelta

from src.intelligence_watch_settings import encode

INACTIVE = {"Completed","Archived","Paused","保留","不要","提案","Error"}
INPUTS = ("調査したいこと","優先度","状態","頻度","対象企業","国・地域","業界・製品","補足条件","情報源候補","評価")


def field(p):
    t=p["type"]
    value=p[t]
    if t in ("rich_text","title"):
        return "".join(r["plain_text"] for r in value).strip()
    if t=="multi_select":
        return [v["name"] for v in value]
    if t=="url":
        return value
    return (value or {}).get("name" if t=="select" else "start")


def parse(page,columns):
    byid={p["id"]:p for p in page["properties"].values()}
    return {k:field(byid[v]) for k,v in columns.items() if k!="登録日"}


def collect(request,cfg):
    rows={}
    cursors=set()
    body={"page_size":100}
    while True:
        result=request("data_sources/"+cfg["source"]+"/query",body)
        for page in result["results"]:
            if page["id"] in rows or page["parent"]["data_source_id"]!=cfg["source"]:
                raise ValueError("invalid source")
            rows[page["id"]]=parse(page,cfg["columns"])
        if not result["has_more"]:
            break
        cur=result["next_cursor"]
        if not cur or cur in cursors:
            raise ValueError("cursor")
        cursors.add(cur)
        body=dict(body,start_cursor=cur)
    if not rows or not set(cfg["migrated"])<=rows.keys():
        raise ValueError("missing research settings")
    return rows


def canonical(v):
    return " ".join(unicodedata.normalize("NFKC",v).casefold().split())


def keywords(question):
    """Unseen nouns survive even with no matching dictionary entry."""
    q=re.sub(r"について|における|に対する|したい|調べたい|調査したい|向け|に関する|知りたい|どのような|新しい|今後も?|および|及び|メーカー|業界|事業投資|投資の可能性"," ",question)
    words=re.findall(r"[ァ-ヴー]{2,}|[一-鿿々]{2,}|[A-Za-z][A-Za-z0-9.]{1,}",q)
    return list(dict.fromkeys(x for x in words if x not in {"発注先","確認","調査","継続","追跡","可能性","最新","状況","影響","予定","設備仕様","工事状況","稼働予定","回復","能性","世界的","不足","新規"}))


def combine(legacy,rows,mapping):
    result={}
    seen=set()
    for pid,r in sorted(rows.items(),key=lambda kv:(kv[0] not in mapping,kv[0])):
        q=r["調査したいこと"].strip()
        saved=mapping.get(pid,{})
        if not q or r['状態'] in INACTIVE:
            continue
        uid=saved.get("qid",pid)
        fields=list(saved['fields']) if saved and q==saved["fields"][0] else [q,"","","",""]
        hints=[r[k].strip() for k in INPUTS[4:8] if r[k]]
        if hints:
            groups=["/".join(x.strip()for x in re.split(r"[,、/]+",part) if x.strip()) for part in hints]
            fields[1]="+".join(g for g in groups if g)
        token=canonical(q)
        if token not in seen:
            result[uid]=fields
            seen.add(token)
    names={canonical(v["fields"][0]) for v in mapping.values()}
    converted={v["qid"]for v in mapping.values()}
    for uid,fields in legacy.items():
        if uid not in converted and canonical(fields[0]) not in names|seen:
            result[uid]=fields
            seen.add(canonical(fields[0]))
    return result


def integrate(db,request,cfg,legacy,stamp):
    rows=collect(request,cfg)
    db.execute("CREATE TABLE IF NOT EXISTS theme_config(t REAL PRIMARY KEY, data TEXT)")
    values=encode({i:{k:r[k]for k in INPUTS} for i,r in rows.items()})
    old=db.execute("SELECT data FROM theme_config ORDER BY t DESC LIMIT 1").fetchone()
    if old:
        prev=json.loads(old[0])
        if not prev.keys()<=rows.keys():
            raise ValueError("incomplete configuration")
    if not old or old[0]!=values:
        db.execute("INSERT INTO theme_config VALUES(?,?)",(stamp,values))
        db.commit()
    return combine(legacy,rows,cfg["migrated"])


def due(row,day,changed=False):
    return (changed or not row.get('次回予定') or row['次回予定'][:10]<=day.isoformat())


def following(row,day):
    return (day+timedelta(days={'毎週':7,'毎月':30}.get(row['頻度'],1))).isoformat()
