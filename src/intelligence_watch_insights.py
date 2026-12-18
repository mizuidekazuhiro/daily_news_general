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


def revisions(text,year,*,conflicts=None):
    """Parse one release. Year belongs to its first preliminary month, not the file date."""
    months={name.casefold():idx for idx,name in enumerate(calendar.month_name) if idx}
    pattern=(r"\b(preliminary|final)\s+([A-Za-z]+)\s+(?:(?:([12]\d{3})\s+)?"
             r"(?:(?!\b(?:preliminary|final)\b)[^()]){1,110})"
             r"\((\d+(?:\.\d{1,6})?)\s+million metric tons\)")
    entries=[]
    for phase,month,explicit,number in re.findall(pattern," ".join(text.split()),re.I):
        if month.casefold() in months:
            entries.append((phase.casefold(),months[month.casefold()],explicit,int(Decimal(number)*1000000)))
    anchor=next((m for edition,m,_,_ in entries if edition=="preliminary"),None)
    if anchor is None:
        return {}
    values=defaultdict(set)
    for phase,month,explicit,tons in entries:
        y=int(explicit) if explicit else year-int(month>anchor)
        values[f"{y}-{month:02d}"].add((phase,tons))
    if conflicts is not None:
        conflicts.update({k:sorted(v) for k,v in values.items() if len(v)>1})
    return {k:next(iter(v)) for k,v in values.items() if len(v)==1}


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
    start=min((cutoff-timedelta(days=1)).replace(day=1),day-timedelta(days=7),date.fromisoformat(previous) if previous else day)
    return db.execute("""SELECT s.uid,s.day,s.grouping,s.score,s.info,a.received,
        json_extract(a.doc,'$.title'),a.digest,b.hash,json_extract(a.doc,'$.text')
        FROM selection s JOIN archive a USING(uid) LEFT JOIN body_store b ON b.uid=a.uid AND b.edited IS json_extract(a.doc,'$.edited')
        WHERE s.selected=1 AND a.dirty=0 AND NOT EXISTS (SELECT 1 FROM selection_queue q WHERE q.uid=s.uid)
          AND (s.day>=? OR a.received>=?) ORDER BY s.day DESC,s.uid""",
        (str(start),str(start-timedelta(days=1))))


def rank(records,day,previous,known,associated):
    """The cursor is the prior verified delivery, never the last attempted send."""
    rows=[]
    cutoff=date.fromisoformat(previous) if previous else day
    for uid,pub,group,score,raw,received,title,digest,rev,*rest in records:
        if not re.fullmatch(r"[\da-f-]{32,36}",uid) or not title:
            continue
        try:
            arrival=datetime.fromisoformat(received.replace("Z","+00:00")).astimezone(JST).date()
        except (AttributeError,ValueError):
            arrival=None
        if pub and pub>str(day):
            continue
        title=re.sub(r"</?b>","",title,flags=re.I)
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
        evidence=re.search(r"[^。 、]{1,14}?(?:延期|中止|撤回|不足|停止|規制|[0-9.]+[%％]増|[0-9.]+[%％]減)",title)
        reason=("「"+evidence.group()+"」の影響範囲を原文で確認。"+reason if evidence else "確認候補　"+reason)
        # Collapse only the presentation when issuer set, location, original amount and schedule agree.
        from src.intelligence_watch_bounds import preview_text
        preview=unicodedata.normalize("NFKC",preview_text((rest[0] or "") if rest else ""))
        lead=re.split(r"関連記事|こちらもおすすめ|Read also|Related articles",preview,flags=re.I)[0][:440]
        place=re.search(r"([ァ-ヴー]{3,})(?:製鉄所|工場|事業所|発電所)",lead)
        cost=re.search(r"\d+億(?:\d+万)?(?:ドル|円|ユーロ)",lead)
        start=re.search(r"20\d\d年\d{1,2}(?:[〜～\-]\d{1,2})?月(?=期?(?:の|に|から|までに)?(?:操業|稼働|生産|運転|出荷))",lead)
        if info.get("entities") and place and cost and start and "投資" in lead:
            schedule=re.sub("[〜～]","-",start[0])
            group=group or uid
            reason=f"投資額{cost[0]}、{schedule}の予定を原文で照合。稼働前に必要な資材と調達時期を確認"
        # A common amount is a possible syndication key only for display. No entity/fact merge.
        amount=None
        if cost and "ドル" in cost[0] and "投資" in lead:
            y=re.fullmatch(r"(\d+)億(?:(\d{1,4})万)?ドル",cost[0])
            if y:
                amount=int(y[1])*10**8+int(y[2] or 0)*10000
        usd=re.search(r"\$(\d+(?:\.\d+)?) million\b",lead,re.I)
        if usd and re.search(r"invest|approved|construction",lead+" "+title,re.I):
            amount=int(Decimal(usd[1])*1000000)
        quota=re.search(r"(\d+(?:\.\d+)?) million tonnes of duty.free access",lead,re.I)
        if quota and "quota" in title.lower():
            reason=f"報道の無税枠{format((Decimal(quota[1])*100).normalize(),'f')}万トンが対象品種に配分されるか、残枠と枠外税率を照合"
        # Headlines sometimes present a target as commissioned capacity.
        tentative=bool(re.search("増強した|稼働した|完成した",title) and
                       re.search("目指|予定|計画|計画中|を見込",lead))
        if tentative:
            reason="見出しは完了形、本文は目標。実生産・出荷実績が出るまで供給増の計算を保留"
        rows.append(dict(uid=uid,key=key,event_lead=lead,tentative=tentative,group=group or uid,news=new,label=label,score=sum(weights.values()),
                         weights=weights,amount=amount,site=place[1] if place else None,owners=sorted(info.get("entities",[])),topic=sorted(tag),day=pub,title=title,action=reason,
                         projects=sorted({str(x["project"] if isinstance(x,dict) and x.get("project") else x)
                                          for x in info.get("projects",[])}),
                         equipment=sorted(set(re.findall(r"[A-Za-z0-9]+号機|第[0-9]+[期号]|電気炉|高炉|圧延機|連鋳機|脱ガス設備|\b(?:caster|furnace|degasser|turbine)\b",title+" "+lead,re.I))),
                         wording=signature(lead) if len(lead)>120 else None, schedule=re.sub("[〜～]","-",start[0]) if start else None,
                         risk="risk"in flags,deal=info.get("investment"),project=project,
                         discovery=discovery))
    rows.sort(key=lambda r:(-r["score"],r['uid']))
    return rows


