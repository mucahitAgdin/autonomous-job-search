"""Public Himalayas read API and independently verified host-discovered ATS boards."""
import os,re,urllib.parse
from datetime import datetime,timezone
from .adapters import ATS,request_json,plain,APIError
from .models import Job,canonical,now,digest
from .matching import search_terms

def iso(value):
    try: return datetime.fromtimestamp(float(value),timezone.utc).isoformat()
    except (TypeError,ValueError,OverflowError,OSError): return ""

class Himalayas:
    name="himalayas"
    def __init__(self,profile,pages=3):
        self.profile=profile;self.pages=pages
        self.terms=search_terms(profile)[:12]
    def key(self):
        return digest("himalayas:"+repr((self.terms,self.profile["country"],self.pages)))
    def page(self,state):
        """Page/query cursor committed by engine only after all jobs are queued."""
        index=state.get("query",0); page=state.get("page",1)
        if index>=len(self.terms): return [],{"done":True}
        url="https://himalayas.app/jobs/api/search?"+urllib.parse.urlencode({"q":self.terms[index],"country":self.profile["country"],"sort":"recent","page":page})
        data=request_json(url,token=os.getenv("HIMALAYAS_API_KEY"))
        jobs=[]
        for x in data.get("jobs",[]):
            try:
                j=self.parse(x,url)
                if j: jobs.append(j)
            except (TypeError,ValueError,KeyError): continue
        if not data.get("jobs") or page>=self.pages:
            index+=1;page=1
        else: page+=1
        return jobs,{"query":index,"page":page,"done":index>=len(self.terms)}
    @classmethod
    def recheck(cls,job):
        guid=urllib.parse.urlsplit(canonical(job.requisition))
        if guid.hostname!="himalayas.app" or not re.fullmatch(r"/companies/[A-Za-z0-9_-]+/jobs/[A-Za-z0-9_-]+",guid.path): return None
        url="https://himalayas.app/jobs/api"+guid.path
        try: data=request_json(url,token=os.getenv("HIMALAYAS_API_KEY"))
        except APIError as exc:
            if exc.status in {404,410}: return None
            raise
        return cls.parse(data["job"],url)
    @staticmethod
    def parse(x,endpoint):
        # Terms: preserve the applicationLink, visible attribution, never extract a direct ATS link.
        raw=x["applicationLink"]; url=canonical(raw)
        if urllib.parse.urlsplit(url).hostname!="himalayas.app" or urllib.parse.urlsplit(url).path=="/": return None
        expires=iso(x.get("expiryDate")); locs=x.get("locationRestrictions")
        if not expires or datetime.fromisoformat(expires)<=now(): return None
        if not isinstance(locs,list): locs=None
        countries=(locs or ["*"]) if locs is not None else []
        tz=x.get("timezoneRestrictions")
        employment={"full time":"full-time","part time":"part-time","contractor":"contract"}.get(str(x.get("employmentType","")).lower(),str(x.get("employmentType") or "unknown").lower())
        j=Job(x["companyName"],x["title"],"himalayas",raw,plain(x.get("description","")),str(x.get("guid","")),", ".join(locs or []),countries,mode="remote",employment=employment,posted=iso(x.get("pubDate")),deadline=expires,active=True,verified=True,eligibility_confirmed=False,form_confirmed=False,source_evidence=endpoint,source_credit="Himalayas",location_verified=locs is not None,timezone_offsets=tz if isinstance(tz,list) else [],company_slug=x.get("companySlug",""),discovered_at=now().isoformat())
        return j

def board_from_host(employer,official_careers_url,board_url,evidence):
    """Host must independently verify an official careers page links to this public board.
    Never derive a direct employer destination from Himalayas output."""
    official=urllib.parse.urlsplit(canonical(official_careers_url))
    p=urllib.parse.urlsplit(canonical(board_url)); parts=p.path.strip("/").split("/")
    if official.hostname in {"himalayas.app","boards.greenhouse.io","job-boards.greenhouse.io","jobs.lever.co","jobs.ashbyhq.com"}: raise ValueError("Independent employer careers page required")
    hosts={"boards.greenhouse.io":"greenhouse","job-boards.greenhouse.io":"greenhouse","jobs.lever.co":"lever","jobs.ashbyhq.com":"ashby"}
    if p.hostname not in hosts or not parts[0] or not re.fullmatch(r"[A-Za-z0-9_-]+",parts[0]) or not employer.strip() or not evidence.strip(): raise ValueError("Verified official ATS board link and evidence required")
    return {"source":hosts[p.hostname],"board":parts[0],"employer":employer,"domain":official.hostname}

class DemoSource:
    def discover(self):
        end=(now()+__import__("datetime").timedelta(days=7)).isoformat()
        return [
            Job("Example Clinic","Registered Nurse","mock","https://clinic.example.invalid/nurse",countries=["CA"],required=["triage"],licenses=["RN"],work_authorization="CA",active=True,verified=True,eligibility_confirmed=True,form_confirmed=True,mode="remote",employment="full-time",required_fields=["name","email"],deadline=end),
            Job("US Clinic","Registered Nurse","mock","https://us.example.invalid/nurse",countries=["US"],active=True,verified=True,eligibility_confirmed=True,form_confirmed=True,mode="remote",employment="full-time"),
            Job("Example Hospital","Clinical Nurse","mock","https://hospital.example.invalid/nurse",countries=["CA"],active=True,verified=True,eligibility_confirmed=True,form_confirmed=True,mode="remote",employment="full-time")
        ]
