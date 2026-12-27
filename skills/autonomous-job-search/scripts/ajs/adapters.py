"""Provider-neutral protocols and explicit read-only integrations."""
import os,json,re,urllib.request,urllib.parse,urllib.error,html
from typing import Protocol
from dataclasses import dataclass
from .models import Job,canonical
from .budget import CURRENT

class APIError(RuntimeError):
    def __init__(self,status,retry_after=None):
        self.status=status; self.retry_after=retry_after
        super().__init__(f"API HTTP {status}")
from importlib import import_module

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs): return None

def request_json(url, *, token=None, data=None):
    canonical(url)
    budget=CURRENT.get()
    if budget: budget.reserve("daily_requests")
    headers={"Accept":"application/json","User-Agent":"autonomous-job-search/0.2"}
    if token: headers["Authorization"]="Bearer "+token
    if data is not None: headers["Content-Type"]="application/x-www-form-urlencoded"
    req=urllib.request.Request(url,headers=headers,data=urllib.parse.urlencode(data).encode() if data is not None else None)
    try:
        with urllib.request.build_opener(NoRedirect()).open(req,timeout=30) as r:
            raw=r.read(12_000_001)
            if len(raw)>12_000_000: raise ValueError("Response exceeds size limit")
            return json.loads(raw)
    except urllib.error.HTTPError as e:
        raise APIError(e.code,e.headers.get("Retry-After") if e.headers else None) from None
    except urllib.error.URLError:
        raise RuntimeError("API network error") from None

def plain(text):
    return html.unescape(re.sub("<[^>]*>"," ",text or ""))[:20000]

class Source(Protocol):
    def discover(self) -> list[Job]: ...

@dataclass
class Receipt:
    application_id: str
    evidence: str
    confirmed: bool
    simulated: bool=False

class Submitter(Protocol):
    """Trusted, separately installed adapter; must verify live form, destination and eligibility."""
    simulated: bool
    def revalidate(self, job: Job, fields: dict) -> bool: ...
    def submit(self, job: Job, fields: dict, intent_id: str) -> Receipt: ...

def load_submitter(ref):
    # Explicit operator configuration only. Never load from job or mail content.
    module,sep,name=ref.partition(":")
    if not sep: raise ValueError("Adapter must be trusted module:class")
    return getattr(import_module(module),name)()

class MockSubmitter:
    simulated=True
    def __init__(self,uncertain=False): self.uncertain=uncertain; self.calls=0
    def revalidate(self,job,fields): return job.active and job.verified and job.form_confirmed
    def submit(self,job,fields,intent_id):
        self.calls+=1
        if self.uncertain: raise TimeoutError("Simulated timeout")
        return Receipt("mock-"+intent_id[:10],"Synthetic receipt",True,True)

class FixtureSource:
    def __init__(self,path): self.path=path
    def discover(self):
        from pathlib import Path
        return [Job(**j) for j in json.loads(Path(self.path).read_text())]

class ATS:
    def __init__(self,source,board,employer,domain):
        if source not in {"greenhouse","lever","ashby"} or not re.fullmatch(r"[A-Za-z0-9_-]+",board):
            raise ValueError("Unsupported source or board ID")
        if not re.fullmatch(r"[A-Za-z0-9.-]+\.[A-Za-z]{2,}",domain):
            raise ValueError("Provide independently verified employer domain")
        self.source,self.board,self.employer,self.domain=source,board,employer,domain
        self.employer_verified=False
    def discover(self):
        s,b=self.source,self.board
        if s=="greenhouse":
            endpoint=f"https://boards-api.greenhouse.io/v1/boards/{b}/jobs?content=true"
            items=request_json(endpoint)["jobs"]
        elif s=="lever":
            endpoint=f"https://api.lever.co/v0/postings/{b}?mode=json"
            items=request_json(endpoint)
        else:
            endpoint=f"https://api.ashbyhq.com/posting-api/job-board/{b}?includeCompensation=true"
            items=request_json(endpoint)["jobs"]
        return [j for x in items if (j:=self.parse(x,endpoint))]
    def parse(self,x,endpoint):
        s=self.source
        if s=="greenhouse":
            title,url,req,location,desc=x["title"],x["absolute_url"],str(x.get("id","")),x.get("location",{}).get("name",""),x.get("content","")
            mode,employment,posted,comp="unknown","unknown",x.get("first_published",""),""
            allowed={"boards.greenhouse.io","job-boards.greenhouse.io",self.domain}
        elif s=="lever":
            title,url,req,location,desc=x["text"],x["applyUrl"],x.get("id",""),x.get("categories",{}).get("location",""),x.get("descriptionPlain",x.get("description",""))
            mode,employment,posted,comp=x.get("workplaceType","unknown"),x.get("categories",{}).get("commitment","unknown"),"",""
            allowed={"jobs.lever.co","jobs.eu.lever.co",self.domain}
        else:
            if x.get("isListed") is False: return None
            title,url,req,location,desc=x["title"],x["applyUrl"],x.get("id",""),x.get("location",""),x.get("descriptionPlain",x.get("descriptionHtml",""))
            mode,employment,posted,comp=x.get("workplaceType","remote" if x.get("isRemote") else "unknown"),x.get("employmentType","unknown"),x.get("publishedAt",""),json.dumps(x.get("compensation",{}))
            allowed={"jobs.ashbyhq.com",self.domain}
        url=canonical(url)
        if urllib.parse.urlsplit(url).hostname not in allowed: return None
        normalized_emp={"fulltime":"full-time","full time":"full-time","parttime":"part-time","part time":"part-time"}
        employment=normalized_emp.get(str(employment).lower(),str(employment).lower())
        return Job(self.employer,title,s,url,plain(desc),req,location,mode=str(mode).lower(),employment=employment,posted=posted or "",compensation=comp,active=True,verified=True,employer_domain=self.domain,source_evidence=endpoint,employer_verified=self.employer_verified)
