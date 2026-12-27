"""Conservative local normalized matching; deterministic hard filters, no model."""
import re,unicodedata
from zoneinfo import ZoneInfo
from .models import norm,dt,now

def normalize(s):
    s=unicodedata.normalize("NFKD",s.casefold().replace("ı","i"))
    s="".join(c for c in s if not unicodedata.combining(c))
    return " ".join(re.findall(r"\w+|[+#]",s))

# Curated, small, transparent synonym sets; not universal translations.
GROUPS=[
 ("software engineer","software developer","yazilim muhendisi","yazilim gelistirici","desarrollador de software","ingenieur logiciel","softwareentwickler"),
 ("data analyst","data analytics","veri analisti","analista de datos","analyste de donnees","datenanalyst"),
 ("product designer","ux designer","experience designer","urun tasarimcisi","disenador de producto","designer produit"),
 ("registered nurse","rn","hemsire","enfermero","enfermera","infirmier","infirmiere"),
 ("teacher","educator","ogretmen","profesor","profesora","enseignant"),
 ("customer support","customer service","musteri hizmetleri","atencion al cliente","service client"),
 ("python","python programming"),("javascript","js"),("typescript","ts"),("postgresql","postgres"),("kubernetes","k8s"),("machine learning","ml","makine ogrenmesi"),("data analysis","data analytics","veri analizi","analisis de datos"),("care planning","patient care planning")
]
ALIASES={normalize(item):normalize(group[0]) for group in GROUPS for item in group}
ADJACENT={"software engineer":["backend engineer","frontend engineer","full stack engineer","QA engineer"],"data analyst":["business intelligence analyst","analytics engineer"],"product designer":["interaction designer","UX researcher"],"registered nurse":["clinical nurse"],"teacher":["instructional designer","tutor"]}

def concept(v): return ALIASES.get(normalize(v),normalize(v))
def title_key(v):
    return concept(re.sub(r"\b(senior|junior|lead|staff|principal|entry level|mid level|sr|jr)\b"," ",normalize(v)).strip())
def search_terms(profile):
    out=list(profile["roles"])+list(profile.get("approved_adjacent_roles",[]))
    if profile.get("normalized_matching",True):
        for r in list(out):
            key=title_key(r)
            if key not in out: out.append(key)
            if profile.get("adjacent_roles",False): out.extend(ADJACENT.get(key,[]))
    return list(dict.fromkeys(out))

def country(v):
    aliases={"turkey":"tr","turkiye":"tr","türkiye":"tr","united states":"us","usa":"us","canada":"ca","united kingdom":"gb","uk":"gb","germany":"de","france":"fr","spain":"es","india":"in","australia":"au","netherlands":"nl"}
    n=normalize(v); return aliases.get(n,n)

