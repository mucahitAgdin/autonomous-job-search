"""Candidate-side browser execution. A trusted host verifies listing/portal restrictions.
No password handling, bypasses, arbitrary scripts, or unverified receipt claims.
"""
import hashlib,json,os,re,importlib.util
from dataclasses import asdict,replace
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit
from .models import Job,canonical,dt,now,digest,norm
from .matching import evaluate,prepare,title_key,country,SENSITIVE,normalize
from .budget import StopBudget
from .adapters import Receipt

WAITING={"AWAITING_LOGIN","AWAITING_USER","NEEDS_INPUT","BLOCKED"}
SAFE_FIELDS={"name","first_name","last_name","email","phone","resume","answers"}
SOURCES={"official","greenhouse","lever","ashby"}
class Blocked(Exception):
    def __init__(self,status,reason,url=""):
        self.status,self.reason,self.url=status,reason,url
        super().__init__(reason)

def profile_digest(p):
    return digest(json.dumps(p,sort_keys=True,ensure_ascii=False))
def resume_digest(p):
    if not p.get("resume_path"): return ""
    path=Path(p["resume_path"]).expanduser()
    if not path.is_file() or path.stat().st_size>20_000_000: raise ValueError("CV must be an existing private file up to 20 MB")
    return hashlib.sha256(path.read_bytes()).hexdigest()

def auth_base(store,p,job,simulated=False):
    a=store.get("authorization",{})
    try:
        return bool(a.get("enabled") and a.get("mode")=="automatic" and a.get("execution")=="browser"
            and a.get("scope_type")=="search_policy" and a.get("candidate_id")==p["candidate_id"]
            and a.get("profile_digest")==profile_digest(p) and a.get("resume_sha256","")==resume_digest(p)
            and dt(a["expires"])>now() and not store.get("paused",False)
            and bool(a.get("simulation",False))==simulated and job.source in a["sources"]
            and (job.source in SOURCES or simulated and job.source=="mock"))
    except (ValueError,KeyError,OSError): return False

def permitted(store,p,j,fields,simulated=False):
    if not auth_base(store,p,j,simulated): return False
    a=store.get("authorization")
    if not (j.employer_verified and j.eligibility_evidence and j.form_evidence and j.form_confirmed
            and j.employer_domain and evaluate(p,j)["eligible"]): return False
    if j.employer not in a.get("employers",[]) and j.employer_domain not in a.get("employer_domains",[]) and a.get("verified_employers_only") is not True: return False
    if title_key(j.title) not in {title_key(x) for x in a.get("roles",[])}: return False
    if not ({"*"}&set(j.countries) or {country(x) for x in j.countries}&{country(x) for x in a.get("countries",[])}): return False
    if j.mode not in a.get("modes",[]) or j.employment not in a.get("employment_types",[]): return False
    if j.sensitive or any(SENSITIVE.search(normalize(q)) for q in j.questions): return False
    if not set(fields)<=set(a.get("share_fields",[])): return False
    return all(q in a.get("approved_answers",{}) and fields.get("answers",{}).get(q)==a["approved_answers"][q] for q in j.questions)

def origin(url,synthetic=False):
    p=urlsplit(url)
    if synthetic and p.scheme=="http" and p.hostname=="127.0.0.1" and p.port and not p.username and not p.password:
        return f"http://127.0.0.1:{p.port}"
    canonical(url)
    import ipaddress
    h=p.hostname.lower().rstrip(".")
    if "." not in h or h.endswith((".local",".localhost",".internal",".lan")):
        raise ValueError("Expected public application origin")
    try:ip=ipaddress.ip_address(h)
    except ValueError:ip=None
    if ip is not None and not ip.is_global:raise ValueError("Private application origin prohibited")
    return "https://"+p.hostname.lower()

