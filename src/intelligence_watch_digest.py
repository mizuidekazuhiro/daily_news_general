"""Direct Notion writer. Generated pages are immutable. Switch the one managed pointer last."""
import io
import json
import os
import re
import sqlite3
import time
from collections import Counter,defaultdict
from contextlib import closing
from datetime import date,datetime,timedelta
from pathlib import Path
from uuid import UUID

import requests

from src.intelligence_queue import exclusive
from src.intelligence_watch_bulletin import digest,save,sync
from src.intelligence_watch_themes import combine,collect,parse,INPUTS,INACTIVE,due,following
from src.intelligence_watch_insights import signature,window,rank,answer,unique,JST,paired,description,comparable


def url(uid):
    return "https://app.notion.com/p/"+UUID(uid).hex


def rich(value,link=None,color="default",bold=False):
    body={"content":str(value)[:1850]}
    if link:
        if not re.fullmatch(r"https://[a-zA-Z0-9.-]+/[^\s]{0,1780}",link):
            raise ValueError("invalid link")
        body["link"]={"url":link}
    return dict(type="text",text=body,annotations=dict(color=color,bold=bold))


def block(*runs,kind="paragraph",**kw):
    return {"object":"block","type":kind,kind:dict(rich_text=list(runs),**kw)}


def fold(label,items):
    return block(rich(label,bold=True),kind="toggle",children=items) if items else block(rich(label))


def prop(txt):
    return {"rich_text":[rich(txt)] if txt else []}


def values(db,public,policy):
    stamp,config=db.execute("SELECT at,config FROM rq_log ORDER BY at DESC LIMIT 1").fetchone()
    questions,plans=json.loads(config)[:2]
    results=defaultdict(list)
    assigned=defaultdict(set)
    for q,u,raw,doc,body in db.execute("""SELECT topic,h.uid,h.detail,json_extract(a.doc,'$.title'),b.clean
        FROM rq_hit h LEFT JOIN archive a USING(uid)
        LEFT JOIN body_store b ON b.uid=h.uid AND a.dirty=0 AND b.edited IS json_extract(a.doc,'$.edited') ORDER BY json_extract(h.detail,'$.day') DESC,h.uid"""):
        h=json.loads(raw)
        lines=[]
        if not h["weak"] and body and not h.get("url"):
            positions={e[0] for e in h["evidence"]}
            lines=[(i,s.strip()) for i,t in enumerate(body.splitlines(),1) if i in positions
                   for s in re.split(r"。|(?<=[.!?])\s+",t) if s.strip()]
        results[q].append(dict(h,uid=u,available=bool(body),title=doc or h.get("locator",""),lines=lines))
        if not h['weak']:
            assigned[u].add(q)
    refs=defaultdict(list)
    if public:
        # Use the exact plan signature, never assign an old site's matches to an edited question.
        from src.intelligence_watch_inquiry import issuer_key
        key=issuer_key(plans)
        query="""SELECT s.url,s.issuer,v.revision,a.matches,p.units FROM source s JOIN version v USING(id)
                 JOIN answer a USING(id,at) JOIN passage p USING(content)
                 WHERE v.at=(SELECT max(at) FROM version WHERE id=s.id)
                 AND a.config=? AND s.state='ACTIVE' ORDER BY v.at DESC"""
        for link,name,rev,hits,raw in public.execute(query,(key,)):
            units=json.loads(raw)
            for hit in json.loads(hits):
                lines=[(i,units[i]["text"]) for i in hit["indices"] if units[i]["page"]==hit["page"]
                       and units[i].get("column")==hit["column"]]
                refs[hit["topic"]].append(dict(issuer=name,revision=rev,url=link,page=hit["page"],
                     weak=hit['weak'],available=True,lines=lines if not hit["weak"] else []))
    # Re-use cached public originals even between a settings change and the next crawl.
    specs=defaultdict(list)
    if public:
        from src.intelligence_watch_specifications import extract_specs
        from src.intelligence_watch_inquiry import norm,matcher
        for link,issuer,rev,raw in public.execute("""SELECT s.url,s.issuer,v.revision,p.units
                FROM source s JOIN version v USING(id) JOIN passage p USING(content)
                WHERE s.state='ACTIVE' AND v.at=(SELECT max(at) FROM version WHERE id=s.id)"""):
            if not issuer.startswith("company:"):
                continue
            company=norm(issuer.split(":",1)[1])
            targets={}
            for q,z in plans.items():
                groups=z["groups"]
                if len(groups)==3 and company in map(norm,groups[0]) and len(groups[1])<=5 and not z.get("exclude"):
                    targets[q]=groups
            if not targets:
                continue
            units=json.loads(raw)
            for q,(names,places,products) in targets.items():
                others={s for _,sites,_ in targets.values() for s in sites}-set(places)
                for site in places:
                    for x in extract_specs(units,company=company,site=site,issuer=company,aliases=names,
                                           other_sites=others,products=[*products,*plans[q]["weak"][2]]):
                        if x["scope"]!="local":
                            continue
                        lines=" ".join(u["text"] for u in units[x["start"]:x["end"]+1])
                        related=plans[q]["weak"][2]
                        if not x["products"] and not any(t.search(norm(lines)) for t in [matcher(products),matcher(related)]):
                            continue
                        if x["capacity"] or x["schedule"] or x["stage"] not in ("unknown","review"):
                            specs[q].append(dict(x,source=link,version=rev))
    answers={}
    for q,fields in questions.items():
        review=policy.get('verified',{}).get(q,{})
        if review.get('title')!=fields[0] or review.get('query')!=fields[1]:
            review={}
        a=answer(fields,plans[q],results[q],refs[q],review)

        a["specs"]=specs[q]
        if specs[q]:
            schedule=sorted({t["target"] for x in specs[q] for t in x["schedule"]})
            sizes=sorted({s.replace(" ","").upper() for x in specs[q] for s in x["capacity"]})
            checkpoints=sorted({x["stage"] for x in specs[q] if x["stage"] in ("delay_review","cancellation_review")})
            detail=("　能力表記 "+" / ".join(sizes[:4]) if sizes else "")+("　予定表記 "+" / ".join(schedule[:5]) if schedule else "")
            if detail:
                a["text"]+="\n公式資料の照合候補"+detail+"。対象工程別の内訳は出典参照。"
            if checkpoints:
                a["text"]="延期・撤回の可能性を要再確認。"+a["text"]
                a["contradiction"]=True
            a["signal"]=signature([a["signal"],schedule,sizes,checkpoints,sorted({x["stage"] for x in specs[q]})])
        a.update(title=fields[0],review=review,settings=signature(fields),unclear=plans[q]["review"])
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='rq_followup'").fetchone():
            queued,targets=db.execute("""SELECT count(*),count(nullif(matched,'')) FROM rq_followup
                JOIN body_queue USING(uid) WHERE topic=?""",(q,)).fetchone()
            trouble=[]
            if public is not None:
                for entity in plans[q].get("entities",[]):
                    row=db.execute("""SELECT json_extract(attributes,'$.EntityKey') FROM reference_history
                        WHERE namespace='entity' AND id=? ORDER BY recorded DESC LIMIT 1""",(entity,)).fetchone()
                    if row:
                        issue=public.execute("""SELECT error FROM source WHERE issuer=? AND failures>0
                            AND error IS NOT NULL ORDER BY seen DESC LIMIT 1""",row).fetchone()
                        if issue:
                            trouble.append("TLS接続障害" if 'SSL' in issue[0] else "一部資料の取得障害")
            evidence=Counter(z[1] for z in a["ledger"])
            follow=("直接根拠候補あり" if evidence['A'] else "間接材料のみ" if evidence['B'] else "直接根拠未確認")
            follow+="。"+(f"本文取得待ち{queued}件。うち指標語一致{targets}件を優先照合" if queued else "次回の新着・許可済み資料と再照合")
            if trouble:
                follow+="。公式資料に"+'、'.join(sorted(set(trouble)))+"。進展の有無は判定保留"
                a["source_error"]=True
            a["followup"]=follow
            a["need"]+="\n"+follow
            if not a["claims"] and not review:
                # Keep retrieval counts in the next-check field, outside the short view.
                a["text"]=a["text"].replace("問いに直接答えられる本文根拠が不足。","").replace("\n不足　","\n未確認　")
                if trouble:
                    a["text"]+="\n"+"、".join(sorted(set(trouble)))+"のため最新状況は未確認"
        answers[q]=a
    return stamp,answers,assigned


