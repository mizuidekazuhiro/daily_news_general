"""Public publisher discovery. No Notion client, cookies, external model or search credentials."""
import hashlib
import ipaddress
import re
import socket
import ssl
import time
import urllib.parse as uri
import urllib.robotparser
import xml.etree.ElementTree as ET

import urllib3
from bs4 import BeautifulSoup

AGENT = "CompanyResearch"
SIZE = 36 * 1024 * 1024
SECRET = re.compile(r"(?:token|password|session|signature|api[_-]?key|authorization|credential|secret|email|auth|expires|signed)", re.I)
PAGING = re.compile(r"(?i)(?:[?&]page(?:number)?=\d+|/page/\d+|次へ|次のページ|\bnext\b|older (?:entries|posts))")
MENU = re.compile(r"(?i)(?:^|[/ _-])(?:ir|investor[^/]*|press|news|media|sustainab\w+|reports?|announcements?|catalog\w*|financial|products?|facilities|plants?|publications?|filings?|quarterly|transcript|release\w*|group|subsidiar\w*|rss|feed|sitemap|annual|disclosures?|stock.exchange|tenders?)(?:\b|_)|投資家|開示|製品|受注|決算|発表|調達|工場|関係会社|グループ|事業所|技術資料")
IGNORED = re.compile(r"(?i)\.(?:css|js|png|svg|webp|ico|jpg|jpeg|zip|mp3|mp4|gif|woff2?|aspx\.axd)(?:$|\?)")


def sha(b):
    return hashlib.sha256(b if isinstance(b, bytes) else b.encode()).hexdigest()


def clean(url):
    if len(url)>1800 or re.search(r'[\s\\\x00-\x1f]', url):
        raise ValueError("url")
    obj=uri.urlsplit(url)
    host=obj.hostname or ""
    if (obj.scheme!="https" or not re.fullmatch(r"[a-z0-9.-]+",host) or
            obj.port not in (None,443) or obj.username is not None or not "." in host):
        raise ValueError("origin")
    decoded=uri.unquote(obj.path)
    if any(x in decoded for x in ("\\","%","\x00","\r","\n","//")) or set(decoded.split("/")) & {".",".."}:
        raise ValueError("path")
    if SECRET.search(uri.unquote(obj.query)) or "@" in uri.unquote(url):
        raise ValueError("sensitive")
    return uri.urlunsplit(("https",host,uri.quote(decoded,safe="/~!$&'()*+,;=:-_"),obj.query,""))


def permitted(policy,url):
    obj=uri.urlsplit(clean(url))
    return any(re.fullmatch(rule,obj.path+("?"+obj.query if obj.query else ""),re.I)
               for rule in policy["allow"].get(obj.hostname,[]))


def transfer(url,headers,limit):
    # Resolve once and connect only to a checked address; verify the original TLS name.
    obj=uri.urlsplit(clean(url))
    hosts=[ipaddress.ip_address(row[4][0]) for row in socket.getaddrinfo(obj.hostname,443,type=socket.SOCK_STREAM)]
    if not hosts or any(not x.is_global or x.is_multicast or x.is_reserved for x in hosts):
        raise ValueError("address")
    pool=urllib3.HTTPSConnectionPool(str(hosts[0]),port=443,server_hostname=obj.hostname,
          assert_hostname=obj.hostname,ssl_context=ssl.create_default_context())
    try:
        resp=pool.urlopen("GET",obj.path+("?"+obj.query if obj.query else ""),
            headers={**headers,"Host":obj.hostname,"User-Agent":AGENT+"/1.0","Accept-Encoding":"identity"},
            retries=False,redirect=False,preload_content=False,timeout=urllib3.Timeout(connect=6,read=16))
        if resp.status!=200:
            return resp.status,resp.headers,b""
        if int(resp.headers.get("Content-Length",0))>limit or resp.headers.get("Content-Encoding","identity")!="identity":
            raise ValueError("size_or_encoding")
        started=time.monotonic()
        data=bytearray()
        for b in resp.stream(65536,decode_content=False):
            if len(data)+len(b)>limit or time.monotonic()-started>70:
                raise ValueError("size_or_timeout")
            data.extend(b)
        return resp.status,resp.headers,bytes(data)
    finally:
        pool.close()


