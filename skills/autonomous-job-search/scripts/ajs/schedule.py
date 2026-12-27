"""Civil-time execution windows; compare resolved UTC instants, not naive wall times."""
from datetime import datetime,date,time,timedelta,timezone
from zoneinfo import ZoneInfo
from .models import now

DAYS=("mon","tue","wed","thu","fri","sat","sun")
def parse_time(value):
    if not isinstance(value,str) or len(value)!=5 or value[2]!=":": raise ValueError("Expected HH:MM")
    return time.fromisoformat(value)

def validate_window(window):
    start,end=parse_time(window["start"]),parse_time(window["end"])
    if start==end: raise ValueError("Start and end must differ")
    days=window["days"]
    if not isinstance(days,list) or not days or not all(d in DAYS for d in days): raise ValueError("Select weekdays")
    ZoneInfo(window["timezone"])
    return {"start":window["start"],"end":window["end"],"days":[d for d in DAYS if d in days],"timezone":window["timezone"]}

def resolve(day,wall,zone,end=False):
    # Earliest real instant for start, latest for end in fall-back.
    # Nonexistent spring-forward wall times shift to the first valid minute.
    local=datetime.combine(day,wall)
    for _ in range(181):
        candidates=set()
        for fold in (0,1):
            t=local.replace(tzinfo=zone,fold=fold).astimezone(timezone.utc)
            if t.astimezone(zone).replace(tzinfo=None)==local: candidates.add(t)
        if candidates: return max(candidates) if end else min(candidates)
        local+=timedelta(minutes=1)
    raise ValueError("Cannot resolve window boundary")

def intervals(window,instant):
    w=validate_window(window); zone=ZoneInfo(w["timezone"]); day=instant.astimezone(zone).date()
    start,end=parse_time(w["start"]),parse_time(w["end"])
    for offset in range(-1,9):
        d=day+timedelta(days=offset)
        if DAYS[d.weekday()] not in w["days"]: continue
        a=resolve(d,start,zone); b=resolve(d+timedelta(days=end<start),end,zone,True)
        if a<b: yield (a,b)

def active_window(window,instant=None):
    instant=instant or now()
    return next(((a,b) for a,b in intervals(window,instant) if a<=instant<b),None)

def next_start(window,instant=None):
    instant=instant or now()
    return next((a for a,b in intervals(window,instant) if a>instant),None)

def window_for(config,profile,kind="discovery"):
    if kind=="monitor": return config.get("email_window")
    if "window" in config: return config["window"]
    # A v0.1 start-only configuration is incomplete; require explicit end/day consent.
    return None

def window_id(interval):
    return interval[0].isoformat() if interval else None