class Client:
    def __init__(self,key):
        self.headers={"Authorization":"Bearer "+key,"Notion-Version":"2025-09-03"}
        self.calls=0
        self.http_seconds=0.0

    def send(self,path,body=None,method=None,files=None):
        method=method or ("GET" if body is None else "POST")
        for i in range(4):
            self.calls+=1
            time.sleep(.36)
            try:
                start=time.monotonic()
                r=requests.request(method,"https://api.notion.com/v1/"+path,headers=self.headers,
                               json=body,files=files,allow_redirects=False,timeout=(8,45))
            except (requests.Timeout,requests.ConnectionError):
                if method!="GET" or i>=2:
                    raise
                time.sleep(2**i)
                continue
            finally:
                self.http_seconds+=time.monotonic()-start
            if method=="GET" and r.status_code in (502,503,504) and i<2:
                time.sleep(2**i)
                continue
            if r.status_code==200:
                return r.json()
            if r.status_code!=429:
                raise RuntimeError("Notion "+str(r.status_code)+" "+r.json().get("code",""))
            time.sleep(min(120,max(1,int(r.headers.get("Retry-After",3)))))
        raise RuntimeError("rate limited")

    def children(self,parent):
        cursor=""
        seen=set()
        while True:
            r=self.send("blocks/"+str(UUID(parent))+"/children"+cursor)
            yield from r["results"]
            if not r["has_more"]:
                return
            token=r.get('next_cursor')
            if not token or token in seen:
                raise ValueError("pagination")
            seen.add(token)
            cursor="?start_cursor="+token

    def append(self,parent,children,first=False):
        body=dict(children=children)
        if first:
            body['position']={'type':'start'}
        return self.send('blocks/'+str(UUID(parent))+'/children',body,'PATCH')["results"]


