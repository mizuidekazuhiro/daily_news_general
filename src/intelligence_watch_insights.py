"""Evidence keys, comparable observations, and delivery-independent editorial ranking."""
import calendar
from collections import defaultdict
from datetime import date,datetime,timedelta,timezone
from decimal import Decimal
import hashlib
import json
import re

JST=timezone(timedelta(hours=9))


def signature(x):
    return hashlib.sha256(json.dumps(x,sort_keys=True,ensure_ascii=False).encode()).hexdigest()


def fiscal(raw,start=None,end_named=True):
    """Fiscal labels are ambiguous without the issuer's own year convention."""
    m=re.fullmatch(r"\s*(?:Q([1-4])\s*)?FY\s*(\d{2}|\d{4})\s*",raw,re.I)
    if not m or not start or not 1<=start<=12:
        return None
    q,y=m.groups()
    year=int(y)+(2000 if len(y)==2 else 0)-int(end_named and start>1)
    n=year*12+start-1+3*(int(q or 1)-1)
    def first(x):
        return date(x//12,x%12+1,1)
    return [first(n).isoformat(),(first(n+(3 if q else 12))-timedelta(days=1)).isoformat()]


def difference(a,b):
    keys=("metric","population","unit","product","basis","period_type")
    if not all(a.get(k) and a[k]==b.get(k) for k in keys):
        return
    if not all(x.get("period") and x.get("value") is not None and x.get("verified") for x in (a,b)):
        return
    if b["period"]<a["period"] or b["published"]<a["published"]:
        return
    if a["period"]==b["period"] and a.get("edition")=="final" and b.get("edition")=="preliminary":
        return
    delta=Decimal(str(b["value"]))-Decimal(str(a["value"]))
    return dict(change=str(delta),kind="revision" if a["period"]==b["period"] else "period")


def revisions(text,year):
    data={}
    for phase,month,number in re.findall(r"\b(preliminary|final)\s+([A-Za-z]+)\s+[^()]{1,110}\(([\d.]+)\s+million metric tons\)", " ".join(text.split()),re.I):
        if month.title() in calendar.month_name[1:]:
            number_month=list(calendar.month_name).index(month.title())
            data[phase.casefold()]=(number_month,number)
    if "preliminary" not in data:
        return {}
    return {f"{year-int(month>data['preliminary'][0])}-{month:02d}":(phase,int(Decimal(num)*1000000))
            for phase,(month,num) in data.items()}


def paired(title,day):
    """Two explicit values with matching units and bounds. No delta inference from a rate."""
    match=re.fullmatch(r"([^、。]{2,22})[、 ]+(前月|前年同期|前年|前週)(?:の)?([\d,]+)(万トン|トン|億円|円|件|台)から([\d,]+)\4(に|へ)(増加|減少|上昇|低下|増|減)?[。]?",title)
    if not match:
        return
    name,period,x,unit,y,_,direction=match.groups()
    if not all(re.fullmatch(r"\d+|\d{1,3}(?:,\d{3})+",v) for v in (x,y)):
        return
    a,b=(int(v.replace(",","")) for v in (x,y))
    if not max(a,b) or max(a,b)>10**10 or direction and ((direction in ("増加","上昇","増"))!=(b>a) or a==b):
        return
    return dict(population=name,periods=[period,"当期"],unit=unit,data=[["公表値",a,b]],
                basis=day+" 掲載記事の比較値・原文要照合")


def window(db,day,previous,months=1):
    cutoff=day.replace(day=1)
    start=min(cutoff,day-timedelta(days=7),date.fromisoformat(previous) if previous else day)
    return db.execute("""SELECT s.uid,s.day,s.grouping,s.score,s.info,a.received,
        json_extract(a.doc,'$.title'),a.digest,b.hash
        FROM selection s JOIN archive a USING(uid) LEFT JOIN body_store b USING(uid)
        WHERE s.selected=1 AND a.dirty=0 AND NOT EXISTS (SELECT 1 FROM selection_queue q WHERE q.uid=s.uid)
          AND (s.day>=? OR a.received>=?) ORDER BY s.day DESC,s.uid""",
        (str(start),str(start-timedelta(days=1))))


def rank(records,day,previous,known,associated):
    """The cursor is the prior verified delivery, never the last attempted send."""
    rows=[]
    cutoff=date.fromisoformat(previous) if previous else day
    for uid,pub,group,score,raw,received,title,digest,rev in records:
        if not re.fullmatch(r"[\da-f-]{32,36}",uid) or not title:
            continue
        try:
            arrival=datetime.fromisoformat(received.replace("Z","+00:00")).astimezone(JST).date()
        except (AttributeError,ValueError):
            arrival=None
        if pub and pub>str(day):
            continue
        info=json.loads(raw)
        flags=set(info.get("terms",()))
        tag=set(associated.get(uid,()))
        project=bool(info.get("projects"))
        early=info.get("early")
        key=signature([digest,title,rev])
        changed=uid in known and known[uid]!=key
        active=(pub and str(cutoff)<=pub) or (arrival and cutoff<=arrival<=day and (previous or not pub))
        new=bool(known.get(uid)!=key and (active or changed))
        label="記事改訂候補" if changed else ("過去資料" if not pub or pub<str(cutoff) else
             "続報候補" if project else "初期兆候" if early else "当日公表" if pub==str(day) else "前回以降")
        discovery=not info.get("entities") and bool(set(info.get("headline",()))&{"capital","deal"} or info.get("investment"))
        weights=dict(base=score,research=8 if tag else 0,project=6*int(project),revision=5*int(changed),
            risk=4*int("risk"in flags),discovery=3*int(discovery))
        reason=next((s for pattern,s in (
            (r"延期|中止|延期|postpon|cancel|defer","変更前の予定と代替の納入枠を照合"),
            (r"在庫|出荷|inventor|shipment","入荷・出荷の差と滞留する品種を問屋に照会"),
            (r"買収|出資|acqui|stake","取得持分と契約完了条件、既存販路の重複を確認"),
            (r"違反|勧告|制裁","対象期間と是正範囲を調達担当に照会"),
            (r"値上|価格|price|値下","適用開始日と成約ベースの転嫁幅を確認"),
            (r"発注|建設|工場|mill|order|plant","機器の発注範囲と初回認証・出荷日を区別"),
            (r"関税|tariff|quota","適用品目と原産地別の発効日を確認"),
            (r"投資|invest|capex","決議の有無と資金手当て、調達時期を確認"))
            if re.search(pattern,title,re.I)), "対象の法人・範囲を出典で照合")
        rows.append(dict(uid=uid,key=key,group=group or uid,news=new,label=label,score=sum(weights.values()),
                         weights=weights,topic=sorted(tag),day=pub,title=title,action=reason,
                         risk="risk"in flags,deal=info.get("investment"),project=project,
                         discovery=discovery))
    rows.sort(key=lambda r:(-r["score"],r['uid']))
    return rows


def unique(rows):
    keep={}
    for row in rows:
        group=row["group"],row["key"] if row["label"]=="記事改訂候補" else ""
        keep.setdefault(group,row)
    return list(keep.values())


def answer(fields,plan,hits,docs,review):
    eligible=[h for h in hits if not h["weak"] and not h.get("url")]
    firm=[h for h in hits if h.get("note") and not h["weak"]]
    stages=list(dict.fromkeys(stage for h in eligible for stage in h.get("stage",[]) if "要確認" not in stage))
    signals=sorted({(x['uid'],ev[3])for x in eligible for ev in x.get("evidence",[])})
    support=[h for h in eligible if any(e[1]for e in h["evidence"])]
    contrary=[h for h in eligible if any(e[2]for e in h["evidence"])]
    unverified="新たな根拠で帰属・時点を要照合" if eligible else "対象に直接結び付く根拠が不足"
    if review:
        reply=review["answer"]
    elif eligible:
        reply="報道候補　"+eligible[0]["title"][:140]+"。"+("反対材料あり" if contrary else unverified)
    elif firm:
        reply="資料候補　"+firm[0]["note"][:160]
    else:
        reply=unverified+"。"+("公式資料に参考箇所あり" if docs else "取得先・検索条件を点検")
    return dict(text=reply,need=review.get("ask") or fields[4] or "対象市場と判断に必要な期間・指標を特定",
                phrases=" ／ ".join("・".join(g) for g in plan["groups"]) or fields[0],
                trend="、".join(stages),signal=signature([sorted(set(v for _,v in signals)),sorted({x['revision'] for x in docs}),review]),
                refs=eligible,support=support,contrary=contrary,docs=docs,weak=len(hits)-len(eligible)-len(firm))