def validate_portal(job,r,synthetic=False):
    """Manifest from trusted operator/host, NOT from listing content. Exact link and fresh evidence."""
    if job.source not in SOURCES and not (synthetic and job.source=="mock"): raise ValueError("Unsupported source/destination")
    if not job.employer_verified or not job.eligibility_evidence or not job.active or not job.verified or not (job.source_evidence or synthetic): raise ValueError("Verified official listing and eligibility evidence required")
    if not job.employer_domain or job.employer_domain=="himalayas.app": raise ValueError("Independent employer domain required")
    if r.get("listing_signature")!=job.signature() or r.get("automation_permitted") is not True: raise ValueError("Current listing and positive automation permission required")
    if not all(isinstance(r.get(k),str) and r[k].strip() for k in ("restriction_evidence","link_evidence","official_careers_url","application_url","expires","form_id","submit_label","job_marker")): raise ValueError("Incomplete portal evidence")
    if not now()<dt(r["expires"])<=now()+timedelta(days=7): raise ValueError("Portal verification expiry must be within seven days")
    if urlsplit(canonical(r["official_careers_url"])).hostname!=job.employer_domain: raise ValueError("Official employer domain mismatch")
    app_origin=origin(r["application_url"],synthetic)
    if app_origin=="https://himalayas.app": raise ValueError("Do not automate protected provider pages")
    if "login_url" in r and origin(r["login_url"],synthetic)!=app_origin: raise ValueError("Login handoff URL must be on verified application origin")
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,99}",r["form_id"]):raise ValueError("Expected exact HTML element ID or stable native form reference")
    observed=r.get("receipt_mode")=="host_observed"
    if observed and r.get("native_only") is not True:raise ValueError("Observed confirmation requires trusted native host")
    if not observed:
        if not isinstance(r.get("receipt_id"),str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,99}",r["receipt_id"]):raise ValueError("Expected exact receipt element ID")
        if not isinstance(r.get("receipt_pattern"),str) or len(r["receipt_pattern"])>250:raise ValueError("Invalid receipt pattern")
        pattern=re.compile(r["receipt_pattern"])
        if "id" not in pattern.groupindex:raise ValueError("Receipt pattern must capture employer application ID as named group id")
    fields=r.get("fields")
    if not isinstance(fields,dict) or not fields or len(fields)>50: raise ValueError("Verified form field mapping required")
    labels=r.get("field_labels",{})
    if not isinstance(labels,dict) or set(labels)!=set(fields) or any(not isinstance(x,str) or not x.strip() or len(x)>500 for x in labels.values()):raise ValueError("Exact observed label for each mapped field required")
    if norm(job.title) not in norm(r["job_marker"]) and not (job.requisition and job.requisition in r["job_marker"]):raise ValueError("Job identity marker must include role or requisition")
    for name,key in fields.items():
        if not re.fullmatch(r"[A-Za-z0-9_.\[\]-]{1,120}",name): raise ValueError("Expected exact HTML field name")
        if not isinstance(key,str) or key not in SAFE_FIELDS-{"answers"} and not key.startswith("answer:"): raise ValueError("Only approved ordinary field mappings allowed")
        if key.startswith("answer:") and (not key[7:].strip() or SENSITIVE.search(normalize(key[7:]))): raise ValueError("Sensitive or empty answer mapping")
    if not isinstance(r.get("required",[]),list) or not set(r.get("required",[]))<=set(fields): raise ValueError("Invalid mandatory field map")
    return r

def register(store,job,rule,synthetic=False):
    validate_portal(job,rule,synthetic)
    with store.transaction():
        prior=store.find(job)
        if prior and store.previously_submitted(prior): return {"duplicate":True,"id":prior}
        store.put("portal:"+job.id,rule)
        if prior:
            old=store.row(prior)
            jid=store.record(job,old["status"] if old["status"] in {"AWAITING_LOGIN","AWAITING_USER"} else "DRAFT",{"portal_verified":True})
        else:jid=store.record(job,"DRAFT",{"portal_verified":True})
        # Refresh a waiting record only when host has new evidence, but never reset submitted.
        store.queue(job)
        store.put("completed_window",None)
    return {"registered":True,"id":jid}

def strong_duplicate(store,job):
    """Conservative company/normalized role comparison across imported receipts and submissions.
    Separate requisitions at the same employer/title require explicit review, not automatic resend.
    """
    for row in store.rows():
        if not store.previously_submitted(row["id"]) and row["status"] not in {"SUBMITTED","CONFIRMED","INTERVIEW","ASSESSMENT","OFFER","REJECTED","CLOSED","SIMULATED_SUBMITTED","SUBMISSION_UNVERIFIED"}: continue
        previous=Job(**json.loads(row["job"]))
        same_employer=norm(previous.employer)==norm(job.employer) or (previous.employer_domain and previous.employer_domain==job.employer_domain)
        if set(previous.keys())&set(job.keys()) or same_employer and title_key(previous.title)==title_key(job.title): return row["id"]
    return None

