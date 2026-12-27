import os,json,re,urllib.parse,base64,smtplib,ssl,html
from email.utils import parseaddr
from email.message import EmailMessage
from dataclasses import dataclass
from datetime import datetime,timezone,timedelta
from zoneinfo import ZoneInfo
from .adapters import request_json
from .models import now,dt,timestamp,norm,digest
from .matching import normalize

class MailWindowClosed(RuntimeError): pass
def check_mail_window(allowed):
    if allowed and not allowed(): raise MailWindowClosed("email window ended")

@dataclass
class Message:
    id: str
    sender: str
    subject: str
    text: str
    received: str
    url: str
    deadline: str=""
    authenticated: bool=False
    auth_evidence: str=""

def clean(text):
    text=re.sub(r"<(?:script|style|blockquote)\b[^>]*>.*?</(?:script|style|blockquote)>"," ",text or "",flags=re.I|re.S)
    text=html.unescape(re.sub(r"<[^>]*>"," ",text))
    return re.split(r"(?im)^\s*(?:>+|on .+ wrote:|-----original message-----|from:|kimden:)",text,maxsplit=1)[0][:20000]

def mime_text(payload):
    parts=[]
    def visit(p):
        if p.get("filename") or p.get("body",{}).get("attachmentId"): return
        if p.get("mimeType") in {"text/plain","text/html"}:
            data=p.get("body",{}).get("data","")
            if data and len(data)<100000:
                try: parts.append((p["mimeType"],base64.urlsafe_b64decode(data+"="*(-len(data)%4)).decode("utf-8","replace")))
                except (ValueError,UnicodeError): pass
        for part in p.get("parts",[]): visit(part)
    visit(payload)
    plain=[v for k,v in parts if k=="text/plain"]
    return clean("\n".join(plain or [v for k,v in parts]))

def assess_headers(headers,sender,trust_authserv=None):
    """Auth-Results are only trustworthy within a verified receiver trust boundary.
    Default remains advisory; an operator may configure the exact trusted authserv after verifying
    the provider strips spoofed headers. Ambiguous duplicates fail closed."""
    domain=parseaddr(sender)[1].lower().rpartition("@")[2]
    vals=[x.get("value","") for x in headers if x.get("name","").lower()=="authentication-results"]
    if not domain or not trust_authserv: return False,"No configured trusted inbound auth boundary"
    trusted=[v for v in vals if v.split(";",1)[0].strip().lower()==trust_authserv.lower()]
    if len(trusted)!=1: return False,"Missing or ambiguous receiver authentication results"
    result=trusted[0].lower()
    match=re.search(r"\bdmarc=pass\b[^;]*\bheader\.from=([a-z0-9.-]+)",result)
    if not match or match.group(1)!=domain: return False,"No exact DMARC-aligned sender evidence"
    if not re.search(r"\b(?:dkim|spf)=pass\b",result): return False,"No passing DKIM/SPF evidence"
    return True,"Configured receiver reports DMARC pass aligned to From; not independent signature verification"

class Gmail:
    name="gmail"
    def __init__(self,token=None,trust_authserv=None,allowed=None):
        self.trust_authserv=trust_authserv;self.allowed=allowed
        self.token=token or os.getenv("AJS_GMAIL_TOKEN")
        if not self.token:
            credentials={k:os.environ.get("AJS_GMAIL_"+k.upper()) for k in ["client_id","client_secret","refresh_token"]}
            if not all(credentials.values()): raise ValueError("Configure authorized Gmail read-only OAuth credentials")
            check_mail_window(self.allowed)
            self.token=request_json("https://oauth2.googleapis.com/token",data={**credentials,"grant_type":"refresh_token"})["access_token"]
    def messages(self,since):
        base="https://gmail.googleapis.com/gmail/v1/users/me/messages";page=None
        while True:
            params={"q":f"in:inbox after:{int(dt(since).timestamp())}","maxResults":100}
            if page: params["pageToken"]=page
            check_mail_window(self.allowed)
            data=request_json(base+"?"+urllib.parse.urlencode(params),token=self.token)
            for x in data.get("messages",[]):
                mid=x["id"]
                if not re.fullmatch(r"[A-Za-z0-9_-]+",mid): continue
                check_mail_window(self.allowed)
                msg=request_json(base+"/"+mid+"?format=full",token=self.token); payload=msg.get("payload",{})
                headers=payload.get("headers",[]); hdr={v["name"].lower():v["value"] for v in headers}
                sender=hdr.get("from",""); auth,proof=assess_headers(headers,sender,self.trust_authserv)
                stamp=datetime.fromtimestamp(int(msg["internalDate"])/1000,timezone.utc).isoformat()
                yield Message("gmail:"+mid,sender,hdr.get("subject",""),mime_text(payload) or clean(msg.get("snippet","")),stamp,"https://mail.google.com/mail/u/0/#inbox/"+mid,authenticated=auth,auth_evidence=proof)
            page=data.get("nextPageToken")
            if not page: break