def evaluate(profile,job):
    hard,unknown,gaps,evidence=[],[],[],[]
    if not job.active or not job.verified: hard.append("Listing inactive or unverified")
    if job.deadline and dt(job.deadline)<=now(): hard.append("Expired")
    if job.suspicious or re.search(r"upfront fee|pay (?:an? )?(?:application|registration|training) fee|send (?:your )?(?:bank password|verification code)|wire (?:us|money)",job.description,re.I): hard.append("Possible scam or sensitive request")
    if norm(job.employer) in {norm(x) for x in profile.get("excluded_employers",[])}: hard.append("Excluded employer")
    if norm(job.employer) in {norm(x) for x in profile.get("existing_talent_networks",[])}: hard.append("Existing talent-network relationship; manual check")
    if job.countries and "*" not in job.countries and not {country(x) for x in profile.get("target_countries",[profile["country"]])}&{country(x) for x in job.countries}:
        if job.eligibility_confirmed or job.location_verified and all(len(country(x))==2 for x in job.countries) and len(country(profile["country"]))==2: hard.append("Country ineligible")
        else: unknown.append("Country restriction uncertain")
    if not job.eligibility_confirmed or not job.countries: unknown.append("Eligibility not fully confirmed")
    if job.mode in {"on-site","onsite","hybrid"} and profile.get("target_locations"):
        location=normalize(job.location)
        if not location:unknown.append("Local job location unknown")
        elif not any(normalize(x) in location for x in profile["target_locations"]):hard.append("Local job location mismatch")
    if job.mode in {"on-site","onsite","hybrid"} and job.countries and "*" not in job.countries and not {country(x) for x in job.countries}&{country(x) for x in profile["work_authorized"]}:hard.append("Local work authorization missing")
    if job.work_authorization and country(job.work_authorization) not in {country(x) for x in profile["work_authorized"]}: hard.append("Work authorization missing")
    if profile.get("industries"):
        if not job.industry:unknown.append("Industry unknown")
        elif normalize(job.industry) not in {normalize(x) for x in profile["industries"]}:hard.append("Industry preference mismatch")
    if profile.get("experience_level"):
        if not job.seniority:unknown.append("Seniority unknown")
        elif normalize(job.seniority)!=normalize(profile["experience_level"]):unknown.append("Seniority wording differs; verify fit")
    if job.timezone_offsets:
        offset=now().astimezone(ZoneInfo(profile["timezone"])).utcoffset().total_seconds()/3600
        if offset not in job.timezone_offsets: unknown.append("Timezone offset outside listing restrictions; confirm across DST")
    skills={concept(s):s for s in profile["skills"]} if profile.get("normalized_matching",True) else {norm(s):s for s in profile["skills"]}
    keyfn=concept if profile.get("normalized_matching",True) else norm
    for x in job.required:
        if keyfn(x) in skills: evidence.append({"required":x,"candidate_claim":skills[keyfn(x)],"method":"exact or curated synonym"})
        else: unknown.append("Required skill unconfirmed: "+x)
    if any(norm(s) not in {norm(x) for x in profile.get("licenses",[])} for s in job.licenses): hard.append("Missing required license")
    for attr,pref in (("mode","modes"),("employment","employment_types")):
        wanted=profile.get(pref,[]); actual=getattr(job,attr)
        if wanted and actual=="unknown": unknown.append(f"{attr} unknown")
        elif wanted and actual not in wanted: hard.append(f"{attr} preference mismatch")
    roles={title_key(r) if profile.get("normalized_matching",True) else norm(r) for r in profile["roles"]+profile.get("approved_adjacent_roles",[])}
    title=title_key(job.title) if profile.get("normalized_matching",True) else norm(job.title)
    role_exact=title in roles
    related=profile.get("adjacent_roles",False) and any(title==title_key(a) for r in roles for a in ADJACENT.get(r,[]))
    if role_exact:
        evidence.append({"title":job.title,"target":title,"method":"normalized title/synonym"})
        seniority=lambda x:set(re.findall(r"\b(?:senior|junior|lead|staff|principal|entry level|mid level)\b",normalize(x)))
        wanted=[seniority(x) for x in profile["roles"]+profile.get("approved_adjacent_roles",[]) if title_key(x)==title]
        actual=seniority(job.title)
        if wanted and all(wanted) and actual and not any(actual & x for x in wanted):unknown.append("Explicit role seniority differs")

    elif related: unknown.append("Adjacent role; review scope and seniority")
    elif any(set(title.split()) & set(r.split()) for r in roles): unknown.append("Title wording differs; review role")
    else: hard.append("Outside target roles")
    missing=[x for x in job.preferred if keyfn(x) not in skills]
    if missing: gaps.append("Preferred qualifications absent: "+", ".join(missing))
    score=1.0 if not job.preferred else (len(job.preferred)-len(missing))/len(job.preferred)
    if score<profile.get("match_threshold",0.6) and not profile.get("allow_stretch",False): unknown.append("Preferred match below threshold")
    if (profile.get("minimum_compensation") or profile.get("working_hours")) and not job.terms_confirmed: unknown.append("Compensation or working hours requires review")
    return {"eligible":not hard and not unknown,"potential":not hard,"score":score,"hard":hard,"unknown":unknown,"gaps":gaps,"evidence":evidence,"exact_role":role_exact}

SENSITIVE=re.compile(r"attest|consent|signature|citizenship|disability|race|religion|gender|social security|passport|background check|assessment|interview|payment|criminal|date of birth|veteran|medical|health|legal|certify|agree|terms|vatandas|kimlik|engelli|imza|onay|consentimiento|discapacidad|religion|nationalite|handicap|zustimmung|behinderung",re.I)
def prepare(profile,job):
    answers=profile.get("confirmed_answers",{}); missing=[q for q in job.questions if q not in answers]
    fields={"email":profile["email"]}
    requested=job.required_fields or ["name","email"]
    for field,key in (("name","name"),("first_name","first_name"),("last_name","last_name"),("resume","resume_path"),("phone","phone")):
        if field in requested and profile.get(key): fields[field]=profile[key]
    missing_fields=[k for k in job.required_fields if k not in fields]
    if job.sensitive or any(SENSITIVE.search(normalize(q)) for q in job.questions): missing.append("Separate user action for legal/sensitive question")
    if not job.form_confirmed: missing.append("Current form fields not verified")
    if job.questions: fields["answers"]={q:answers[q] for q in job.questions if q in answers}
    return fields,missing+missing_fields