def phase(t):
    # A plan and a reversal of that plan must not share a presentation key.
    return tuple(i for i,p in enumerate((
        r"延期|delay|postpon",r"取消|中止|撤回|cancel|withdraw",r"回避|avoid|avert",
        r"停止|halt|suspend",r"再開|再稼働|restart|resume",r"受注|発注|order",
        r"着工|groundbreak",r"稼働開始|commissioned",r"速報|preliminary",
        r"訂正|修正|revised|corrected",r"確報|final data",r"否定|denies|no plans",
        r"価格改定|値上げ|price hike",r"買収|acquisition",r"提携|alliance",
    )) if re.search(p,t,re.I))


def unique(rows):
    """Group presentation copies only. Require positive evidence beyond owners."""
    keep=[]
    indexed=defaultdict(list)
    for r in rows:
        title=" ".join(unicodedata.normalize("NFKC",r["title"]).casefold().split())
        title=re.sub(r"\s*(?:\[会員限定\]|【会員限定】|\(会員限定\))$","",title)
        issuer=tuple(sorted(r["owners"]))
        keys=[("article",r["uid"])]
        if title and r.get("day"):
            keys.append(("headline",title,r["day"],issuer))
        if r.get("key"):
            keys.append(("version",r["key"]))
        if r.get("wording"):
            keys.append(("lead",r["wording"],r.get("day")))
        if r.get("amount") and r.get("day") and r.get("site"):
            if len(r.get("projects",[]))==1:
                keys.append(("project",tuple(r["projects"]),r["day"],r["site"],r["amount"]))
        if r.get("amount") and issuer and r.get("day"):
            # Short category headings can describe the same investment across languages.
            generic=bool(re.fullmatch(r"投資|出資|設備投資|(?:capital )?investment",title))
            equip=re.search(r"\bin (?:a )?(?:new )?([\w -]{1,60}) at ([\w .-]+)$",title)
            if generic or (equip and not re.search(r"\d",equip[1])):
                keys.append(("investment",issuer,r["amount"],r["day"],equip.groups() if equip else ""))
        group=None
        for k in keys:
            for i in indexed[k]:
                a=keep[i]
                if phase(a["title"])!=phase(r["title"]):
                    continue
                if any(a.get(f) and r.get(f) and a[f]!=r[f] for f in (
                    "projects","site","equipment","product","country","amount","schedule",
                    "capacity","period","counterparty","stage","event_date","subsidiary","status","supplier","share","phase","contract_id","plant_id","facility_id")):
                    continue
                if k[0]=="lead" and a["title"]!=r["title"] and not (r.get("projects") and r["projects"]==a.get("projects") and a.get("stage") and a["stage"]==r.get("stage")):
                    continue
                if k[0]=="project":
                    labels=lambda t:set(re.findall(r"[A-Z]{2,}|[\w]+(?:号機|ライン|設備|電炉|高炉|圧延機|連鋳機)",t))
                    x,y=labels(a["title"]),labels(r["title"])
                    if (x-y and y-x) or (not (x&y) and not (
                            r.get("schedule") and r["schedule"]==a.get("schedule")
                            and "投資" in r["title"] and "投資" in a["title"]
                            and r.get("equipment") and r["equipment"]==a.get("equipment"))):
                        continue
                if k[0]=="version" and title!=a["title"].casefold() and (not phase(title) or not a.get("project") or not r.get("project") or r.get("day")!=a.get("day")):
                    continue
                if k[0]=="headline" and (len(title)<12 or title.endswith(("…","..."))) and r.get("key")!=a.get("key"):
                    continue
                group=i
                break
            if group is not None:
                break
        if group is None:
            for k in keys:
                indexed[k].append(len(keep))
            keep.append(dict(r))
        else:
            a=keep[group]
            if r.get("action","").startswith("投資額") and not a.get("action","").startswith("投資額"):
                keep[group]=dict(r,other=a.get("other",[])+[a["uid"]],related=a.get("related",[]))
            else:
                field="related" if k[0]=="version" and r["title"]!=a["title"] else "other"
                a.setdefault(field,[]).append(r["uid"])
    return keep