def plain(b):
    return ''.join(r["text"]["content"] for r in b[b["type"]].get("rich_text",[]) if r["type"]=="text")


def content(b):
    t=b["type"]
    def tokens(items):
        return [(x["text"]["content"],(x["text"].get("link") or {}).get("url")) for x in items]
    if t=="table_row":
        return t,[tokens(c)for c in b[t]["cells"]]
    if t=="image":
        return t,tokens(b[t]["caption"])
    return t,tokens(b[t].get("rich_text",[]))


def verify(api,parent,desired):
    actual=list(api.children(parent))
    if len(actual)!=len(desired):
        raise ValueError("layout count")
    for a,b in zip(actual,desired):
        if content(a)!=content(b):
            raise ValueError("layout "+b["type"])
        nested=b[b["type"]].get("children")
        if nested:
            verify(api,a["id"],nested)


def topic_body(a,prev,change):
    body=[block(rich(a['text'],bold=True)),block(rich(change,color="blue"))]
    if prev and prev.get('text') and prev['text']!=a['text']:
        body.append(block(rich("前回　"+prev["text"])))
    if a['trend']:
        body.append(block(rich("工程表現の候補　"+a['trend']+"。主体と時点は未確定。")))
    for c in sorted(a["claims"].values(),key=lambda c:not c["contrary"])[:5]:
        s=c["sources"][0]
        loc="p."+str(s["page"]) if s.get("page") else "本文 "+str(s["position"])
        href=s["url"]+("#page="+str(s["page"]) if s.get("page") else "")
        body.append(block(rich(("反対候補" if c["contrary"] else "要照合")+"　"+loc+"　",href,"blue"),
                          rich(description(c))))
    shown=set()
    for x in a.get("specs",[]):
        ref=(x["source"],x["page"],x["stage"],x["site"])
        if ref in shown or len(shown)>=6:
            continue
        shown.add(ref)
        label={"ordering":"発注手続中","order":"発注済みの記載","civil":"土木工事","plan":"計画段階"}.get(x["stage"],"対象工程を原文照合")
        body.append(block(rich("公式資料　"+x["site"]+"　p."+str(x["page"]),x["source"]+"#page="+str(x["page"]),"blue"),
                          rich("　資料時点の候補　"+label+"　"+" ／ ".join(t["target"] for t in x["schedule"]))))
    for name,link in a['review'].get("sources",[]):
        body.append(block(rich(name,link,"blue")))
    for key,label in [('support','支持表現'),('contrary','反対表現'),('refs','関連報道')]:
        if a[key]:
            x=a[key][0]
            if key=="refs" and x in a["support"]+a["contrary"]:
                continue
            body.append(block(rich(label+"の候補　"+x["day"]+"　"+x["title"],url(x["uid"]))))
    if a["review"].get("events"):
        for event in a["review"]["events"]:
            if event.get("verified"):
                body.append(block(rich(event["date"]+"　"+event["label"],event["source"],"green")))
    if a["docs"]:
        d=min(a["docs"],key=lambda d:d["weak"])
        body.append(block(rich("原資料の照合候補　"+d["issuer"]+"　p."+str(d["page"]),d['url']+'#page='+str(d['page']))))
    if not a.get("contradiction") and not a["contrary"] and not any(c["contrary"] for c in a["claims"].values()):
        body.append(block(rich("反対材料　検索範囲では特定できず。")))
    body.append(block(rich("次の確認　"+a['need'],color="orange")))
    return body