def validate_controls(meta,rule,url,personal_completed=()):
    """Validate exact actual form controls before any private data is released."""
    required=set(rule.get("required",[])); mapped={};questions=[]
    for m in meta:
        name=m["name"]; key=rule["fields"].get(name)
        if m["required"]: required.add(name)
        if m["required"] and (SENSITIVE.search(normalize(m["label"]+" "+name)) or m["type"] in {"checkbox","radio","password"}):
            if name in personal_completed and m["type"]!="password":
                required.discard(name);continue
            raise Blocked("AWAITING_USER","Sensitive, consent or personal declaration requires candidate action: "+(m["label"] or name),url)
        if key and key.startswith("answer:") and name not in required:continue
        if key:
            if normalize(m["label"])!=normalize(rule["field_labels"][name]):raise Blocked("BLOCKED","Mapped field label changed: "+name,url)
            if name in mapped or m["type"] not in {"text","email","tel","url","number","textarea","select-one","file","search"}:
                raise Blocked("BLOCKED","Unsupported or ambiguous mapped field: "+name,url)
            if SENSITIVE.search(normalize(m["label"]+" "+name)): raise Blocked("AWAITING_USER","Sensitive field requires personal action: "+name,url)
            if (key=="resume")!=(m["type"]=="file"): raise Blocked("BLOCKED","Unexpected upload field type",url)
            mapped[name]=(key,m["type"])
    missing=required-set(mapped)
    if missing: raise Blocked("NEEDS_INPUT","Unknown mandatory fields: "+", ".join(sorted(missing)),url)
    if not required<=set(mapped): raise Blocked("NEEDS_INPUT","Mandatory field missing",url)
    for n in mapped:
        key,_=mapped[n]
        if key.startswith("answer:"):questions.append(key[7:])
    return mapped,required,questions

