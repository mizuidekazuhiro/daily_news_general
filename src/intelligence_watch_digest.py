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
from src.intelligence_watch_themes import collect,parse,INPUTS,due,following
from src.intelligence_watch_insights import signature,window,rank,answer,unique,JST,paired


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
    for q,u,raw,doc in db.execute("""SELECT topic,h.uid,h.detail,json_extract(a.doc,'$.title')
        FROM rq_hit h LEFT JOIN archive a USING(uid) ORDER BY json_extract(h.detail,'$.day') DESC,h.uid"""):
        h=json.loads(raw)
        results[q].append(dict(h,uid=u,title=doc or h.get("locator","")))
        if not h['weak']:
            assigned[u].add(q)
    refs=defaultdict(list)
    if public:
        x=public.execute("SELECT summary FROM cycle WHERE finished IS NOT NULL ORDER BY started DESC LIMIT 1").fetchone()
        if x:
            query="""SELECT s.url,s.issuer,v.revision,a.matches FROM source s JOIN version v USING(id)
                     JOIN answer a USING(id,at) WHERE v.at=(SELECT max(at) FROM version WHERE id=s.id)
                     AND a.config=? AND s.state='ACTIVE' ORDER BY v.at DESC"""
            for link,name,rev,hits in public.execute(query,(json.loads(x[0])['config'],)):
                for hit in json.loads(hits):
                    refs[hit["topic"]].append(dict(issuer=name,revision=rev,url=link,page=hit['page'],weak=hit['weak']))
    answers={}
    for q,fields in questions.items():
        review=policy.get('verified',{}).get(q,{})
        if review.get('title')!=fields[0] or review.get('query')!=fields[1]:
            review={}
        a=answer(fields,plans[q],results[q],refs[q],review)
        if review:
            a["text"]="確認時点の整理　"+a["text"]
        a.update(title=fields[0],review=review,settings=signature(fields),unclear=plans[q]["review"])
        answers[q]=a
    return stamp,answers,assigned


class Client:
    def __init__(self,key):
        self.headers={"Authorization":"Bearer "+key,"Notion-Version":"2025-09-03"}
        self.calls=0

    def send(self,path,body=None,method=None,files=None):
        method=method or ("GET" if body is None else "POST")
        for i in range(4):
            self.calls+=1
            time.sleep(.36)
            r=requests.request(method,"https://api.notion.com/v1/"+path,headers=self.headers,
                               json=body,files=files,allow_redirects=False,timeout=(8,45))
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
    if prev and prev['text']!=a['text']:
        body.append(block(rich("前回　"+prev["text"])))
    if a['trend']:
        body.append(block(rich("工程表現の候補　"+a['trend']+"。主体と時点は未確定。")))
    for name,link in a['review'].get("sources",[]):
        body.append(block(rich(name,link,"blue")))
    for key,label in [('support','支持表現'),('contrary','反対表現'),('refs','関連報道')]:
        if a[key]:
            x=a[key][0]
            if key=="refs" and x in a["support"]+a["contrary"]:
                continue
            body.append(block(rich(label+"の候補　"+x["day"]+"　"+x["title"],url(x["uid"]))))
    if a["docs"]:
        d=min(a["docs"],key=lambda d:d["weak"])
        body.append(block(rich("原資料の照合候補　"+d["issuer"]+"　p."+str(d["page"]),d['url']+'#page='+str(d['page']))))
    if not a['contrary']:
        body.append(block(rich("反対材料　検索範囲では特定できず。")))
    body.append(block(rich("次の確認　"+a['need'],color="orange")))
    return body