from pathlib import Path
import unicodedata

INTENTS=json.loads(Path(__file__).with_name("watch_intents.json").read_text("utf8"))


def classify_evidence(plan,hits,docs):
    """No headline, review text, cross-column or cross-document joins create claims."""
    from src.intelligence_watch_inquiry import matcher,norm,stages
    from src.intelligence_watch_specifications import mixed_capacity
    intent,gate,need=next((i,re.compile(g,re.I),n) for p,i,g,n in INTENTS if re.search(p,plan["purpose"]))
    tests=[matcher(group) for group in plan["groups"]]
    excluded=matcher(plan.get("exclude",[]))
    claims={}
    ledger=[]
    for h in hits+docs:
        uid=h.get("uid") or h["url"]
        kind=h.get("method")
        level="D" if h["weak"] and h.get("available") else "F" if not h.get("lines") else "C"
        why="要本文確認" if level=="F" else "対象または判断指標が不足"
        if kind=="excluded" or re.search(r"受賞|表彰|wins? (?:an? )?award",h.get("title",""),re.I):
            level,why="E","除外指定または表彰記事"
        elif h.get("lines") and tests:
            candidates=((i,p.strip()) for i,t in h["lines"] for p in re.split(r"。|[;；]|(?<=[.!?])\s+",t))
            for pos,line in candidates:
                s=norm(line)
                if excluded.search(s) or not all(t.search(s) for t in tests):
                    continue
                if level not in ("A","B"):
                    level,why="B","対象一致・問いへの直接性未確認"
                if mixed_capacity(s):
                    if level != "A":
                        why="複数の能力表記・帰属要確認"
                    continue
                cue=gate.search(s)
                if not cue or re.search(r"未確認|未定|していない|見通しに過ぎ|可能性|\b(?:not|may|could|might|no|if)\b",s):
                    continue
                facts=stages(s)
                nums=re.findall(r"\d+(?:[.,]\d+)*\s*(?:万トン|トン|億円|万円|円|mtpa|million (?:metric )?ton(?:ne)?s?|%|万t|件|台|隻|千t)",s)
                if not nums and not set(facts)&{"延期","中止・撤回","発注","受注","着工","土木工事","商業稼働","投資決定","起工式"}:
                    continue
                if intent in ("供給余力","需要動向","取引機会","価格転嫁","貿易量","物流実績") and not re.search(
                        r"(?:同期|前年比|前月|前週|前年|増加|減少|比|year.on.year|month.on.month|increas|decreas|[％%])",s):
                    continue
                if intent=="協業" and not re.search("合弁事業|提携契約|協業契約|joint venture agreement",s):
                    continue
                if h.get("ocr") or len(s)>650 or re.search(r"(?:および|及び|一方|他方|whereas|respectively|一方で)",s):
                    continue
                level,why="A","同一文内の対象と指標・原文照合候補"
                key=signature(re.sub(r"\s+","",s))
                claim=claims.setdefault(key,dict(id=key,kind="PLAN" if re.search(r"予定|目標|計画|target|plans?|expected|by fy",s) else "REPORTED",
                    quote=line,metric=cue.group(),numbers=nums,events=facts,observed=None,
                    contrary=bool(set(facts)&{"延期","中止・撤回"}),sources=[]))
                claim["sources"].append(dict(id=uid,published=h.get("day") or None,version=h.get("revision"),
                    url=h.get("url") or "https://app.notion.com/p/"+uid.replace("-",""),page=h.get("page"),position=pos))
        ledger.append([uid,level,why,h.get("page")])
    return intent,need,claims,ledger


