"""Guided onboarding, bounded policy and narrow natural-language settings parser."""
import re,json,uuid
from datetime import timedelta
from zoneinfo import ZoneInfo
from .models import validate_profile,now,dt
from .schedule import DAYS,validate_window
from .budget import validate_limits

def items(text): return [s.strip() for s in text.split(",") if s.strip()]
def question(prompt,default=""):
    text=input(prompt+(f" [{default}]" if default!="" else "")+": ").strip()
    return text or default

def validate_policy(a,p):
    if not p or a.get("candidate_id")!=p["candidate_id"] or a.get("enabled") is not True or a.get("mode")!="automatic" or a.get("simulation",False): raise ValueError("Invalid candidate authorization")
    if not now()<dt(a["expires"])<=now()+timedelta(days=90) or type(a.get("daily_limit")) is not int or not 1<=a["daily_limit"]<=100: raise ValueError("Expiry must be within 90 days and daily limit 1-100")
    if not a.get("sources") or not a.get("share_fields") or not set(a["share_fields"])<={"name","first_name","last_name","email","phone","resume","answers"}: raise ValueError("Source and sharing scope required")
    if a.get("scope_type","job_ids")=="job_ids":
        if not a.get("job_ids") or not a.get("employers"): raise ValueError("Specific job IDs and employers required")
    elif a.get("scope_type")=="search_policy":
        for k in ("roles","countries","modes","employment_types"):
            if not isinstance(a.get(k),list) or not a[k]: raise ValueError("Missing policy "+k)
        if not a.get("employers") and not a.get("employer_domains") and a.get("verified_employers_only") is not True: raise ValueError("Employer scope required")
        answers=a.get("approved_answers",{})
        if not isinstance(answers,dict) or any(p.get("confirmed_answers",{}).get(q)!=answer for q,answer in answers.items()): raise ValueError("Exact answers must match confirmed profile")
        from .matching import SENSITIVE,normalize
        if any(SENSITIVE.search(normalize(q)) for q in answers): raise ValueError("Sensitive approval not allowed")
    else: raise ValueError("Unknown scope type")
    if a.get("execution")=="browser":
        from .browser import profile_digest,resume_digest,SOURCES
        if a.get("scope_type")!="search_policy" or not set(a["sources"])<=SOURCES:raise ValueError("Browser policy requires independently verified supported discovery sources")
        a=dict(a,profile_digest=profile_digest(p),resume_sha256=resume_digest(p))
    elif a.get("execution") not in {None,"integration"}:raise ValueError("Unknown execution method")
    return a