def update_row(api,cfg,pid,row,a,state,day,now):
    target="pages/"+str(UUID(pid))
    old=state.get(pid,{})
    current={k:row[k] for k in INPUTS}
    token=signature(current)
    if not due(row,day,old.get('token')!=token):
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
    changed=old.get('signal')!=a["signal"] or old.get("token")!=token
    status="要確認" if a["unclear"] else ("資料不足" if not (a['refs'] or a['review']) else
            "更新" if old.get('signal') and changed else "調査中")
    change=("初回照合" if not old.get("signal") else "設定変更後に再照合" if old.get('token')!=token else
            "関連根拠に差分。対象と時点を照合" if changed else "新しい直接根拠は未検出")
    if changed and old.get('signal'):
        added=set(a['trend'].split('、'))-set(old.get('trend','').split('、'))-{""}
        if added:
            change="新たな工程表現　"+"・".join(sorted(added))+"（帰属未確認）"
    if changed and old.get("signal") and a["review"]:
        change+="。従来の結論は再確認待ち"
    if changed:
        tag=day.isoformat()+"　"+change+"　"+signature([a["signal"],token,old.get("signal")])[:8]
        item=fold(tag,topic_body(a,old,change))
        match=[b for b in api.children(pid) if b["type"]=="toggle" and plain(b)==tag]
        if not match:
            match=api.append(pid,[item],True)
        verify(api,match[0]['id'],item['toggle']['children'])
    expected={'暫定回答':a['text'][:1850],'変化':change,'検索の解釈':a['phrases'][:1850],
              '次の確認':a['need'][:1850],'最終調査':str(day),'次回予定':str(following(row,day)),
              '判定':status,'最終進展':row['最終進展']}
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
    state[pid]=dict(token=token,signal=a["signal"],text=a["text"],trend=a["trend"],owned=expected)
    return changed


def read(path,default=None):
    return json.loads(path.read_text("utf8")) if path.exists() else default


def refresh(api,cfg,area,db,public,day,now):
    area.mkdir(parents=True,exist_ok=True)
    stamp,answers,assigned=values(db,public,cfg)
    settings=json.loads(db.execute("SELECT data FROM theme_config ORDER BY t DESC LIMIT 1").fetchone()[0])
    live=collect(api.send,cfg)
    status=area/"rows.json"
    state=read(status,{})
    changed=[]
    errors={}
    deadline=time.monotonic()+170
    def urgency(pair):
        pid,row=pair
        return (state.get(pid,{}).get("owned",{}).get("最終調査") or "",row["優先度"]!="高",pid)
    for pid,row in sorted(live.items(),key=urgency):
        q=cfg["migrated"].get(pid,{}).get("qid",pid)
        if q not in answers or settings.get(pid)!={k:row[k] for k in INPUTS}:
            continue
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
    return answers,assigned,changed,errors,live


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
    news=unique(r for r in rows if r['news'])
    hot=[r for r in news if r['score']>=65 or r['project'] or r['risk'] or r['label']=="記事改訂候補"]
    hot.sort(key=lambda r:(r['label']=='過去資料',-r["score"]))
    def entry(r):
        return block(rich(r['day'] or "日付未確認",color="gray"),rich("　"+r["title"],url(r["uid"]),"blue"))
    blocks=[block(rich(f"{day:%Y.%m.%d} 基準   /   {now:%m.%d %H:%M} JST 作成",color="gray"),
                  rich("　調査の追加・変更",url(cfg["database"]),"blue",True))]
    if errors:
        blocks.append(block(rich("継続調査に未反映の行があります。最終調査日を参照してください。",color="orange")))
    if hot:
        blocks.append(block(rich("注目の変化",color="blue"),kind="heading_2"))
        table=[]
        cells=[[rich(s,bold=True)] for s in ("区分","報道・原文","確認すること")]
        table.append(dict(type="table_row",table_row=dict(cells=cells)))
        for r in hot[:3]:
            cells=[[rich(r["label"],color="green")],[rich(r["title"],url(r["uid"]),"blue",True)],[rich(r["action"])]]
            table.append(dict(type="table_row",table_row=dict(cells=cells)))
        blocks.append(dict(type="table",table=dict(table_width=3,has_column_header=True,has_row_header=False,children=table)))
    else:
        blocks.append(block(rich("今回、新たに優先表示する変化はありません。")))
    for r in news:
        m=cfg.get('measurements',{}).get(r['uid'])
        if not m or m.get("revision")!=r["key"]:
            m=paired(r["title"],r["day"])
        if m:
            blocks.append(chart(api,m,url(r["uid"])))
            blocks.append(block(rich("　".join(f"{s} {b-a:+,}{m['unit']}"for s,a,b in m["data"]),color="green",bold=True)))
            break
    else:
        for r in hot:
            vals=re.findall(r"([^\s、。]{2,12})\s?(\d+(?:\.\d+)?[%％](?:増|減|高|安))",r["title"])
            if vals:
                blocks.append(block(rich("変化率　"+"　".join(" ".join(v) for v in vals),url(r["uid"]),"green",True)))
                break
    def section(label,group,count=8):
        if group:
            blocks.append(fold(label+"　"+str(len(group))+"件から", [entry(x) for x in group[:count]]))
    section("その他の重要候補",hot[3:],25)
    section("未登録の投資・提携候補",[r for r in news if r["discovery"] and r not in hot[:3]])
    section("続報とリスク",[r for r in news if (r["risk"] or r["project"]) and r not in hot[:3]])
    for start,name in [(day-timedelta(days=6),"直近7日・継続案件"),(day.replace(day=1),"月初来・投資と市場")]:
        selected=unique(r for r in rows if r['day'] and r["day"]>=str(start) and
                        ((r["project"] or r["topic"]) if name.startswith("直") else r["deal"] or r["discovery"]))
        section(name,selected)
    blocks.append(block(rich("調査テーマと回答履歴",url(cfg["database"]),"blue"),rich("　従来の監視レポート",url(cfg['report']),"gray")))
    return blocks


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