def answer(fields,plan,hits,docs,review):
    intent,need,claims,ledger=classify_evidence(plan,hits,docs)
    direct={u for u,g,*_ in ledger if g=="A"}
    eligible=[h for h in hits if h["uid"] in direct and not h.get("url")]
    events=sorted({s for c in claims.values() for s in c["events"]})
    contrary=[h for h in eligible if any(s in ("中止・撤回","延期") for s in h.get("stage",()))]
    prior=review.get("answer","")
    conflicts=[c for c in claims.values() if c["contrary"]]
    context="・".join(plan.get("hints",{}).get(k,"") for k in ("対象企業","国・地域","業界・製品") if plan.get("hints",{}).get(k))
    label=(context+"の" if context else "")+intent
    if conflicts:
        reply="要再確認　延期・撤回に関する記述あり。同一案件・工程か、従来の予定と照合が必要。"
    elif prior:
        reply="前回確認時点　"+prior
    else:
        reply=label+"は判断保留。"+("個別の記述を確認。対象範囲と比較可能性は未確認。" if claims else "問いに直接答えられる本文根拠が不足。")
    if prior and conflicts:
        reply+="\n従来の確認内容　"+prior
    if claims:
        ordered=sorted(claims.values(),key=lambda c:(c["contrary"],max(s["published"] or "" for s in c["sources"])),reverse=True)
        examples=[]
        for c in ordered[:2]:
            label=description(c)
            if label and label not in examples:
                examples.append(label)
        if examples:
            reply+="\n原文照合候補　"+"／".join(examples)
        if prior:
            reply+="\n追加・矛盾の有無は要照合。"
    if claims and intent=="取引機会" and any(re.search("quota|輸入枠",c["quote"],re.I) for c in claims.values()):
        reply+="\n枠が残る原産地・品種に限って枠内着値を試算。総枠だけでは案件増を判断できません。"
    if not prior:
        reply+="\n不足　"+need
    if fields[4] and fields[4]!="検索式を確認":
        need+="。"+fields[4]
    if review.get("ask"):
        need+="。"+review["ask"]
    return dict(text=reply,need=need,claims=claims,ledger=ledger,intent=intent,
        phrases=" ／ ".join("・".join(g) for g in plan["groups"])+
                ("　補助語 "+"・".join(plan["keywords"]) if plan.get("keywords") else "")+
                ("　除外 "+"・".join(plan["exclude"]) if plan.get("exclude") else ""),
        trend="、".join(events),signal=signature([sorted(claims),prior,need]),
        refs=eligible,support=[],contrary=contrary,docs=docs,weak=sum(1 for x in ledger if x[1]!="A"))


def comparable(text,day):
    """Compare reported pairs or recover the preceding value from an absolute delta."""
    def amount(s):
        hi,sep,lo=s.partition("万")
        return int(hi)*10000+int(lo or 0) if sep else int(hi)
    for line in re.split(r"。|\n",unicodedata.normalize("NFKC",text)):
        explicit=paired(line.strip(),day)
        if explicit:
            return explicit
        m=re.fullmatch(r"([^、。]{1,12})は(前月末|前月|前年同期|前週)比(\d{1,10}(?:万\d{0,4})?)(トン|円|台|件)(?:\(([\d.]{1,8})%\))?(増|減)の(\d{1,10}(?:万\d{0,4})?)\4",line.strip())
        if not m:
            continue
        label,p,d,u,pct,sign,total=m.groups()
        b=amount(total)
        a=b+amount(d)*(1 if sign=="減" else -1)
        if a<=0 or max(a,b)>10**10 or a==b or re.search("予想|計画|目標",text):
            continue
        if pct and (not re.fullmatch(r"\d+(\.\d+)?",pct) or abs(abs(b-a)/a*100-float(pct))>.51):
            continue
        return dict(population="同一記事の比較",periods=[p,"当期"],unit=u,data=[[label,a,b]],
                    basis=day+" 掲載。前期は増減数から逆算した推定値")


def assessment(history,as_of):
    """Point-in-time evidence for a hypothesis, never infer causality."""
    seen={}
    for item in history:
        if item["observed"]<=as_of and (not item.get("event") or item["event"]<=as_of):
            seen[item["id"]]=item["side"]
    sides=set(seen.values())
    return dict(as_of=as_of,evidence=sorted(seen),status=(
        "支持材料あり" if sides=={"support"} else "反対材料あり" if sides=={"against"} else "判定不能"))


def description(claim):
    text=claim["quote"]
    x=re.search(r"(?:quota|輸入枠)[^0-9.]{0,28}(\d+(?:\.\d+)?) million tonnes",text,re.I)
    if x:
        return "輸入枠 "+format(Decimal(x[1])*100,".4f").rstrip("0").rstrip(".")+"万トン（品目・原産地別残枠は別途確認）"
    return "・".join([*claim["events"],*claim["numbers"][:3]]) or "対象の確認が必要"