def update_row(api,cfg,pid,row,a,state,day,now):
    target="pages/"+str(UUID(pid))
    old=state.get(pid,{})
    current={k:row[k] for k in INPUTS}
    token=signature(current)
    from src.intelligence_watch_brief import indicators,change_kind
    scope_changed="indicators" in old and old.get("indicators")!=indicators(a)
    follow_changed=old.get("text")!=a["text"] or old.get("followup")!=a.get("followup") or scope_changed
    if not follow_changed and not old.get("pending") and "indicators" in old and old.get("signal")==a["signal"] and old.get("token")==token and (
            row.get("最終調査")==str(day) or not due(row,day)):
        if old.get("changed_on")==str(day):
            a["change"]=row["変化"]
            a["kind"]=old.get("kind")
        return False
    if not follow_changed and not old.get("pending") and not due(row,day,'indicators' not in old or old.get('token')!=token or old.get('signal')!=a['signal']):
        return False
    user=api.send(target)
    if user["parent"].get("data_source_id")!=cfg["source"] or user['archived']:
        raise ValueError("theme parent")
    if parse(user,cfg['columns'])!=row:
        raise ValueError("theme edited")
    system=('暫定回答','変化','検索の解釈','次の確認','判定','最終進展','次回予定','最終調査')
    def owned(v):
        return {k:v.get(k) for k in system}
    actual=owned(row)
    if any(actual.values()) and actual!=old.get('owned') and actual!=old.get('pending'):
        raise ValueError("managed property edited")
    changed=scope_changed or old.get('signal')!=a["signal"] or old.get("token")!=token
    kind,detail=change_kind(old,a,token,day)
    if a.get("source_error") and kind in ("変化なし","資料不足","再確認"):
        kind,detail="取得障害","公式資料の一部を確認できず。次の確認欄を参照"
    change=kind+("　"+detail if detail else "")
    if a.get("duplicate"):
        change+="。同条件の調査あり"
    status=("要確認" if a["unclear"] or a.get("contradiction") or a.get("duplicate")
            or kind in ("取得障害","再確認","訂正候補","計画変更候補") or any(c["contrary"] for c in a["claims"].values())
            else "資料不足" if kind=="資料不足" else "調査中")
    progress=row['最終進展']
    events=a['review'].get('events',[])
    for event in events:
        if event.get("verified") and event.get("source") and event.get("type")=="occurred":
            when=date.fromisoformat(event["date"])
            if when<=day and (not progress or str(when)>progress):
                progress=str(when)
                kind="進捗" if when>=day-timedelta(days=1) else "過去事実の新規確認"
                change=kind+"　"+str(when)+" "+event["label"]
                changed=True
    a["kind"]=kind
    if status=="調査中" and kind in ("進捗","新規事実候補","判断変更"):
        status="更新"
    if changed:
        tag=day.isoformat()+"　"+change+"　"+signature([a["signal"],token,old.get("signal"),change,indicators(a)])[:8]
        item=fold(tag,topic_body(a,old if old.get('token')==token else {},change))
        match=[b for b in api.children(pid) if b["type"]=="toggle" and plain(b)==tag]
        if not match:
            match=api.append(pid,[item],True)
        verify(api,match[0]['id'],item['toggle']['children'])
    expected={'暫定回答':a['text'][:1850],'変化':change,'検索の解釈':a['phrases'][:1850],
              '次の確認':a['need'][:1850],'最終調査':str(day),'次回予定':str(following(row,day)),
              '判定':status,'最終進展':progress}
    props={}
    for k,v in expected.items():
        if v!=row[k]:
            props[cfg['columns'][k]]=({"select":{"name":v}} if k=='判定' else
                 {"date":{"start":v}} if k in ('最終調査','次回予定','最終進展') else prop(v))
    state[pid]=dict(old,pending=expected)
    if cfg.get("_checkpoint"):
        save(cfg["_checkpoint"],state)
    if props:
        api.send(target,{"properties":props},'PATCH')
    live=parse(api.send(target),cfg["columns"])
    if owned(live)!=expected:
        raise ValueError("theme readback")
    state[pid]=dict(token=token,followup=a.get("followup"),indicators=indicators(a),kind=kind,
                    last_evidence=str(day) if set(a["claims"])-set(old.get("claims",[])) else old.get("last_evidence"),
                    signal=a["signal"],text=a["text"],trend=a["trend"],owned=expected,
                    last_answer_change=str(day) if a["text"]!=old.get("text") else old.get("last_answer_change"),
                    claims=sorted(a["claims"]),last_search=a["searched"],changed_on=str(day) if changed else old.get("changed_on"))
    a["change"]=change if changed else ""
    return changed


def read(path,default=None):
    return json.loads(path.read_text("utf8")) if path.exists() else default


def refresh(api,cfg,area,db,public,day,now):
    area.mkdir(parents=True,exist_ok=True)
    stamp,answers,assigned=values(db,public,cfg)
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='theme_config'").fetchone():
        raise RuntimeError("awaiting settings")
    config=db.execute("SELECT data FROM theme_config ORDER BY t DESC LIMIT 1").fetchone()
    if not config:
        raise RuntimeError("awaiting configuration")
    settings=json.loads(config[0])
    expected=combine({},settings,cfg["migrated"])
    live=collect(api.send,cfg)
    groups=Counter(signature([r.get(k) for k in (INPUTS[0],*INPUTS[4:8])]) for r in live.values() if r['状態'] not in INACTIVE)
    status=area/"rows.json"
    state=read(status,{})
    changed=[]
    errors={}
    deadline=time.monotonic()+170
    def urgency(pair):
        pid,row=pair
        return (state.get(pid,{}).get("owned",{}).get("最終調査") or "",row["優先度"]!="高",pid)
    for pid in settings.keys()-live.keys():
        errors[pid]="missing or inaccessible"
    for pid,row in sorted(live.items(),key=urgency):
        q=cfg["migrated"].get(pid,{}).get("qid",pid)
        if row['状態'] in INACTIVE:
            continue
        if (q not in answers or signature(expected.get(q))!=answers[q]["settings"]
                or settings.get(pid)!={k:row[k] for k in INPUTS}):
            errors[pid]="awaiting scan"
            continue
        a=answers[q]
        a["searched"]=datetime.fromtimestamp(stamp,JST).isoformat()
        a["duplicate"]=groups[signature([row.get(k) for k in (INPUTS[0],*INPUTS[4:8])])]>1
        a["pid"]=pid
        a["signal"]=signature([a["signal"],a["duplicate"],a["review"].get("events",[])])
        history=area/"history"/str(UUID(pid))
        history.mkdir(exist_ok=True,parents=True)
        item=history/(str(int(stamp))+"-"+a["signal"][:14]+".json")
        if not item.exists():
            save(item,{k:a[k] for k in ("settings","title","text","need","claims","ledger","intent","specs","searched","signal","review")})
        if time.monotonic()>deadline:
            errors[pid]="pending"
            continue
        try:
            if update_row(api,dict(cfg,_checkpoint=status),pid,row,answers[q],state,day,now):
                changed.append(pid)
        except Exception as exc:
            errors[pid]=type(exc).__name__
            if isinstance(exc,requests.RequestException) or isinstance(exc,RuntimeError):
                raise
        finally:
            save(status,state)
    for pid in errors:
        for a in answers.values():
            if a.get("pid")==pid:
                a.pop("pid",None)
    active={q for q,a in answers.items() if a.get("pid")}
    return answers,{u:qs & active for u,qs in assigned.items()},changed,errors,live