def run(api,area,cfg,db,public,day,now):
    path=area/"delivery.json"
    log=read(path,{})
    if log.get("day","")>=str(day):
        verify(api,log["page"],read(area/(log["day"]+".json"))["blocks"])
        return {"day":log["day"],"page":log["page"],"already":True}
    answers,assigned,changes,errors,live=refresh(api,cfg,area,db,public,day,now)
    rows=rank(window(db,day,log.get("day")),day,log.get("day"),log.get("known",{}),assigned)
    important={cfg["migrated"].get(pid,{}).get("qid",pid) for pid,r in live.items() if r["優先度"]=="高"}
    for row in rows:
        if important.intersection(row["topic"]):
            row["weights"]["priority"]=5
            row["score"]+=5
    rows.sort(key=lambda r:(-r["score"],r["uid"]))
    name=f"{day:%Y.%m.%d}　｜　市場と企業の動き"
    parent=cfg["digest"]
    allblocks=list(api.children(parent))
    pages=[x for x in allblocks if x['type']=="child_page" and x['child_page']['title']==name]
    pending=area/(str(day)+".json")
    if pending.exists():
        proposal=read(pending)
        blocks=proposal["blocks"]
        rows=proposal["rows"]
    else:
        if pages:
            raise ValueError("existing page")
        blocks=layout(api,cfg,day,now,rows,answers,errors)
        save(pending,dict(rows=rows,blocks=blocks))
    if len(pages)>1:
        raise ValueError("multiple pages")
    if not pages:
        pid=api.send("pages",dict(parent=dict(page_id=parent),properties=dict(title=dict(title=[rich(name)])),children=blocks))["id"]
    else:
        pid=pages[0]["id"]
    if api.send("pages/"+pid)["parent"].get("page_id")!=parent:
        raise ValueError("page parent")
    verify(api,pid,blocks)
    pointer=area/"pointer.json"
    parts=[rich(f"Today   /   {day:%m.%d}  市場と企業の動き",url(pid),"blue",True),
           rich("　調査テーマを追加",url(cfg["database"]),"green",True),
           rich("\n下の固定見本は12月17日時点。日々の更新は上のリンクから。",color="gray")]
    if not pointer.exists():
        if any(x["type"]=="paragraph" and plain(x).startswith("Today   /") for x in allblocks):
            raise ValueError("check pointer")
        first=api.append(parent,[block(*parts)],True)[0]
        save(pointer,dict(block=first['id'],last=digest(parts)))
    target=read(pointer)
    endpoint="blocks/"+target["block"]
    sync(pointer,dict(page=parent,block=target["block"]),parts,lambda:api.send(endpoint),
         lambda v:api.send(endpoint,{"paragraph":{"rich_text":v}},"PATCH"))
    result=dict(day=str(day),page=pid,errors=errors,updated=len(changes),verified=datetime.now(JST).isoformat(),calls=api.calls)
    save(path,dict(result,known={**log.get('known',{}),**{r['uid']:r['key'] for r in rows}}))
    propose(api,area,cfg,live,rows,day)
    return result


def publish(root,key,now):
    import sys
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"lib"))
    area=root/"bulletin"/"bi"
    with closing(sqlite3.connect((root/"watch.db").as_uri()+"?mode=ro",uri=True)) as db, \
         closing(sqlite3.connect((root/"public"/"public.db").as_uri()+"?mode=ro",uri=True)) as public:
        return run(Client(key),area,read(area/"config.json"),db,public,now.date(),now)