class Outlook:
    name="outlook"
    def __init__(self,token=None,trust_authserv=None,allowed=None):
        self.trust_authserv=trust_authserv;self.allowed=allowed
        self.token=token or os.getenv("AJS_GRAPH_TOKEN")
        if not self.token: raise ValueError("Supply a refreshed delegated read-only Graph access token via secret provider")
    def messages(self,since):
        base="https://graph.microsoft.com/v1.0/me/mailFolders/inbox/messages"
        url=base+"?"+urllib.parse.urlencode({"$filter":f"receivedDateTime ge {dt(since).isoformat().replace('+00:00','Z')}","$select":"id,from,subject,body,bodyPreview,internetMessageHeaders,receivedDateTime,webLink","$top":100})
        while url:
            p=urllib.parse.urlsplit(url)
            if p.scheme!="https" or p.netloc!="graph.microsoft.com" or p.path!="/v1.0/me/mailFolders/inbox/messages": raise ValueError("Unexpected Graph pagination URL")
            check_mail_window(self.allowed)
            data=request_json(url,token=self.token)
            for x in data.get("value",[]):
                link=x.get("webLink","")
                if not link.startswith(("https://outlook.office.com/","https://outlook.live.com/","https://outlook.office365.com/")): link=""
                sender=x.get("from",{}).get("emailAddress",{}).get("address","")
                auth,proof=assess_headers(x.get("internetMessageHeaders",[]),sender,self.trust_authserv)
                yield Message("outlook:"+x["id"],sender,x.get("subject",""),clean(x.get("body",{}).get("content") or x.get("bodyPreview","")),x["receivedDateTime"],link,authenticated=auth,auth_evidence=proof)
            url=data.get("@odata.nextLink")

def classify(message):
    text=normalize(message.subject+" "+message.text)
    if re.search(r"not (?:moving forward|selected|advancing)|application (?:was |is )?(?:unsuccessful|rejected)|decided to (?:pursue|move forward with) other candidates|not proceed with your application|basvurunuz olumsuz|basvurunuz reddedildi|secilemediniz|solicitud rechazada|candidature non retenue|bewerbung abgelehnt|absage zu ihrer bewerbung",text): return "REJECTED"
    if re.search(r"offer letter|offer of employment|extend (?:you )?an offer|is teklifi|oferta de empleo|offre d emploi|stellenangebot",text): return "OFFER"
    if re.search(r"assessment|take home|coding challenge|degerlendirme|teknik sinav|evaluacion|prueba tecnica|evaluation|aufgabe",text): return "ASSESSMENT"
    if re.search(r"interview|schedule a call|mulakat|gorusme|entrevista|entretien|vorstellungsgesprach",text): return "INTERVIEW"
    if re.search(r"additional information|please provide|action required|deadline|reminder|ek bilgi|lutfen gonder|son tarih|hatirlatma|informacion adicional|fecha limite|recordatorio|informations complementaires|rappel|frist|erinnerung",text): return "NEEDS_INPUT"
    if re.search(r"application received|thank you for applying|received your application|basvurunuz alindi|solicitud recibida|candidature recue|bewerbung erhalten",text): return "SUBMITTED"
    return None