def chart(api,m,link):
    from PIL import Image,ImageDraw,ImageFont
    canvas=Image.new("RGB",(1100,190+123*len(m["data"])),"white")
    draw=ImageDraw.Draw(canvas)
    def write(x,y,s,size,color="#142e4f"):
        draw.text((x,y),s,font=ImageFont.truetype("C:/Windows/Fonts/meiryo.ttc",size),fill=color)
    write(36,18,m["population"]+"   /   "+m["unit"],36)
    write(36,80,"前　"+m["periods"][0],28,"#2254a1")
    write(455,80,"後　"+m["periods"][1],28,"#05705d")
    top=max(v for _,a,b in m["data"] for v in (a,b))
    for i,(name,a,b) in enumerate(m["data"]):
        y=150+i*123
        write(36,y+8,name,31)
        for j,v in enumerate((a,b)):
            end=260+565*v/top
            draw.rectangle((260,y+46*j,end,y+46*j+26),fill=("#2254a1","#05705d")[j])
            write(end+10,y+46*j-10,f"{v:,}",28)
    buffer=io.BytesIO()
    canvas.save(buffer,"PNG")
    key=api.send("file_uploads",dict(mode="single_part",filename="market.png",content_type="image/png"))["id"]
    receipt=api.send("file_uploads/"+key+"/send",method="POST",files={"file":("market.png",buffer.getvalue(),"image/png")})
    if receipt["status"]!="uploaded":
        raise RuntimeError("upload")
    return dict(object="block",type="image",image=dict(type="file_upload",file_upload={"id":key},
               caption=[rich(m["basis"]+"　原記事",link)]))


def layout(api,cfg,day,now,rows,answers,errors):
    from src.intelligence_watch_brief import headline,picks,reason,signals,periods
    top,extra=picks(rows)
    events=signals(answers)
    blocks=[block(rich(f"{day:%Y.%m.%d}   /   {now:%H:%M} JST　",color="gray"),
                  rich("調査の追加・変更",url(cfg["database"]),"blue",True))]
    if errors:
        blocks.append(block(rich(f"未照合のテーマ {len(errors)}件。前回の回答を保持。",color="orange")))
    if top:
        from src.intelligence_watch_brief import story
        for index,r in enumerate(top,1):
            field,title,fact,focus=story(r)
            published=r["day"].replace("-","/")+" 公表" if r.get("day") else "公表日未確認"
            blocks.append(block(rich(f"{index:02}　"+field,bold=True),rich("　"+published,color="gray")))
            blocks.append(block(rich(title,bold=True),kind="heading_3"))
            if fact:
                blocks.append(block(rich(fact)))
            links=[rich("次の焦点　",color="green",bold=True),rich(focus),rich("\n保存記事",url(r["uid"]),"blue")]
            if r.get("original"):
                links.append(rich("　原文",r["original"],"blue"))
            for k in (r.get("other",[])+r.get("related",[]))[:6]:
                links.append(rich("　関連報道",url(k),"gray"))
            blocks.append(block(*links))
    elif not events:
        blocks.append(block(rich("新たに優先表示する変化はありません。")))
    for a in events[:4]:
        blocks.append(block(rich(a['title'],url(a['pid']),"blue",True),rich("\n"+a['change'])))
    for r in top:
        m=r.get("chart") or (r["day"] and paired(r["title"],r["day"]))
        if m:
            blocks.append(block(rich(m["population"]+"　"+m["basis"],url(r["uid"]),"blue"),
                          rich("\n"+"\n".join(f"{s}　{m['periods'][0]} {x:,} → {m['periods'][1]} {y:,}（{y-x:+,}{m['unit']}）" for s,x,y in m["data"]),bold=True)))
            break
    shown={v for item in top+extra for v in [item["uid"],*item.get("other",[])]}
    edits=[r for r in rows if r["news"] and r["uid"] not in shown and r["label"]=="記事改訂候補" and
           re.search("訂正|修正|corrected|revised",r["title"],re.I)]
    if edits:
        blocks.append(fold("訂正・修正の報道　原文を照合",
                           [block(rich(headline(r),url(r["uid"]),"blue")) for r in edits[:5]]))
    from src.intelligence_watch_brief import extra_section
    groups=defaultdict(list)
    budget=300000
    for r in extra[:400]:
        cost=500+len(json.dumps([headline(r),reason(r)[:85]]).encode())
        if cost>budget:
            break
        budget-=cost
        groups[extra_section(r,top)].append(r)
    if extra:
        blocks.append(block(rich(f"ほかの注目記事　{sum(map(len,groups.values()))} / {len(extra)}件"),kind="heading_3"))
    for name,items in groups.items():
        for i in range(0,len(items),30):
            subset=items[i:i+30]
            blocks.append(fold(name+f"　{len(subset)}件"+(f"　その{i//30+1}" if len(items)>30 else ""),
                [block(rich(headline(r),url(r["uid"]),"blue"),rich("\n"+reason(r)[:85],color="gray")) for r in subset]))
    older=[r for r in rows if r["news"] and r["uid"] not in shown and r["label"]=="過去資料"
           and (r["project"] or r["risk"] or r["topic"])]
    if older:
        blocks.append(fold("過去資料・公表日未確認　今回の照合候補",
                    [block(rich(headline(r),url(r["uid"]),"blue")) for r in older[:12]]))
    overview=periods(rows,day)
    if overview:
        blocks.append(fold("週次と暦月の比較　掲載日基準",
            [block(rich(period,bold=True),rich("\n"+text)) for period,text in overview]+[
             block(rich("同じ報道をまとめた参考件数。項目間に重複あり。生産量や需要の増減は示しません。",color="gray"))]))
    blocks.append(block(rich("調査と回答履歴",url(cfg["database"]),"blue"),rich("　監視レポート",url(cfg['report']),"gray")))
    return blocks