class Fetcher:
    def __init__(self,maximum):
        self.robots={}
        self.next={}
        self.calls=0
        self.maximum=maximum
        self.blocked=set()

    def get(self,url,headers,limit):
        host=uri.urlsplit(url).hostname
        if self.calls>=self.maximum:
            raise RuntimeError("budget")
        if host in self.blocked:
            raise RuntimeError("paused")
        time.sleep(max(0,self.next.get(host,0)-time.monotonic()))
        self.calls+=1
        try:
            result=transfer(url,headers,limit)
            if result[0] in (429,503):
                self.blocked.add(host)
            return result
        finally:
            self.next[host]=time.monotonic()+3

    def fetch(self,policy,url,headers):
        for _ in range(4):
            url=clean(url)
            if not permitted(policy,url):
                raise PermissionError("redirect_review")
            host=uri.urlsplit(url).hostname
            if host not in self.robots:
                status,_,raw=self.get("https://"+host+"/robots.txt",{},512000)
                if status==404 or (status==403 and host in policy.get("linked_object_storage",[]) and not raw):
                    # An object bucket has no public directory. Only allow direct public PDFs
                    # linked by this issuer, never list the bucket or retry a refused object.
                    raw=b""
                elif status!=200 or b"<html" in raw.lower():
                    raise PermissionError("robots_"+str(status))
                rules=urllib.robotparser.RobotFileParser()
                rules.parse(raw.decode("utf-8-sig","replace").splitlines())
                self.robots[host]=rules
            rp=self.robots[host]
            if not rp.can_fetch(AGENT,url):
                raise PermissionError("robots")
            interval=max(3,rp.crawl_delay(AGENT) or 0)
            rate=rp.request_rate(AGENT)
            if rate:
                interval=max(interval,rate.seconds/max(1,rate.requests))
            if interval>30:
                raise PermissionError("rate_review")
            self.next[host]=self.next.get(host,0)+interval-3
            status,h,data=self.get(url,headers,SIZE)
            if status not in (301,302,303,307,308):
                return status,h,data,url
            url=uri.urljoin(url,h["Location"])
            headers={}
        raise ValueError("redirect_limit")


def listing(data,url):
    """Yield canonical outgoing links. A link is not proof of ownership."""
    def links():
        if re.search(rb"<(?:\w+:)?(?:urlset|sitemapindex|rss|feed|rdf:RDF)\b",data[:2048],re.I):
            if re.search(rb"<!\s*(?:DOCTYPE|ENTITY)|\x00",data,re.I):
                raise ValueError("xml")
            for e in ET.fromstring(data).iter():
                if e.tag.split("}")[-1] in ("loc","link","enclosure"):
                    yield e.get("href") or e.get("url") or e.text or "", "XML", True
            return
        soup=BeautifulSoup(data,"html.parser")
        # Some listings hydrate their links from JSON. Read text only, never execute script.
        parent_path=uri.urlsplit(url).path.rstrip("/")
        leaf=parent_path.split("/")[-1]
        if len(leaf)>=3:
            pattern=re.compile(r'"(?:url|href)"\s*:\s*"(/(?:[a-z]{2}/)?'+re.escape(leaf)+r'/[a-z0-9_-]{5,180}/?)"',re.I)
            for tag in soup.find_all("script"):
                if tag.get("src"):
                    continue
                for ref in pattern.findall((tag.string or "").replace(chr(92)+'"','"')):
                    # Relative CMS paths inherit this listing's language and parent.
                    if ref.startswith("/"+leaf+"/"):
                        ref=parent_path+ref[len(leaf)+1:]
                    if ref.startswith(parent_path+"/"):
                        yield ref.rstrip("/")+"/","embedded link",False
        for a in soup.select("a[href],link[rel~=next],link[type*=rss],link[type*=atom],iframe[src],object[data]"):
            label=a.get_text(" ",strip=True) or a.get("title","")
            yield a.get("href") or a.get("src") or a.get("data") or "",label,("next" in a.get("rel",[]))
    result={}
    for target,label,paging in links():
        if not target or target.startswith("#"):
            continue
        try:
            link=clean(uri.urljoin(url,target.strip().replace(" ","%20")))
        except ValueError:
            continue
        if link==url or IGNORED.search(link):
            continue
        kind=("pdf" if re.search(r"(?i)\.pdf(?:$|\?)|download\.php\?",link) else
              "index" if paging or PAGING.search(link+" "+label) or re.search(r"(?i)\.(?:xml|rss)$",link) else
              "section" if MENU.search(link+" "+label) else "linked")
        result[link]=kind
    return result

