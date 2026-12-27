"""Durable deterministic usage limits. No model execution is shipped."""
from contextvars import ContextVar
from contextlib import contextmanager
from zoneinfo import ZoneInfo
from .models import now
from .schedule import active_window,window_for,window_id

class StopBudget(RuntimeError): pass
CURRENT=ContextVar("ajs_budget",default=None)

DEFAULTS={"batch_size":25,"daily_jobs":200,"daily_requests":40,"daily_applications":5,"daily_batches":8,"max_source_pages":3,"model_tokens":0,"model_cost_microusd":0}

def validate_limits(raw):
    limits=DEFAULTS|raw
    for k,v in limits.items():
        if k not in DEFAULTS or type(v) is not int or v<0: raise ValueError("Invalid limit: "+k)
    for key,maxval in {"batch_size":100,"daily_jobs":10000,"daily_requests":1000,"daily_applications":100,"daily_batches":100,"max_source_pages":10}.items():
        if not 1<=limits[key]<=maxval: raise ValueError("Out-of-range limit: "+key)
    return limits

class Budget:
    def __init__(self,store,profile,clock=None,window=None,temporary=None):
        self.store=store; self.profile=profile; self.clock=clock or now
        self.config=store.get("config",{}); self.window=window if window is not None else window_for(self.config,profile)
        self.limits=validate_limits(self.config.get("limits",{}))
        self.temporary=temporary
        if temporary:
            from .models import dt
            self.initial=(dt(temporary["start"]),dt(temporary["end"]))
        else:self.initial=active_window(self.window,self.clock()) if self.window else None
        self.id=window_id(self.initial)
    def day(self):
        zone=ZoneInfo((self.window or {}).get("timezone",self.profile["timezone"]))
        return self.clock().astimezone(zone).date().isoformat()
    def check(self):
        if self.store.get("paused",False): raise StopBudget("paused")
        if validate_limits(self.store.get("config",{}).get("limits",{}))!=self.limits: raise StopBudget("limits_changed")
        if self.temporary:
            a,b=self.initial
            if self.store.get("one_time_window")!=self.temporary or not a<=self.clock()<b:raise StopBudget("outside_one_time_window")
        elif self.window:
            current=active_window(self.window,self.clock())
            if not current or window_id(current)!=self.id: raise StopBudget("outside_window")
            # Schedule edits cannot silently extend a currently running batch.
            if window_for(self.store.get("config",{}),self.profile)!=self.window: raise StopBudget("schedule_changed")
    def reserve(self,kind,n=1):
        self.check()
        limit=self.limits[kind]
        if not self.store.consume(self.day(),kind,n,limit): raise StopBudget(kind+"_limit")
    def check_application_cap(self):
        self.check()
        auth=self.store.get("authorization",{})
        cap=min(self.limits["daily_applications"],auth.get("daily_limit",self.limits["daily_applications"])) if auth.get("enabled") else self.limits["daily_applications"]
        if self.store.attempt_count(self.day())>=cap: raise StopBudget("daily_applications_limit")

@contextmanager
def bound(budget):
    token=CURRENT.set(budget)
    try: yield
    finally: CURRENT.reset(token)