class PlaywrightHost:
    """Optional local host capability. Separate persistent browser directory per private DB.
    Only actual controlled tests may set simulated=True (loopback is otherwise rejected).
    """
    def __init__(self,store,simulated=False,headless=True,executable=None,site=None):
        self.store=store;self.simulated=simulated;self.headless=headless
        self.executable=executable or os.environ.get("AJS_CHROMIUM_EXECUTABLE")
        self.root=store.path.resolve().parent/(store.path.name+".browser")
        self.path=self.root;self.site=None
        if site:self.bind_site(site)
        self.context=None;self.pw=None;self._site_fd=None;self._caps=None;self._post_action=None;self._posted=False;self._click_guard=None
    def bind_site(self,url):
        self.site=origin(url,self.simulated)
        candidate=self.store.get("profile",{}).get("candidate_id","")
        self.path=self.root/digest(candidate)/digest(self.site)
        return self
    def revoked(self):
        return self.site and self.store.get("site_revoked:"+digest(self.site),False)
    def capabilities(self):
        if self._caps is not None:return self._caps
        interactive=bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY") or os.name=="nt" or __import__("sys").platform=="darwin")
        cap={"browser":False,"authentication":"unavailable","interactive_login":interactive,"reason":"Install optional browser extra and Chromium","session_reuse_tested":False}
        if not importlib.util.find_spec("playwright"):return cap
        from playwright.sync_api import sync_playwright
        try:
            with sync_playwright() as pw:
                browser=pw.chromium.launch(headless=True,executable_path=self.executable,chromium_sandbox=True,timeout=15000)
                try:
                    page=browser.new_page();page.goto("about:blank")
                finally:browser.close()
            cap.update(browser=True,authentication="persistent_private_site_profile",reason="")
        except Exception:
            cap["reason"]="Chromium unavailable (launch probe failed); install supported Playwright Chromium and OS dependencies with sandbox support"
        self._caps=cap
        return cap
    def lock_site(self):
        import fcntl
        if not self.site:raise ValueError("Verified site required")
        if any(p.is_symlink() for p in (self.path,self.path.parent,self.root)):raise ValueError("Unsafe browser profile path")
        for directory in (self.root,self.path.parent):
            directory.mkdir(mode=0o700,parents=True,exist_ok=True);os.chmod(directory,0o700)
        fd=os.open(str(self.path)+".lock",os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
        try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BaseException:os.close(fd);raise
        return fd
    def __enter__(self):
        if not self.capabilities()["browser"]: raise Blocked("BLOCKED","Browser unavailable: install Playwright Chromium or connect a supported private host")
        from playwright.sync_api import sync_playwright
        if not self.site: raise Blocked("BLOCKED","Bind a verified application origin before opening a profile")
        if self.revoked():raise Blocked("BLOCKED","Site connection was revoked; explicit reconnect required",self.site)
        if any(p.is_symlink() for p in (self.path,self.path.parent,self.root)): raise Blocked("BLOCKED","Unsafe browser profile path")
        if not self.simulated and any((parent/".git").exists() for parent in (self.path.parent,*self.path.parents)):
            raise Blocked("BLOCKED","Browser state must be stored outside a source repository")
        for directory in (self.root,self.path.parent,self.path):
            directory.mkdir(mode=0o700,parents=True,exist_ok=True);os.chmod(directory,0o700)
        try:self._site_fd=self.lock_site()
        except BlockingIOError:raise Blocked("AWAITING_LOGIN","This site's private browser is in use; complete personal handoff",self.site)
        try:
            if self.revoked():raise Blocked("BLOCKED","Site connection revoked",self.site)
            self.pw=sync_playwright().start()
            self.context=self.pw.chromium.launch_persistent_context(str(self.path),headless=self.headless,executable_path=self.executable,accept_downloads=False,service_workers="block",chromium_sandbox=True,timeout=15000)
            self.context.set_default_timeout(5000)
            return self
        except Exception:
            if self.pw:self.pw.stop();self.pw=None
            if self._site_fd is not None:os.close(self._site_fd);self._site_fd=None
            raise Blocked("BLOCKED","Browser launch failed or private profile is already in use")
    def __exit__(self,*args):
        try:
            if self.context:self.context.close()
        finally:
            try:
                if self.pw:self.pw.stop()
            finally:
                if self._site_fd is not None:os.close(self._site_fd);self._site_fd=None
    def open(self,rule,budget):
        self._post_action=None;self._posted=False;self._click_guard=None
        budget.reserve("daily_requests")
        allowed=origin(rule["application_url"],self.simulated)
        page=self.context.new_page()
        # Restrict automatic requests to the verified form origin. If a site needs
        # cross-origin scripts or SSO, do not guess; return a handoff.
        def route(r):
            try: ok=origin(r.request.url,self.simulated)==allowed
            except Exception: ok=False
            if self.revoked():ok=False
            if ok and not self._posted:
                try:budget.check()
                except StopBudget:ok=False
            if ok and r.request.method not in {"GET","HEAD"}:
                if (not self._post_action or self._posted or r.request.method!="POST" or r.request.url!=self._post_action):
                    ok=False
                else:
                    try:
                        budget.check()
                        if self._click_guard:self._click_guard()
                        budget.reserve("daily_requests")
                        self._posted=True
                    except Exception:ok=False
            if ok:r.continue_()
            else:r.abort()
        page.route("**/*",route)
        try: response=page.goto(rule["application_url"],wait_until="domcontentloaded",timeout=12000)
        except Exception:
            page.close();raise Blocked("BLOCKED","Application page unavailable or requires unsupported cross-origin flow",rule["application_url"])
        if origin(page.url,self.simulated)!=allowed:
            page.close();raise Blocked("BLOCKED","Unexpected application destination",rule["application_url"])
        if response and response.status>=400:
            page.close();raise Blocked("AWAITING_LOGIN" if response.status==401 else "BLOCKED",f"Application page HTTP {response.status}",rule.get("login_url",rule["application_url"]))
        return page
    @staticmethod
    def challenge(page,rule):
        if page.locator('input[type="password"]:visible').count() or rule.get("login_url") and page.url.rstrip("/")==rule["login_url"].rstrip("/"):
            raise Blocked("AWAITING_LOGIN","Sign in or sign up personally in the same private browser profile",rule.get("login_url",page.url))
        if page.locator('iframe[src*="captcha"]:visible, [id*="captcha"]:visible, input[autocomplete="one-time-code"]:visible').count():
            raise Blocked("AWAITING_USER","Complete the challenge/MFA personally; no bypass",page.url)
    def inspect(self,page,job,rule):
        self.challenge(page,rule)
        if not page.get_by_text(rule["job_marker"],exact=True).first.is_visible(): raise Blocked("BLOCKED","Expected job title/identity marker not visible",page.url)
        form=page.locator("#"+rule["form_id"])
        if form.count()!=1 or not form.is_visible(): raise Blocked("BLOCKED","Verified application form not found; unsupported or changed platform",page.url)
        if form.evaluate("(f) => f.method.toLowerCase()")!="post": raise Blocked("BLOCKED","Only verified POST application forms supported",page.url)
        action=form.evaluate("(f) => f.action")
        if origin(action,self.simulated)!=origin(page.url,self.simulated): raise Blocked("BLOCKED","Form action redirects to an unapproved destination",page.url)
        # Inspect ordinary visible controls; do not treat hidden CSRF fields as answers.
        meta=form.locator("input,textarea,select").evaluate_all("""els=>els.filter(e=>!e.disabled && e.type!=='hidden' && e.type!=='submit' && e.type!=='button' && e.type!=='reset' && e.getClientRects().length).map(e=>({name:e.name,type:e.type,required:e.required||e.getAttribute('aria-required')==='true',label:[...e.labels||[]].map(l=>l.innerText).join(' ')+' '+(e.getAttribute('aria-label')||'')}))""")
        mapped,required,questions=validate_controls(meta,rule,page.url)
        submit=form.get_by_role("button",name=rule["submit_label"],exact=True)
        if submit.count()!=1 or not submit.is_visible(): raise Blocked("BLOCKED","Expected unique submit button not found",page.url)
        if submit.get_attribute("formaction") or submit.get_attribute("formmethod"):raise Blocked("BLOCKED","Submit button overrides verified form destination",page.url)
        if page.locator("#"+rule["receipt_id"]).count(): raise Blocked("BLOCKED","Receipt marker already present before submission; reconcile first",page.url)
        # Only share fields actually mapped; unknown optional fields left blank.
        j=replace(job,form_confirmed=True,form_evidence=rule["link_evidence"],required_fields=list({k for n,(k,t) in mapped.items() if n in required and not k.startswith("answer:")}),questions=questions)
        return j,mapped,form,submit,required
    def fill(self,page,form,mapped,fields,required,budget,check):
        for name,(key,typ) in mapped.items():
            value=fields.get("answers",{}).get(key[7:]) if key.startswith("answer:") else fields.get(key)
            if value is None or value=="":
                if name in required: raise Blocked("NEEDS_INPUT","Missing verified answer: "+key,page.url)
                continue
            budget.check();check()
            loc=form.locator('[name="'+name+'"]')
            if loc.count()!=1: raise Blocked("BLOCKED","Form changed before filling",page.url)
            if typ=="file":loc.set_input_files(str(Path(value).expanduser().resolve()))
            elif typ=="select-one":loc.select_option(label=str(value))
            else:loc.fill(str(value))
    def submit(self,page,button,rule):
        self._post_action=page.locator("#"+rule["form_id"]).evaluate("(f)=>f.action")
        self._posted=False
        button.click(timeout=5000)
        marker=page.locator("#"+rule["receipt_id"])
        marker.wait_for(state="visible",timeout=12000)
        if origin(page.url,self.simulated)!=origin(rule["application_url"],self.simulated): return Receipt("","Unexpected receipt destination",False,self.simulated)
        match=re.search(rule["receipt_pattern"],marker.inner_text())
        if not match:return Receipt("","No employer application ID in expected confirmation",False,self.simulated)
        return Receipt(match["id"],"Employer confirmation at "+page.url+": "+match.group(0)[:300],True,self.simulated)

def browser_fields(store,p,j,mapped,required,simulated=False):
    requested={k for k,t in mapped.values() if not k.startswith("answer:")}
    fields,_=prepare(p,replace(j,required_fields=list(requested)))
    fields={k:v for k,v in fields.items() if (k in requested or k=="answers") and k in store.get("authorization",{}).get("share_fields",[])}
    for n,(k,t) in mapped.items():
        if n in required and not (fields.get("answers",{}).get(k[7:]) if k.startswith("answer:") else fields.get(k)):raise Blocked("NEEDS_INPUT","Missing verified mandatory value: "+k,j.url)
    if not permitted(store,p,j,fields,simulated):raise Blocked("NEEDS_INPUT","Application outside approved policy or answers are unconfirmed",j.url)
    return fields

def execute_browser(store,p,job,budget,host):
    """Process one job; never submit twice, never hold the entire queue on authentication."""
    if strong_duplicate(store,job): return "DUPLICATE",{"blocker":"Previously submitted or uncertain company/role"}
    if not auth_base(store,p,job,host.simulated): return "BLOCKED",{"blocker":"No active browser policy for source/profile/CV or source terms disallow automation","url":job.url}
    rule=store.get("portal:"+job.id)
    if not rule: return "BLOCKED",{"blocker":"No verified permitted employer portal/form mapping; host must verify official page and restrictions","url":job.url}
    try:validate_portal(job,rule,host.simulated)
    except (ValueError,KeyError):return "BLOCKED",{"blocker":"Portal evidence missing, disallowed, or stale","url":job.url}
    match=evaluate(p,job)
    if not match["eligible"]:return "NEEDS_INPUT",{"blocker":"Listing eligibility/criteria not established","match":match}
    if isinstance(host,PlaywrightHost):
        host.bind_site(rule["application_url"])
        if host.revoked():return "BLOCKED",{"blocker":"Site connection revoked; explicit reconnect required","url":rule["application_url"]}
    if rule.get("native_only"):return "BLOCKED",{"blocker":"This portal requires trusted native browser workflow","url":rule["application_url"]}
    if not host.capabilities()["browser"]:return "BLOCKED",{"blocker":host.capabilities().get("reason","Browser unavailable"),"url":rule["application_url"]}
    page=None;reserved=False
    try:
        budget.check()
        with host:
            page=host.open(rule,budget)
            j,mapped,form,button,required=host.inspect(page,job,rule)
            # Use exact approved values, including optional routine fields if permitted.
            fields=browser_fields(store,p,j,mapped,required,host.simulated)
            def check():
                if isinstance(host,PlaywrightHost) and host.revoked():raise Blocked("BLOCKED","Site connection revoked",page.url)
                if not permitted(store,p,j,fields,host.simulated):raise Blocked("NEEDS_INPUT","Application outside approved policy or answers are unconfirmed",page.url)
            check()
            host.fill(page,form,mapped,fields,required,budget,check)
            # Reinspect current DOM and ensure no field/button/destination changed while filling.
            j2,mapped2,form2,btn2,req2=host.inspect(page,job,rule)
            if isinstance(host,PlaywrightHost) and not form2.evaluate("(f)=>f.checkValidity()"):raise Blocked("NEEDS_INPUT","Form validation failed; review missing or invalid fields",page.url)
            if mapped2!=mapped or req2!=required or j2.questions!=j.questions:raise Blocked("BLOCKED","Form changed during completion",page.url)
            budget.check_application_cap();check()
            jid=store.find(job) or store.record(job,"DRAFT",match)
            if strong_duplicate(store,job):return "DUPLICATE",{"blocker":"Existing application/intent"}
            a=store.get("authorization")
            # Durable uncertainty is committed before the only final submit click.
            if not store.reserve(jid,budget.day(),min(a["daily_limit"],budget.limits["daily_applications"])):return "BLOCKED",{"blocker":"Application limit or prior intent"}
            reserved=True
            budget.check();check()
            if isinstance(host,PlaywrightHost):host._click_guard=check
            receipt=host.submit(page,btn2,rule)
            if not receipt.confirmed or not receipt.application_id or not receipt.evidence or receipt.simulated!=host.simulated:return "SUBMISSION_UNVERIFIED",{"blocker":"No verified employer receipt; reconcile before retry"}
            status="SIMULATED_SUBMITTED" if receipt.simulated else "SUBMITTED"
            store.update(jid,status,asdict(receipt))
            return status,{"receipt":asdict(receipt)}
    except StopBudget:
        if reserved:return "SUBMISSION_UNVERIFIED",{"blocker":"Stopped after durable intent; reconcile before retry"}
        raise
    except Blocked as exc:
        if reserved:return "SUBMISSION_UNVERIFIED",{"blocker":"Interrupted after intent; reconcile before retry"}
        return exc.status,{"blocker":exc.reason,"url":exc.url or rule["application_url"]}
    except Exception:
        return ("SUBMISSION_UNVERIFIED",{"blocker":"Interrupted after intent; reconcile before retry"}) if reserved else ("BLOCKED",{"blocker":"Browser interaction failed before submit; inspect platform","url":rule["application_url"]})

def resume_job(store,jid):
    row=store.row(jid)
    if not row or store.previously_submitted(jid) or row["status"] not in WAITING|{"DRAFT","MANUAL_HANDOFF","READY"}:raise ValueError("Only unsubmitted waiting applications can resume")
    job=Job(**json.loads(row["job"]))
    store.queue(job);store.put("resume:"+job.id,True);store.put("completed_window",None)
    return {"queued":True,"id":jid,"stage":"reopen verified application form and revalidate; no duplicate submission"}
