"""Reader-facing edition. Display thresholds never apply to stored evidence."""
import re
from datetime import date,timedelta
from decimal import Decimal
from src.intelligence_watch_insights import unique
import json
from pathlib import Path

WORDS={k.casefold():v for k,v in json.loads(Path(__file__).with_name("watch_display_ja.json").read_text("utf8")).items()}

def translated(word):
    return WORDS.get(word.casefold(),word)



def indicators(a):
    # Ignore source IDs and line layout. A citation is not an event.
    facts=set()
    for c in a["claims"].values():
        facts.add((c["metric"],tuple(c["numbers"]),tuple(sorted(c["events"]))))
        context=tuple((field,str(c[field])) for field in (
            "maker","counterparty","stake","site","product","market","schedule","spec","issuer","kind"
        ) if c.get(field))
        if context:
            facts.add(("scope",str(context)))
    for x in a.get("specs",[]):
        values=tuple((k,str(x[k])) for k in ("company","site","maker","stage","products","dimensions") if x.get(k))
        targets=tuple(sorted(t["target"] for t in x.get("schedule",[])))
        if values or targets:
            facts.add(("scope",str((values,targets))))
    return sorted([list(map(str,f)) for f in facts])


def change_kind(old,a,token,day):
    if old.get("token")!=token and old.get("signal"):
        return "再確認","条件を変更。旧条件の回答は履歴に保存"
    if not (a["claims"] or a["review"]):
        return "資料不足",a["need"][:140]
    if "indicators" not in old:
        return "初回照合" if not old.get("signal") else "変化なし",""
    current=indicators(a)
    if current==old["indicators"]:
        if old.get("signal")!=a["signal"]:
            return "根拠追加" if set(a["claims"])-set(old.get("claims",[])) else "再確認",""
        return "変化なし",""
    core=lambda values:[x for x in values if x[0]!="scope"]
    if core(current)==core(old["indicators"]):
        if not any(x[0]=="scope" for x in old["indicators"]):
            return "再確認","比較項目の初回照合。案件の進展は未確認"
        return "再確認","対象・設備仕様・時期等の照合候補に差。過去の原資料と比較"
    fresh=[c for k,c in a["claims"].items() if k not in old.get("claims",[])]
    if not fresh:
        return "再確認","前回の記述を現行資料で再現できず"
    def describe(c):
        when=max((s["published"] or "" for s in c["sources"]),default="")[:10]
        detail="・".join([c["metric"],*c["numbers"][:3],*c["events"]])
        if not when or when>str(day):
            return "再確認","公表日未確認　"+detail
        if when<str(day-timedelta(days=1)):
            return "過去事実の新規確認",when+" 公表　"+detail
        if re.search("訂正|誤り|corrected|revised",c["quote"],re.I):
            return "訂正候補",detail
        if c["contrary"] or re.search("計画変更|下方修正|上方修正|reschedul",c["quote"],re.I):
            return "計画変更候補",detail
        return "新規事実候補",detail
    order=["訂正候補","計画変更候補","新規事実候補","再確認","過去事実の新規確認"]
    changes=sorted(set(map(describe,fresh)),key=lambda pair:(order.index(pair[0]),pair[1]))
    return changes[0][0],(changes[0][1]+"".join(" ／ "+k+" "+v for k,v in changes[1:]))[:700]