def onboard(store,demo=False,start=None,end=None,tz=None):
    if store.get("profile"): raise ValueError("Existing profile: use settings or edit-profile")
    if demo:
        tz=tz or "UTC"; here=now().astimezone(ZoneInfo(tz))
        start=start or (here-timedelta(hours=1)).strftime("%H:%M");end=end or (here+timedelta(hours=1)).strftime("%H:%M")
        p={"candidate_id":"demo-nurse","name":"Synthetic Candidate","first_name":"Synthetic","last_name":"Candidate","email":"demo@example.invalid","country":"CA","roles":["Registered Nurse"],"skills":["triage","care planning"],"licenses":["RN"],"work_authorized":["CA"],"timezone":tz,"modes":["remote"],"employment_types":["full-time"],"confirmed":True,"normalized_matching":True,"adjacent_roles":True}
        w=validate_window({"start":start,"end":end,"days":list(DAYS),"timezone":tz})
        cfg={"window":w,"email_window":None,"limits":validate_limits({"batch_size":3}),"demo_fixture":True,"scheduled_execute":False,"himalayas":False,"monitor_interval_minutes":60}
        auth={"enabled":False,"mode":"review"}
    else:
        print("Private onboarding. No credentials or CV contents are transmitted. Choose autonomous applications or review-only. Browser execution requires permitted verified portals and a supported private browser host.")
        name=question("Full name"); email=question("Email"); country=question("Country of residence (ISO code)").upper()
        tz=question("IANA timezone","UTC")
        p={"candidate_id":uuid.uuid4().hex,"name":name,"email":email,"country":country,"timezone":tz,"roles":items(question("Target roles (comma-separated)")),"skills":items(question("Confirmed skills (comma-separated)")),"licenses":items(question("Confirmed licenses (blank if none)")),"work_authorized":items(question("Countries with confirmed work authorization")),"modes":items(question("Work modes (remote,hybrid,on-site)")),"employment_types":items(question("Employment types (full-time,part-time,contract,temporary,internship)")),"normalized_matching":True,"adjacent_roles":question("Search adjacent roles for review? yes/no","yes").lower()=="yes","confirmed":True}
        for k,label in (("first_name","First name (for applications)"),("last_name","Last name (for applications)"),("resume_path","Private CV path (optional)"),("phone","Phone (optional)")):
            value=question(label)
            if value:p[k]=value
        p["target_countries"]=items(question("Target job countries (ISO codes)",country))
        p["target_locations"]=items(question("Target cities/regions (optional; blank for any)"))
        p["industries"]=items(question("Target industries (optional)"))
        p["experience_level"]=question("Experience level (optional)")
        p["approved_adjacent_roles"]=items(question("Adjacent roles you explicitly want to apply to (optional)"))
        p["additional_facts"]=question("Additional verified career facts (optional)")
        p["confirmed_answers"]={}
        while question("Add a confirmed routine screening answer? yes/no","no").lower()=="yes":
            label=question("Exact ordinary question")
            value=question("Verified answer")
            from .matching import SENSITIVE,normalize
            if not label or not value or SENSITIVE.search(normalize(label)):print("Not saved: empty or sensitive question");continue
            p["confirmed_answers"][label]=value
        p["excluded_employers"]=items(question("Excluded employers (optional)"))
        p["minimum_compensation"]=question("Minimum compensation/currency/period, optional")
        p["working_hours"]=question("Work hours constraint, optional")
        start=question("Daily job search start HH:MM","15:00"); end=question("Daily job search stop HH:MM","18:00")
        days=question("Run days: mon,tue,wed,thu,fri,sat,sun or all","all")
        w=validate_window({"start":start,"end":end,"days":list(DAYS) if days=="all" else items(days.lower()),"timezone":tz})
        limits=validate_limits({"daily_applications":int(question("Daily application limit","5")),"batch_size":int(question("Jobs per batch","25")),"daily_jobs":int(question("Daily jobs processed limit","200")),"daily_requests":int(question("Daily discovery/API request limit","40")),"model_tokens":int(question("Optional daily model token cap (0 = no model)","0")),"model_cost_microusd":int(question("Optional daily model cost cap in micro-US dollars (0 = no model; 1000000 = USD 1)","0"))})
        cfg={"window":w,"limits":limits,"himalayas":"remote" in p["modes"],"scheduled_execute":False,"monitor_interval_minutes":60,"email_window":None}
        provider=question("Read-only email provider (gmail/outlook/none)","none")
        email_approved=False
        if provider in {"gmail","outlook"}:
            cfg["email_provider"]=provider
            cfg["monitor_interval_minutes"]=max(15,int(question("Email polling minutes (minimum 15)","60")))
            if question("Limit email monitoring to separate hours? yes/no","no")=="yes":
                cfg["email_window"]=validate_window({"start":question("Email start HH:MM","08:00"),"end":question("Email stop HH:MM","22:00"),"days":list(DAYS),"timezone":question("Email timezone",tz)})
            email_approved=question("Authorize read-only email once credentials are connected? yes/no","no")=="yes"
        auth={"enabled":False,"mode":"review"}
        if question("Enable autonomous ordinary applications within an approved policy? yes/no","no").lower()=="yes":
            sources=["official","greenhouse","lever","ashby"]
            domains=items(question("Allowed employer domains (optional; blank for independently verified employers)"))
            verified=False
            if not domains: verified=question("Allow independently verified employers meeting all criteria and permitting automation? yes/no","no").lower()=="yes"
            if domains or verified:
                from .browser import PlaywrightHost
                auth={"enabled":True,"mode":"automatic","execution":"browser","scope_type":"search_policy","candidate_id":p["candidate_id"],"expires":(now()+timedelta(days=int(question("Authorization days (1-90)","30")))).isoformat(),"sources":sources,"employer_domains":domains,"verified_employers_only":verified,"roles":p["roles"]+p["approved_adjacent_roles"],"countries":p["target_countries"],"modes":p["modes"],"employment_types":p["employment_types"],"share_fields":items(question("Permitted data fields","name,first_name,last_name,email,phone,resume,answers")),"approved_answers":p["confirmed_answers"],"daily_limit":limits["daily_applications"]}
                auth=validate_policy(auth,p)
                cfg["scheduled_execute"]=True
                print("Browser capability (this host):",json.dumps(PlaywrightHost(store).capabilities()))
                print("Applications without a verified permitted portal or available browser will be tracked as blocked; no unsupported submissions.")
        print(json.dumps({"profile":p,"settings":cfg,"authorization":auth,"email_consent":email_approved},indent=2,ensure_ascii=False))
        if question("Confirm the displayed profile, schedule and scope? Type YES")!="YES": return {"cancelled":True}
    validate_profile(p)
    with store.lock(),store.transaction():
        store.put("profile",p);store.put("config",cfg);store.put("authorization",auth)
        store.put("email_consent",False if demo else email_approved)
    return {"onboarded":True,"synthetic":demo,"schedule":w,"limits":cfg["limits"],"authorization_enabled":auth["enabled"],"automatic_execution_scheduled":cfg.get("scheduled_execute",False)}