def extract_deadline(m):
    if m.deadline:
        try: return dt(m.deadline).isoformat()
        except ValueError: return None
    # Only explicit timezone-aware time with deadline context. Do not infer locale date or timezone.
    text=m.subject+" "+m.text
    labels=r"deadline|due|submit by|respond by|son tarih|en gec|fecha limite|plazo|date limite|frist"
    if not re.search(labels,normalize(text)): return None
    import unicodedata
    months=[("january","ocak","enero","janvier","januar"),("february","subat","febrero","fevrier","februar"),("march","mart","marzo","mars","marz"),("april","nisan","abril","avril"),("may","mayis","mayo","mai"),("june","haziran","junio","juin","juni"),("july","temmuz","julio","juillet","juli"),("august","agustos","agosto","aout"),("september","eylul","septiembre","septembre"),("october","ekim","octubre","octobre","oktober"),("november","kasim","noviembre","novembre"),("december","aralik","diciembre","decembre","dezember")]
    month_map={m:i for i,group in enumerate(months,1) for m in group}
    text="".join(c for c in unicodedata.normalize("NFKD",text) if not unicodedata.combining(c)).replace("ı","i")
    text=re.sub(r"\b(\d{1,2})[. ]+([A-Za-z]+)[ ,]+(\d{4})\b",
                lambda m:f"{m[3]}-{month_map[m[2].lower()]:02}-{int(m[1]):02}" if m[2].lower() in month_map else m[0],text)
    found=set()
    for match in re.finditer(r"\b(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}(?::\d{2})?)\s*(Z|UTC|GMT|[+-]\d{2}:?\d{2}|[A-Za-z]+/[A-Za-z_]+)\b",text,re.I):
        day,tm,tz=match.groups()
        try:
            local=datetime.fromisoformat(day+"T"+tm)
            if tz in {"Z","UTC","GMT"}: value=local.replace(tzinfo=timezone.utc)
            elif "/" in tz:
                zone=ZoneInfo(tz); a=local.replace(tzinfo=zone,fold=0); b=local.replace(tzinfo=zone,fold=1)
                if a.utcoffset()!=b.utcoffset() or a.astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None)!=local: continue
                value=a
            else: value=datetime.fromisoformat(day+"T"+tm+tz)
            found.add(value.astimezone(timezone.utc).isoformat())
        except (ValueError,KeyError): pass
    return next(iter(found)) if len(found)==1 else None