def front(cfg,day,now,pid,rows,answers,errors):
    from src.intelligence_watch_brief import headline,picks,reason,signals
    top,extra=picks(rows)
    events=signals(answers)
    from src.intelligence_watch_brief import story
    runs=[rich(f"{day.year}年{day.month}月{day.day}日（{'月火水木金土日'[day.weekday()]}）",bold=True)]
    if cfg.get("asof"):
        runs.append(rich("　記事照合 "+cfg["asof"],color="gray"))
    runs.append(rich(f"　掲載 {now:%H:%M} JST",color="gray"))
    if errors or cfg.get("warning"):
        runs.append(rich("\n"+(cfg.get("warning") or f"調査未照合 {len(errors)}件。前回回答を保持。"),color="orange",bold=True))
    if not top and not events:
        runs.append(rich("\n\n新たに優先表示する変化はありません。",bold=True))
    for i,r in enumerate(top,1):
        field,title,facts,focus=story(r)
        runs.extend([rich(f"\n\n{i:02}　"+field,color="gray",bold=True),
                     rich("　"+(r["day"][5:].replace("-","/")+" 公表" if r.get("day") else "公表日未確認"),color="gray"),
                     rich("\n"+title[:155],bold=True)])
        if facts:
            runs.append(rich("\n"+facts))
        runs.extend([rich("\n次の焦点　",color="green",bold=True),rich(focus[:125]),
                     rich("\n保存記事",url(r["uid"]),"blue")])
        if r.get("original"):
            runs.append(rich("　原文",r["original"],"blue"))
    for a in events[:2]:
        runs.extend([rich("\n\n"+a["title"],url(a["pid"]),"green",True),rich("\n"+a["change"])])
    if extra:
        runs.append(rich("\n\n分野別に読む　ほか"+str(len(extra))+"件",url(pid),"blue"))
    # Keep navigation on separate lines, including on narrow displays.
    runs.extend([rich("\n\n詳細・週次・月次",url(pid),"blue",True),
                 rich("\n調査の追加",url(cfg["database"]),"green",True)])
    for name,k in [("企業","companies"),("案件","projects"),("稼働状態","report")]:
        if cfg.get(k):
            runs.append(rich("\n"+name,url(cfg[k]),"gray"))
    return runs





def propose(api,area,cfg,live,rows,day):
    # Respect explicit dismissal. Proposals never enable crawling.
    file=area/"proposal.json"
    state=read(file,{})
    if state and (day-date.fromisoformat(state["day"])).days<7:
        return
    if any(x["状態"]=="提案" for x in live.values()):
        return
    for r in rows:
        if not (r["news"] and r["discovery"] and r["score"]>=80 and r["day"]==str(day)):
            continue
        link=url(r["uid"])
        if any(x["情報源候補"]==link for x in live.values()):
            continue
        attrs={"調査したいこと":{"title":[rich("継続確認　"+r["title"][:160])]},
               "状態":{"select":{"name":"提案"}},"情報源候補":{"url":link}}
        pending=dict(day=str(day),source=r["uid"])
        save(file,pending)
        obj=api.send("pages",dict(parent=dict(type="data_source_id",data_source_id=cfg["source"]),
             properties={cfg["columns"][k]:v for k,v in attrs.items()},
             children=[block(rich("投資・提携の兆候。企業マスター未照合。"+r["action"],link))]))
        check=parse(api.send("pages/"+obj["id"]),cfg["columns"])
        if check["状態"]!="提案" or check["情報源候補"]!=link:
            raise RuntimeError("proposal readback")
        save(file,dict(pending,verified=obj["id"]))
        return