def headline(row):
    t=row["title"]
    if re.search(r"withdrawal|計画撤回",t,re.I) and "-" in t:
        return "撤回・撤退に関する報道　"+t
    if CHANGE.search(t) or CAUTION.search(t) or re.search(r"\b(?:not|no|won't|may|might|rejects?|rumou?rs?)\b",t,re.I):
        return t
    if row.get("tentative"):
        return "計画と実績を要照合　"+re.sub(r"した。?$","との報道",t)
    if re.search("[ぁ-んァ-ン一-龠]",t):
        return t
    m=re.search(r"^(.{2,32}?) wins (?:largest )?share of (.+?) import quota at (\d{1,12}(?:\.\d{1,8})?) million ton(?:ne)?s\.?$",t,re.I)
    if m:
        market,sep,product=m[2].partition(" ")
        scope=market+"の"+translated(product) if sep else market
        return f"{scope}輸入枠、{translated(m[1])}に{format((Decimal(m[3])*100).normalize(),'f')}万トンを配分との報道"
    m=re.search(r"^(.{2,38}?) (?:plans to invest|to invest|announces investment of) \$(\d{1,12}(?:\.\d{1,8})?) million\b",t,re.I)
    if m:
        amount=Decimal(m[2])*100
        tail=re.search(r"^ in (?:a )?(?:new )?(.{2,38}?) at (.{2,34})$",t[m.end():],re.I)
        if t[m.end():].strip(" .") and (not tail or re.search(r"[,;:$]|\b(?:but|or|and|denied|retracted|instead)\b",t[m.end():],re.I)):
            return t
        equipment=f"{translated(tail[2])}の{translated(tail[1])}に" if tail else ""
        size=(str(int(amount//10000))+"億" if amount>=10000 else "")
        if amount%10000:
            size+=format((amount%10000).normalize(),",f")+"万"
        return f"{translated(m[1])}、{equipment}{size}ドルを投資する計画"
    for key,label in [(r"tariff|duty","関税"),("quota","輸入枠"),(r"shut|halt|suspend","停止報道"),
                      ("invest","投資"),(r"acqui|merger","企業再編"),("price","価格"),("expan","増強関連")]:
        if re.search(key,t,re.I):
            return label+"　"+t
    return t


CORRECTION=re.compile("訂正|修正|確報|corrected|revised|final figures",re.I)
CAUTION=re.compile(r"停止.{0,6}回避|回避.{0,8}停止|中止せず|否定|見送り|撤回|再開|再稼働|den(?:y|ies|ied)|avoid|avert|resum|restart|no plans? to",re.I)
CHANGE=re.compile("中止|延期|停止|撤回|撤退|下方修正|事故|休止|cancel|postpon|suspend|shutdown|shut down|closure|explosion|withdraw",re.I)
ACTION=re.compile(r"締結|合意|発注|受注|着工|稼働開始|提携|資本参加|出資|買収|売却|値上げ|値下げ|価格改定|acquir|acquisition|partner(?:ship|s with)|joint venture|breaks ground|awards? contract|divest|commissions\b|初生産|初出荷|生産開始|初回生産|\bproduc(?:e[sd]?|ing) (?:its |the )?first\b|\bfirst (?:commercial )?(?:production|shipment)\b",re.I)
MEASURE=re.compile(r"\d[\d.,]*\s*(?:億|万|%|％|million|billion|tpa|ton|ドル|円)",re.I)


def merit(r):
    title=r["title"]
    measured=bool(MEASURE.search(title) or r.get("body_measure"))
    reversal=bool(CHANGE.search(title) or CAUTION.search(title))
    focus=bool(r["topic"] or r["project"] or r["discovery"] or r["risk"] or r["deal"])
    action=bool(ACTION.search(title))
    revision=bool(CORRECTION.search(title))
    if r["label"] in ("過去資料","記事改訂候補") and not revision:
        return None
    if re.search(r"社長賞|表彰|受賞| wins? (?:an? )?award",title,re.I) and not (action or reversal):
        return None
    if not (revision or reversal or action or (measured and (focus or r["score"]>=60)) or (focus and r["score"]>=85)):
        return None
    return r["score"]+max(30*reversal,24*revision,18*action,14*measured)+6*focus


def picks(rows):
    ranked=[(merit(r),r) for r in rows if r["news"]]
    fresh=unique(r for score,r in sorted(ranked,key=lambda x:(-(x[0] or 0),x[1]["uid"])) if score is not None)
    from src.intelligence_watch_events import group_reports
    fresh=group_reports(fresh)
    return fresh[:3],fresh[3:]


def reason(r):
    if re.search("withdrawal|撤回",r["title"],re.I):
        return "撤回の対象が申請か事業計画全体か、再申請の有無を確認"
    if CAUTION.search(r["title"]):
        return "回避・否定・再開の記述を原文で確認。操業停止や投資決定の確定は保留"
    if re.search(r"invest.* in (?:a )?new .* at ",r["title"],re.I):
        return "新設備の調達候補。新設分と更新分の内訳、入札時期を発表元で確認"
    s=r["action"].removeprefix("確認候補　")
    if s.startswith(("報道の","投資額")):
        return s
    if "対象の法人・範囲" in s:
        return "既存案件との関連を照合" if r["project"] else "対象範囲は原文で確認"
    return s


def signals(answers):
    return [a for a in answers.values() if a.get("pid") and a.get("change") and
            a.get("kind") in {"進捗","計画変更候補","訂正候補","判断変更","新規事実候補"}]


def periods(rows,day):
    current=day.replace(day=1)
    start=current-timedelta(days=1)
    week=day-timedelta(days=6)
    result=[]
    for title,first,last in [("直近7日",week,day),("前月・暦月",start.replace(day=1),start),
                             ("月初来・未確定",current,day)]:
        group=unique(r for r in rows if r.get("day") and str(first)<=r["day"]<=str(last))
        if group:
            stats=[("案件関連",sum(bool(r["project"]) for r in group)),("投資報道",sum(bool(r["deal"]) for r in group)),
                   ("リスク候補",sum(bool(r["risk"]) for r in group))]
            result.append((f"{title}　{first:%m/%d}–{last:%m/%d}","　".join(f"{k} {n}件" for k,n in stats)))
    return result


SECTIONS = (
    ("通商・規制",r"輸入枠|通商|関税|輸入規制|反ダンピング|\b(?:tariffs?|quotas?|sanctions?|duty)\b"),
    ("建設・開発",r"建設計画|建設需要|事前申請|preapplication|planning commission"),
    ("操業・供給リスク",r"事故|操業|休止|停止|火災|閉鎖|shutdown|closur|strike|fire\b|explosion"),
    ("企業戦略・提携",r"提携|買収|売却|出資|統合|撤退|acquir|merger|divest|joint venture|acquisition"),
    ("投資・設備",r"設備|投資|増設|能力増|新工場|増強|発注|着工|新設|製鉄所|\binvest(?:s|ing|ed|ments?)?\b|expan|capacity|mill\b|furnace"),
    ("価格・需給",r"販売|価格|市況|出荷|生産|値上|値下|需要|在庫|転嫁|コスト|稼働率|輸[出入]|不足|枯渇|受注|前年同期|price|demand|output|shipment|inventor"),
    ("金融・企業財務",r"株主|株価|利上げ|利下げ|議決権|資金調達|金利|差し押|黒字|赤字|利益|決算|\b(?:shares?|profits?|earnings|debt|dividends?)\b"),
    ("政策・国際情勢",r"外相|首脳|協議|停戦|政府|閣議|法案|議会|大統領|制裁|密輸|規制|\b(?:election|policy|government|trade talks)\b"),
    ("技術・新事業",r"技術|開発|実証|新事業|technology|innovati"),
)


def section(r):
    for source in (r["title"],r.get("event_lead","")[:160]):
        for name,pattern in SECTIONS:
            if re.search(pattern,source,re.I):
                return name
    return "その他の動き"


def extra_section(r,top):
    # A navigation aid only. Do not infer a shared event or change the ranking.
    if any(r.get("day") and r["day"]==lead.get("day") and
           set(r.get("owners",())).intersection(lead.get("owners",())) for lead in top):
        return "主要記事と同じ企業の報道（別案件を含む）"
    return section(r)


def readable(text):
    return re.sub(r"億(\d{4})万",lambda m:"億"+format(int(m[1]),",")+"万",text)


def story(r):
    """Condense attributable fragments only. Retain original wording on ambiguity."""
    title=headline(r)
    lead=r.get("event_lead","")
    focus=reason(r)
    facts=""
    field=section(r)
    place=re.search(r"[（(]([^（）()\s、]{2,8})[）)]は\d+日",lead)
    if place and place[1] in WORDS.values() and re.search(r"国$|日本$",place[1]):
        field=place[1]+"　／　"+field
    filing=re.search(r"\bsubmitted a preapplication\b[^.]{0,210}? in ([A-Z][a-z]+(?: [A-Z][a-z]+){0,3} (?:Township|County|City))\b[^.]{0,120}?then withdrew it from a (?:\w+ )?meeting\b",lead)
    if filing and not re.search(r"\b(?:not|never|den(?:ied|ies)|retracted|false)\b",lead,re.I) and re.search(r"data[- ]cent(?:er|re)",r["title"],re.I):
        title=filing[1]+"のデータセンター計画、会議から事前申請を取り下げ"
        facts="取り下げの対象は事前申請。事業全体の中止は確認できていません。"
        focus="再申請の有無と着工時期への影響"
    elif "輸入枠" in title and re.search("quota",r["title"],re.I):
        penalty=re.search(r"shipments above the limit face a (\d+(?:\.\d+)?%) duty",lead,re.I)
        facts=("枠を超えた出荷には"+penalty[1]+"の関税がかかるとの報道。" if penalty else "")+"国別の割当と実際に使える残枠は別です。"
        focus="品種別の残枠と枠外関税を含む着地価格"
    elif r.get("site") and r.get("amount") and not r.get("tentative") and not CAUTION.search(lead):
        sentences=[v.strip() for v in lead.split("。")[:-1] if 0<len(v.strip())<=95]
        specific=next((v for v in sentences if r["site"] in v and "投資" in v and "発表" in v),"")
        if specific:
            detail=sentences[sentences.index(specific)+1:][:3]
            facts=readable(specific.removeprefix("国際"))+"。"
            for line in detail:
                if re.fullmatch(r"(?:20\d\d年.{1,12}の稼働を予定している|投資額には.{1,48}初期投資を含む)",line):
                    facts+=line+"。"
                elif not re.fullmatch(r".{1,35}供給能力を強化する",line):
                    break
            focus="設備の発注範囲と、稼働後に供給を開始できる時期"
    return field,readable(title),readable(facts),readable(focus)
