"""Reader-facing edition. Display thresholds never apply to stored evidence."""
import re
from datetime import date,timedelta
from decimal import Decimal
from src.intelligence_watch_insights import unique


def indicators(a):
    # Ignore source IDs and line layout. A citation is not an event.
    facts=set()
    for c in a["claims"].values():
        facts.add((c["metric"],tuple(c["numbers"]),tuple(sorted(c["events"]))))
    return sorted([list(map(str,f)) for f in facts])


def change_kind(old,a,token,day):
    if old.get("token")!=token and old.get("signal"):
        return "再確認","条件を変更。旧条件の回答は履歴に保存"
    if not (a["claims"] or a["review"]):
        return "資料不足",a["need"][:140]
    if "indicators" not in old:
        return "初回照合" if not old.get("signal") else "変化なし",""
    if indicators(a)==old["indicators"]:
        if old.get("signal")!=a["signal"]:
            return "根拠追加" if set(a["claims"])-set(old.get("claims",[])) else "再確認",""
        return "変化なし",""
    fresh=[c for k,c in a["claims"].items() if k not in old.get("claims",[])]
    if not fresh:
        return "再確認","前回の記述を現行資料で再現できず"
    c=max(fresh,key=lambda v:(v["contrary"],max(s["published"] or "" for s in v["sources"])))
    when=max(s["published"] or "" for s in c["sources"])[:10]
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


def headline(row):
    t=row["title"]
    if row.get("tentative"):
        return "計画と実績を要照合　"+re.sub(r"した。?$","との報道",t)
    if re.search("[ぁ-んァ-ン一-龠]",t):
        return t
    m=re.search(r"^(.{2,32}?) wins (?:largest )?share of (.+?) import quota at ([\d.]+) million ton(?:ne)?s\b",t,re.I)
    if m:
        return f"{m[2]}の輸入枠、{m[1]}向け{format((Decimal(m[3])*100).normalize(),'f')}万トン"
    m=re.search(r"^(.{2,38}?) (?:plans to invest|to invest|announces investment of) \$(\d+(?:\.\d+)?) million\b",t,re.I)
    if m:
        amount=Decimal(m[2])*100
        tail=re.search(r"^ in (?:a )?(?:new )?(.{2,38}?) at (.{2,34})$",t[m.end():],re.I)
        equipment=f"　{tail[2]}の{tail[1]}" if tail else ""
        size=(str(int(amount//10000))+"億" if amount>=10000 else "")
        if amount%10000:
            size+=format((amount%10000).normalize(),"f")+"万"
        return f"{m[1]}、{size}ドルの投資計画"+equipment
    for key,label in [(r"tariff|duty","関税"),("quota","輸入枠"),(r"shut|halt|suspend","停止報道"),
                      ("invest","投資"),(r"acqui|merger","企業再編"),("price","価格"),("expan","増強関連")]:
        if re.search(key,t,re.I):
            return label+"　"+t
    return t


def picks(rows):
    news=unique(sorted((r for r in rows if r["news"]),key=lambda r:(-r["score"],r["uid"])))
    def merit(r):
        # An edited article or an old document alone does not establish a change.
        measured=bool(re.search(r"\d[\d.,]*\s*(?:億|万|%|％|million|billion|tpa|ton|ドル|円)",r["title"],re.I))
        reversal=bool(re.search("中止|延期|停止|撤回|撤退|下方修正|cancel|postpon|suspend|shutdown",r["title"],re.I))
        focus=bool(r["topic"] or r["project"] or r["discovery"] or r["risk"] or r["deal"])
        if re.search(r"社長賞|表彰|受賞| wins? (?:an? )?award",r["title"],re.I) and not (measured or reversal):
            return 0,False
        return (reversal*30+measured*18+focus*6+r["score"]+min(10,r["weights"].get("priority",0)),
                reversal or (measured and (focus or r["score"]>=60)) or (focus and r["score"]>=85))
    fresh=sorted([r for r in news if r["label"] not in ("過去資料","記事改訂候補") and merit(r)[1]],
                 key=lambda r:(-merit(r)[0],r["uid"]))
    top=[]
    for r in fresh:
        if any(set(x["owners"]) & set(r["owners"]) for x in top):
            continue
        top.append(r)
        if len(top)==3:
            break
    # Keep additional sources under the same publisher/entity without
    # assuming two stories are about the same transaction.
    more=[]
    for r in fresh:
        if r in top:
            continue
        parent=next((x for x in top+more if set(x["owners"]) & set(r["owners"])),None)
        if parent is not None:
            parent.setdefault("related",[]).append(r["uid"])
        else:
            more.append(r)
    return top,more


def reason(r):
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