def monitor(store,provider,max_messages=100,allowed=None):
    if store.get("paused",False) or not store.get("email_consent",False): return {"paused_or_not_authorized":True}
    started=now();checkpoint=store.get("mail_checkpoint:"+provider.name,(started-timedelta(days=7)).isoformat())
    since=(dt(checkpoint)-timedelta(minutes=10)).isoformat()
    counts={"processed":0,"updates":0,"ambiguous":0,"actions":0}
    zone=ZoneInfo(store.get("profile",{}).get("timezone","UTC")); complete=True
    def incoming():
        nonlocal complete
        try:
            source=iter(provider.messages(since))
            while True:
                if allowed and not allowed(): complete=False;break
                if counts["processed"]>=max_messages: complete=False;break
                try: yield next(source)
                except StopIteration: break
        except MailWindowClosed: complete=False
    for m in incoming():
        if store.get("paused",False) or not store.get("email_consent",False) or (allowed and not allowed()): complete=False;break
        if store.db.execute("SELECT 1 FROM mail WHERE id=?",(m.id,)).fetchone(): continue
        kind=classify(m); candidates=[]; deadline=extract_deadline(m)
        if kind:
            domain=parseaddr(m.sender)[1].lower().rpartition("@")[2]
            for row in store.rows():
                if not store.previously_submitted(row["id"]) and row["status"] not in {"SUBMITTED","SUBMISSION_UNVERIFIED","INTERVIEW","ASSESSMENT","OFFER","REJECTED","CLOSED"}: continue
                j=json.loads(row["job"]); receipt=json.loads(row["receipt"] or "{}")
                if receipt.get("simulated") or row["status"]=="SIMULATED_SUBMITTED": continue
                receipt_id=str(receipt.get("application_id",""))
                text=m.subject+" "+m.text
                id_match=bool(receipt_id and re.search(r"(?<![\w-])"+re.escape(receipt_id)+r"(?![\w-])",text))
                role_match=bool(normalize(j["title"]) and re.search(r"(?<!\w)"+re.escape(normalize(j["title"]))+r"(?!\w)",normalize(text)))
                if j.get("employer_domain") and domain==j["employer_domain"].lower() and (id_match or role_match): candidates.append((row,j,id_match))
            if any(c[2] for c in candidates): candidates=[c for c in candidates if c[2]]
        with store.transaction():
            if len(candidates)==1:
                row,j,_=candidates[0]
                evidence={"message_id":m.id,"url":m.url,"received":m.received,"classification":kind,"authenticated":m.authenticated,"auth_evidence":m.auth_evidence,"deadline":deadline}
                if kind=="SUBMITTED":
                    if row["status"]=="SUBMISSION_UNVERIFIED": store.event(digest(row["id"]+":ack"),"Possible acknowledgment; independently verify: "+m.url)
                else:
                    reminder=bool(re.search(r"reminder|hatirlatma|recordatorio|rappel|erinnerung",normalize(m.subject+" "+m.text)))
                    key=kind+(":REMINDER" if reminder else "")+(":REVIEW" if not m.authenticated else "")
                    if not deadline and kind=="NEEDS_INPUT":
                        evidence["action_fingerprint"]=digest(normalize(m.subject+" "+m.text))
                    action=store.action(row["id"],key,deadline,evidence)
                    if action:
                        counts["actions"]+=1
                        suffix=(" Deadline in your timezone: "+dt(deadline).astimezone(zone).isoformat()) if deadline else " Check original for any deadline."
                        store.event(action,f"{j['employer']} — {j['title']}: {kind}"+(" (sender not independently verified)" if not m.authenticated else "")+". Review: "+m.url+suffix)
                    # Keep lifecycle monotonic; requests for input remain separate actions.
                    previous=store.get("status_evidence:"+row["id"],{})
                    fresh=not previous.get("received") or dt(m.received)>=dt(previous["received"])
                    rank={"SUBMITTED":0,"ASSESSMENT":1,"INTERVIEW":2,"OFFER":3}
                    state=row["status"]
                    advance=(kind=="REJECTED" and state in rank and state!="OFFER") or (kind in rank and state in rank and rank[kind]>rank[state])
                    if m.authenticated and fresh and advance:
                        store.update(row["id"],kind);store.put("status_evidence:"+row["id"],evidence);counts["updates"]+=1
            elif kind and len(candidates)>1:
                counts["ambiguous"]+=1;store.event(digest(m.id),"Ambiguous employer response; review original: "+m.url)
            store.db.execute("INSERT INTO mail VALUES (?,?)",(m.id,timestamp()));counts["processed"]+=1
    if complete: store.put("mail_checkpoint:"+provider.name,started.isoformat())
    counts["complete"]=complete
    return counts

def notify(store,allowed=None):
    if not store.get("notification_consent",False): return {"sent":0,"configured":False}
    host=os.getenv("AJS_SMTP_HOST"); target=store.get("config",{}).get("notify_to")
    if not host or not target: return {"sent":0,"configured":False}
    profile=store.get("profile",{})
    if target!=profile.get("email"): raise ValueError("Notifications must target confirmed candidate only")
    sent=0
    for row in store.db.execute("SELECT * FROM outbox WHERE state='PENDING'").fetchall():
        if (allowed and not allowed()) or not store.get("notification_consent",False): break
        store.db.execute("UPDATE outbox SET state='DELIVERY_UNVERIFIED' WHERE id=?",(row["id"],))
        msg=EmailMessage(); msg["From"]=os.environ["AJS_SMTP_FROM"]; msg["To"]=target
        msg["Subject"]="Job search update"; msg["Message-ID"]="<"+row["id"]+"@job-search.local>"; msg.set_content(row["text"])
        try:
            with smtplib.SMTP_SSL(host,int(os.getenv("AJS_SMTP_PORT","465")),context=ssl.create_default_context(),timeout=25) as smtp:
                smtp.login(os.environ["AJS_SMTP_USER"],os.environ["AJS_SMTP_PASSWORD"])
                if allowed and not allowed(): break
                smtp.send_message(msg)
            store.db.execute("UPDATE outbox SET state='SENT' WHERE id=?",(row["id"],)); sent+=1
        except Exception: pass # ambiguous delivery; never send duplicate automatically
    return {"sent":sent,"configured":True}