def parse_schedule(text,existing):
    """Explicit narrow grammar. Host may convert other natural language to structured CLI flags."""
    s=text.casefold();times=re.findall(r"(?<!\d)([01]\d|2[0-3])[:.]([0-5]\d)(?!\d)",s)
    out=dict(existing)
    if len(times)==2: out["start"],out["end"]=(h+":"+m for h,m in times)
    elif times: raise ValueError("Supply both start and end")
    zones=re.findall(r"\b[A-Za-z_]+/[A-Za-z_]+(?:/[A-Za-z_]+)?\b",text)
    if zones: out["timezone"]=zones[0]
    if re.search(r"every day|daily|her gun|her gün|all days",s): out["days"]=list(DAYS)
    elif re.search(r"weekdays|hafta ici|hafta içi",s): out["days"]=list(DAYS[:5])
    elif "weekends" in s or "hafta sonu" in s: out["days"]=list(DAYS[5:])
    else:
        named=[d for d,names in zip(DAYS,("mon|monday|mondays|pazartesi","tue|tuesday|tuesdays|salı|sali","wed|wednesday|wednesdays|çarşamba|carsamba","thu|thursday|thursdays|perşembe|persembe","fri|friday|fridays|cuma","sat|saturday|saturdays|cumartesi","sun|sunday|sundays|pazar")) if re.search(r"\b(?:"+names+r")\b",s)]
        if named: out["days"]=named
    if not times and not zones and out==existing: raise ValueError("Unrecognized schedule; use explicit flags or supported phrase")
    return validate_window(out)

def parse_limits(text,existing):
    s=text.casefold(); changes={}
    patterns={"daily_applications":r"(?:daily application limit|application limit|günlük başvuru limiti)\s*(?:is|to|=|:)?\s*(\d+)","batch_size":r"batch size\s*(?:is|to|=|:)?\s*(\d+)","model_tokens":r"(?:token budget|token cap)\s*(?:is|to|=|:)?\s*(\d+)","daily_jobs":r"daily jobs limit\s*(?:is|to|=|:)?\s*(\d+)","daily_requests":r"request limit\s*(?:is|to|=|:)?\s*(\d+)"}
    for key,pattern in patterns.items():
        match=re.search(pattern,s)
        if match: changes[key]=int(match.group(1))
    m=re.search(r"cost budget\s*(?:is|to|=|:)?\s*\$?(\d+(?:\.\d{1,6})?)\s*(?:usd)?",s)
    if m:
        from decimal import Decimal
        changes["model_cost_microusd"]=int(Decimal(m.group(1))*1000000)
    return validate_limits(existing|changes) if changes else None

def edit_profile(store):
    p=store.get("profile")
    if not p: raise ValueError("Onboard first")
    proposed=dict(p)
    for key,prompt in (("roles","Target roles"),("approved_adjacent_roles","Approved adjacent roles"),("target_countries","Target countries"),("target_locations","Target cities/regions"),("industries","Target industries"),("skills","Confirmed skills"),("work_authorized","Work-authorized countries"),("licenses","Licenses"),("modes","Work modes"),("employment_types","Employment types"),("excluded_employers","Excluded employers")):
        old=", ".join(p.get(key,[]))
        value=question(prompt+" (comma-separated; type NONE to clear)",old)
        proposed[key]=[] if value=="NONE" else items(value)
    for key in ("country","timezone","email","name","resume_path","minimum_compensation","working_hours","experience_level","additional_facts"):
        value=question(key+" (type NONE to clear optional values)",str(p.get(key,"")))
        proposed[key]="" if value=="NONE" else value
    validate_profile(proposed)
    print(json.dumps(proposed,ensure_ascii=False,indent=2))
    if question("Confirm changes? Type YES")!="YES": return {"saved":False}
    with store.lock(),store.transaction():
        store.put("profile",proposed);store.put("authorization",{"enabled":False})
        store.db.execute("DELETE FROM config WHERE k LIKE 'approval:%'")
    return {"saved":True,"automatic_authority_revoked":True}