def attach_originals(api,rows):
    # picks() returns display copies with grouped references. Persist on the
    # source rows so recomputing the layout and resuming an edition agree.
    by_id={row["uid"]:row for row in rows}
    from src.intelligence_watch_brief import picks
    for row in picks(rows)[0]:
        try:
            page=api.send("pages/"+str(UUID(row["uid"])))
        except RuntimeError as exc:
            if str(exc).startswith(("Notion 404","Notion 403")):
                continue
            raise
        source=(page.get("properties",{}).get("URL") or {}).get("url")
        if (page.get("id")==str(UUID(row["uid"])) and isinstance(source,str)
                and re.fullmatch(r"https://[a-zA-Z0-9.-]+/[^\s?#]{1,1600}",source)):
            by_id[row["uid"]]["original"]=source


def run(api,area,cfg,db,public,day,now):
    start=time.monotonic()
    path=area/"delivery.json"
    log=read(path,{})
    if log and not (area/"pointer.json").exists():
        raise ValueError("missing front ownership")
    same=log.get("day")==str(day)
    if log.get("day","")>str(day):
        raise ValueError("older delivery")
    if same:
        verify(api,log["page"],read(area/log.get("snapshot",str(day)+".json"))["blocks"])
    answers,assigned,changes,errors,live=refresh(api,cfg,area,db,public,day,now)
    refreshed=time.monotonic()
    base=log.get("base",dict(day=str(day-timedelta(days=1)),known=log.get("known",{}))) if same else dict(day=log.get("day"),known=log.get("known",{}))
    rows=rank(window(db,day,base.get("day")),day,base.get("day"),base.get("known",{}),assigned)
    important={cfg["migrated"].get(pid,{}).get("qid",pid) for pid,r in live.items() if r["優先度"]=="高"}
    for row in rows:
        if important.intersection(row["topic"]):
            row["weights"]["priority"]=5
            row["score"]+=5
    rows.sort(key=lambda r:(-r["score"],r["uid"]))
    for row in rows:
        if row["news"]:
            body=db.execute("""SELECT b.clean FROM body_store b JOIN archive a USING(uid)
                         WHERE uid=? AND b.edited IS json_extract(a.doc,'$.edited')""",(row["uid"],)).fetchone()
            if body and body[0]:
                from src.intelligence_watch_brief import MEASURE
                row["body_measure"]=bool(MEASURE.search(body[0]))
                row["chart"]=comparable(body[0],row["day"] or "日付不明")
    ranked=time.monotonic()
    attach_originals(api,rows)
    edition=signature(["brief-v1.0.2-navigation",cfg.get("warning"),cfg.get("asof"),rows,sorted((q,a["signal"],a["settings"],a["text"]) for q,a in answers.items() if a.get("pid")),errors])
    if same and log.get("edition")==edition:
        if log.get("archive"):
            for child,expected in ((log["archive"],cfg["digest"]),(log["page"],log["archive"])):
                obj=api.send("pages/"+child)
                if obj["parent"].get("page_id")!=expected or obj.get("archived") or obj.get("in_trash"):
                    raise ValueError("changed hierarchy")
        ptr=read(area/"pointer.json")
        cur=api.send("blocks/"+ptr["block"])
        if cur.get("archived") or cur.get("in_trash") or cur.get("has_children") or cur["parent"].get("page_id")!=cfg["digest"] or digest(cur["paragraph"]["rich_text"])!=ptr["last"]:
            raise ValueError("changed front page")
        return dict(day=str(day),page=log["page"],already=True,errors=errors)
    name=f"{day:%Y.%m.%d}　｜　市場と企業の動き"

    parent=cfg["digest"]
    allblocks=list(api.children(parent))
    history=area/"archive.json"
    if cfg.get("asof"):
        # Keep new dated children off the dashboard; leave all existing children intact.
        state=read(history,{})
        if state.get("parent") and state["parent"]!=parent:
            raise ValueError("archive parent")
        if not state.get("id"):
            label="配信履歴　｜　日付別レポート"
            found=[x for x in allblocks if x["type"]=="child_page" and x["child_page"]["title"]==label]
            if len(found)>1 or (found and not state.get("creating")):
                raise ValueError("unmanaged archive")
            save(history,dict(parent=parent,creating=True))
            uid=found[0]["id"] if found else api.send("pages",dict(parent=dict(page_id=parent),
                              properties=dict(title=dict(title=[rich(label)]))))["id"]
            state=dict(parent=parent,id=uid)
            save(history,state)
        folder=api.send("pages/"+state["id"])
        if folder["parent"].get("page_id")!=parent or folder.get("archived") or folder.get("in_trash"):
            raise ValueError("archive changed")
        parent=state["id"]
        allblocks=list(api.children(parent))
    pending=area/(str(day)+"-"+edition+".json")
    if pending.exists():
        name=read(pending).get("name",name)
    elif same:
        name+="　改訂 "+now.strftime("%H:%M:%S")
    pages=[x for x in allblocks if x['type']=="child_page" and x['child_page']['title']==name]
    pending=area/(str(day)+"-"+edition+".json")
    if pending.exists():
        proposal=read(pending)
        blocks=proposal["blocks"]
        rows=proposal["rows"]
        now=datetime.fromisoformat(proposal["generated"])
    else:
        if pages:
            raise ValueError("existing page")
        blocks=layout(api,cfg,day,now,rows,answers,errors)
        save(pending,dict(name=name,rows=rows,blocks=blocks,generated=now.isoformat()))
    if len(pages)>1:
        raise ValueError("multiple pages")
    if not pages:
        pid=api.send("pages",dict(parent=dict(page_id=parent),properties=dict(title=dict(title=[rich(name)])),children=blocks))["id"]
    else:
        pid=pages[0]["id"]
    if api.send("pages/"+pid)["parent"].get("page_id")!=parent:
        raise ValueError("page parent")
    written=time.monotonic()
    verify(api,pid,blocks)
    verified=time.monotonic()
    archive=parent if parent!=cfg["digest"] else None
    parent=cfg["digest"]
    pointer=area/"pointer.json"
    # A recovered page retains its edition time. Stamp the dashboard when
    # switching to the verified page, which may be several minutes later.
    posted=datetime.now(JST) if cfg.get("live_clock") else now
    if posted.date()!=day:
        raise ValueError("day changed before publication")
    parts=front(cfg,day,posted,pid,rows,answers,errors)
    if not pointer.exists():
        if any(x["type"]=="paragraph" and plain(x).startswith("Today   /") for x in allblocks):
            raise ValueError("check pointer")
        first=api.append(parent,[block(*parts)],True)[0]
        save(pointer,dict(block=first['id'],last=digest(parts)))
    target=read(pointer)
    endpoint="blocks/"+target["block"]
    sync(pointer,dict(page=parent,block=target["block"]),parts,lambda:api.send(endpoint),
         lambda v:api.send(endpoint,{"paragraph":{"rich_text":v}},"PATCH"))
    from src.intelligence_watch_brief import picks
    primary,extra=picks(rows)
    report=primary+extra
    counts=dict(top=len(primary),extra=len(extra),
                grouped=sum(len(r.get("other",[]))+len(r.get("related",[])) for r in report),
                repeated_owner=sum(any(set(r["owners"])&set(x["owners"]) for x in report[:i]) for i,r in enumerate(report)),
                research=dict(Counter(a.get("kind","再照合なし") for a in answers.values())),
                source_error=sum(bool(a.get("source_error")) for a in answers.values()),
                direct=sum(bool(a.get("claims")) for a in answers.values()),
                indirect=sum(not a.get("claims") and any(z[1]=="B" for z in a.get("ledger",())) for a in answers.values()))
    result=dict(quality=counts,day=str(day),page=pid,errors=errors,updated=len(changes),verified=datetime.now(JST).isoformat(),calls=api.calls)
    result["timing"]=dict(research=refreshed-start,rank=ranked-refreshed,create=written-ranked,
                          verify=verified-written,front=time.monotonic()-verified,http=getattr(api,"http_seconds",None))
    save(path,dict(result,archive=archive,snapshot=pending.name,edition=edition,base=base,known={**log.get('known',{}),**{r['uid']:r['key'] for r in rows if r["news"]}}))
    propose(api,area,cfg,live,rows,day)
    return result


def publish(root,key,now):
    import sys
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"lib"))
    area=root/"bulletin"/"bi"
    with closing(sqlite3.connect((root/"watch.db").as_uri()+"?mode=ro",uri=True)) as db, \
         closing(sqlite3.connect((root/"public"/"public.db").as_uri()+"?mode=ro",uri=True)) as public:
        cfg=read(area/"config.json")
        db.execute("BEGIN")
        public.execute("BEGIN")
        stats=json.loads(db.execute("select report from runs order by started desc limit 1").fetchone()[0])
        asof=datetime.fromisoformat(stats["finished"]).astimezone(JST)
        if not stats["ok"] or asof.date()!=now.date() or stats["started"]!=read(root/"watch-run.json")["started"]:
            raise ValueError("awaiting verified upstream")
        cfg["asof"]=asof.strftime("%m/%d %H:%M")
        cfg["live_clock"]=True
        last=public.execute("select max(finished) from cycle where finished is not null").fetchone()[0]
        if not last or datetime.fromtimestamp(last,JST).date()!=now.date():
            cfg["warning"]="公式資料の当日照合は未完了。記事は上記時刻まで。"
        return run(Client(key),area,cfg,db,public,now.date(),now)
