import os,json,sqlite3,contextlib
from pathlib import Path
from .models import timestamp

class Store:
    def __init__(self,path):
        self.path=Path(path).expanduser()
        self.path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        if self.path.is_symlink(): raise ValueError("Refuse symlink database")
        fd=os.open(self.path,os.O_CREAT|os.O_RDWR,0o600); os.close(fd)
        os.chmod(self.path,0o600)
        self.db=sqlite3.connect(self.path,timeout=5,isolation_level=None)
        self.db.row_factory=sqlite3.Row
        self.db.executescript("""
        PRAGMA foreign_keys=ON;
        CREATE TABLE IF NOT EXISTS config(k TEXT PRIMARY KEY,v TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY,job TEXT,status TEXT,reason TEXT,fields TEXT,receipt TEXT,updated TEXT);
        CREATE TABLE IF NOT EXISTS aliases(key TEXT PRIMARY KEY,id TEXT REFERENCES jobs(id));
        CREATE TABLE IF NOT EXISTS attempts(id TEXT PRIMARY KEY,day TEXT,created TEXT);
        CREATE TABLE IF NOT EXISTS mail(id TEXT PRIMARY KEY,seen TEXT);
        CREATE TABLE IF NOT EXISTS outbox(id TEXT PRIMARY KEY,text TEXT,state TEXT,created TEXT);
        CREATE TABLE IF NOT EXISTS runs(name TEXT PRIMARY KEY, completed TEXT);
        CREATE TABLE IF NOT EXISTS usage(day TEXT,kind TEXT,amount INTEGER NOT NULL,PRIMARY KEY(day,kind));
        CREATE TABLE IF NOT EXISTS pending_jobs(id TEXT PRIMARY KEY,job TEXT NOT NULL,created TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS feed_windows(window TEXT,source TEXT,state TEXT NOT NULL,PRIMARY KEY(window,source));
        CREATE TABLE IF NOT EXISTS actions(id TEXT PRIMARY KEY,job_id TEXT NOT NULL,kind TEXT NOT NULL,deadline TEXT,state TEXT NOT NULL,evidence TEXT NOT NULL,created TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS lockrow(id INTEGER PRIMARY KEY CHECK(id=1),owner TEXT);
        """)
        # Legacy NEEDS_INPUT rows with confirmed submission evidence are applications, not draft jobs.
        for row in self.db.execute("SELECT id,status,receipt FROM jobs WHERE status='NEEDS_INPUT' AND receipt IS NOT NULL").fetchall():
            receipt=json.loads(row["receipt"])
            if receipt.get("confirmed") and not receipt.get("simulated"):
                self.update(row["id"],"SUBMITTED")
                self.action(row["id"],"NEEDS_INPUT",None,{"migration":"legacy submitted row; review last employer request"})
    @contextlib.contextmanager
    def transaction(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
    def get(self,key,default=None):
        row=self.db.execute("SELECT v FROM config WHERE k=?",(key,)).fetchone()
        return json.loads(row[0]) if row else default
    def put(self,key,value):
        self.db.execute("INSERT OR REPLACE INTO config VALUES (?,?)",(key,json.dumps(value)))
    @contextlib.contextmanager
    def lock(self):
        # POSIX advisory flock releases automatically on process death. No expiring lock during I/O.
        import fcntl
        lockpath=str(self.path)+".lock"
        fd=os.open(lockpath,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
        try:
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            yield
        finally:
            os.close(fd)
    def find(self,job):
        for key in job.keys():
            r=self.db.execute("SELECT id FROM aliases WHERE key=?",(key,)).fetchone()
            if r: return r[0]
    def record(self,job,status,reason,fields=None):
        from dataclasses import asdict
        jid=self.find(job) or job.id
        self.db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET job=excluded.job,status=excluded.status,reason=excluded.reason,fields=excluded.fields,updated=excluded.updated",(jid,json.dumps(asdict(job)),status,json.dumps(reason),json.dumps(fields or {}),None,timestamp()))
        for k in job.keys():
            self.db.execute("INSERT OR IGNORE INTO aliases VALUES (?,?)",(k,jid))
        return jid
    def row(self,jid):
        return self.db.execute("SELECT * FROM jobs WHERE id=?",(jid,)).fetchone()
    def update(self,jid,status,receipt=None):
        self.db.execute("UPDATE jobs SET status=?,receipt=COALESCE(?,receipt),updated=? WHERE id=?",(status,json.dumps(receipt) if receipt else None,timestamp(),jid))
    def rows(self):
        return [dict(r) for r in self.db.execute("SELECT * FROM jobs ORDER BY updated")]
    def consume(self,day,kind,n,limit):
        with self.transaction():
            current=self.db.execute("SELECT amount FROM usage WHERE day=? AND kind=?",(day,kind)).fetchone()
            if (current[0] if current else 0)+n>limit: return False
            self.db.execute("INSERT INTO usage VALUES (?,?,?) ON CONFLICT(day,kind) DO UPDATE SET amount=amount+excluded.amount",(day,kind,n))
            return True
    def attempt_count(self,day):
        return self.db.execute("SELECT COUNT(*) FROM attempts WHERE day=?",(day,)).fetchone()[0]
    def previously_submitted(self,jid):
        row=self.row(jid)
        if not row: return False
        return bool(row["receipt"] or self.db.execute("SELECT 1 FROM attempts WHERE id=?",(jid,)).fetchone())
    def queue(self,job):
        from dataclasses import asdict
        self.db.execute("INSERT INTO pending_jobs VALUES (?,?,?) ON CONFLICT(id) DO UPDATE SET job=excluded.job",(job.id,json.dumps(asdict(job)),timestamp()))
    def pending(self,limit=10000):
        from .models import Job
        return [Job(**json.loads(r["job"])) for r in self.db.execute("SELECT job FROM pending_jobs ORDER BY created,id LIMIT ?",(limit,))]
    def pending_count(self): return self.db.execute("SELECT COUNT(*) FROM pending_jobs").fetchone()[0]
    def unqueue(self,job):
        self.db.execute("DELETE FROM pending_jobs WHERE id=?",(job.id,))
    def feed(self,window,source):
        row=self.db.execute("SELECT state FROM feed_windows WHERE window=? AND source=?",(window,source)).fetchone()
        return json.loads(row[0]) if row else {}
    def save_feed(self,window,source,state):
        self.db.execute("INSERT OR REPLACE INTO feed_windows VALUES (?,?,?)",(window,source,json.dumps(state)))
    def action(self,jid,kind,deadline,evidence):
        from .models import digest
        key=digest(jid+":"+kind+":"+str(deadline or "")+":"+str(evidence.get("action_fingerprint","") if not deadline else ""))
        cursor=self.db.execute("INSERT OR IGNORE INTO actions VALUES (?,?,?,?,?,?,?)",(key,jid,kind,deadline,"PENDING",json.dumps(evidence),timestamp()))
        return key if cursor.rowcount else None
    def reserve(self,jid,day,limit):
        with self.transaction():
            if self.db.execute("SELECT COUNT(*) FROM attempts WHERE day=?",(day,)).fetchone()[0]>=limit: return False
            if self.db.execute("SELECT 1 FROM attempts WHERE id=?",(jid,)).fetchone(): return False
            self.db.execute("INSERT INTO attempts VALUES (?,?,?)",(jid,day,timestamp()))
            self.update(jid,"SUBMISSION_UNVERIFIED")
            return True
    def event(self,mid,text):
        self.db.execute("INSERT OR IGNORE INTO outbox VALUES (?,?,?,?)",(mid,text,"PENDING",timestamp()))
    def close(self):
        self.db.close()
