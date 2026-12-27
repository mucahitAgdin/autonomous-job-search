from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode
import re, hashlib, json

def now():
    return datetime.now(timezone.utc)

def timestamp():
    return now().isoformat()

def dt(value):
    d = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if d.tzinfo is None:
        raise ValueError("Timestamp must have timezone")
    return d.astimezone(timezone.utc)

def canonical(url):
    p = urlsplit(url)
    if p.scheme != "https" or not p.hostname or p.username or p.password or p.port not in (None, 443):
        raise ValueError("Expected public HTTPS application URL")
    query = [(k,v) for k,v in parse_qsl(p.query) if not (k.lower().startswith("utm_") or k.lower() in {"source","ref","gh_src"})]
    return urlunsplit(("https", p.hostname.lower(), p.path.rstrip("/") or "/", urlencode(sorted(query)), ""))

def norm(value):
    return " ".join(re.findall(r"\w+", value.casefold()))

def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()

def validate_profile(p):
    for k in ("candidate_id","name","email","country","roles","skills","work_authorized","timezone"):
        if k not in p or (not p[k] and k not in {"skills","work_authorized"}):
            raise ValueError(f"Missing profile field: {k}")
    for field in ("roles","skills","work_authorized","licenses","approved_adjacent_roles","target_countries","target_locations","industries","modes","employment_types"):
        value=p.get(field,[])
        if not isinstance(value,list) or not all(isinstance(s,str) and s.strip() for s in value): raise ValueError(f"{field} must contain strings")
    if not all(isinstance(p[k],str) and p[k].strip() for k in ("candidate_id","name","email","country","timezone")) or "@" not in p["email"]:
        raise ValueError("Invalid candidate identity fields")
    threshold=p.get("match_threshold",0.6)
    if not isinstance(threshold,(int,float)) or not 0<=threshold<=1: raise ValueError("Invalid match threshold")
    if not isinstance(p.get("confirmed"), bool) or not p["confirmed"]:
        raise ValueError("Confirm candidate profile first")
    from zoneinfo import ZoneInfo
    ZoneInfo(p["timezone"])
    return p

@dataclass
class Job:
    employer: str
    title: str
    source: str
    url: str
    description: str = ""
    requisition: str = ""
    location: str = ""
    countries: list = field(default_factory=list)
    mode: str = "unknown"
    employment: str = "unknown"
    required: list = field(default_factory=list)
    preferred: list = field(default_factory=list)
    licenses: list = field(default_factory=list)
    work_authorization: str = ""
    compensation: str = ""
    timezone: str = ""
    hours: str = ""
    posted: str = ""
    deadline: str = ""
    active: bool = False
    verified: bool = False
    eligibility_confirmed: bool = False
    form_confirmed: bool = False
    terms_confirmed: bool = False
    questions: list = field(default_factory=list)
    required_fields: list = field(default_factory=list)
    employer_domain: str = ""
    source_evidence: str = ""
    sensitive: bool = False
    suspicious: bool = False
    source_credit: str = ""
    location_verified: bool = False
    timezone_offsets: list = field(default_factory=list)
    company_slug: str = ""
    employer_verified: bool = False
    eligibility_evidence: str = ""
    form_evidence: str = ""
    discovered_at: str = ""
    industry: str = ""
    seniority: str = ""

    def signature(self):
        return digest(json.dumps([self.source,self.employer,self.title,self.requisition,canonical(self.url),self.description,self.location,self.posted,self.employer_domain,self.source_evidence,self.source_credit],ensure_ascii=False))

    def keys(self):
        return [digest("url:"+canonical(self.url)), digest("role:"+norm(self.employer)+"|"+norm(self.title)+"|"+norm(self.location))] + ([digest("req:"+norm(self.employer)+"|"+self.requisition.casefold())] if self.requisition else [])

    @property
    def id(self):
        return self.keys()[0]
