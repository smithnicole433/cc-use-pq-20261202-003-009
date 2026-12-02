"""为名册、派遣与交接证据提供一致的读写事务。"""

from contextlib import contextmanager
from pathlib import Path
import sqlite3

from .contract import Fault

SCHEMA_VERSION = 2
SCHEMA = """
CREATE TABLE employers(
    code TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('facility','carrier','household')),
    region TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1))
);
CREATE TABLE persons(
    code TEXT PRIMARY KEY,
    display TEXT NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE TABLE workers(
    code TEXT PRIMARY KEY,
    person TEXT NOT NULL REFERENCES persons(code),
    employer TEXT NOT NULL REFERENCES employers(code),
    role TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1)),
    epoch INTEGER NOT NULL DEFAULT 1,
    display TEXT NOT NULL
);
CREATE INDEX worker_person_idx ON workers(person,code);
CREATE INDEX worker_employer_idx ON workers(employer,code);
CREATE TABLE worker_certificates(
    code TEXT PRIMARY KEY,
    worker TEXT NOT NULL REFERENCES workers(code),
    start INTEGER NOT NULL,
    finish INTEGER NOT NULL CHECK(finish > start),
    revoked INTEGER,
    issued_at INTEGER NOT NULL
);
CREATE INDEX worker_cert_lookup ON worker_certificates(worker,start,finish);
CREATE TABLE duties(
    code TEXT PRIMARY KEY,
    worker TEXT NOT NULL REFERENCES workers(code),
    person TEXT NOT NULL REFERENCES persons(code),
    start INTEGER NOT NULL,
    finish INTEGER NOT NULL CHECK(finish>start),
    state TEXT NOT NULL DEFAULT 'active' CHECK(state IN ('active','closed')),
    closed_at INTEGER,
    close_reason TEXT,
    created_at INTEGER NOT NULL
);
CREATE INDEX duties_worker_time ON duties(worker,state,start,finish);
CREATE INDEX duties_person_time ON duties(person,state,start,finish);
CREATE TABLE badges(
    code TEXT PRIMARY KEY,
    worker TEXT NOT NULL REFERENCES workers(code),
    issued_at INTEGER NOT NULL,
    valid_until INTEGER NOT NULL CHECK(valid_until > issued_at),
    withdrawn INTEGER,
    person_epoch INTEGER NOT NULL
);
CREATE INDEX badge_worker_idx ON badges(worker,withdrawn);
CREATE TABLE challenges(
    nonce TEXT PRIMARY KEY,
    badge TEXT NOT NULL REFERENCES badges(code),
    certificate TEXT NOT NULL REFERENCES worker_certificates(code),
    position TEXT REFERENCES workers(code),
    person TEXT REFERENCES persons(code),
    person_epoch INTEGER NOT NULL,
    issued_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('open','used','invalid')),
    purpose TEXT NOT NULL,
    command_digest TEXT NOT NULL
);
CREATE INDEX challenges_badge_idx ON challenges(badge,state,expires_at);
CREATE TABLE vehicles(
    code TEXT PRIMARY KEY,
    carrier TEXT NOT NULL REFERENCES employers(code),
    label TEXT NOT NULL,
    capabilities TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1)),
    epoch INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX vehicle_carrier_idx ON vehicles(carrier,enabled);
CREATE TABLE vehicle_certificates(
    code TEXT PRIMARY KEY,
    vehicle TEXT NOT NULL REFERENCES vehicles(code),
    start INTEGER NOT NULL,
    finish INTEGER NOT NULL CHECK(finish > start),
    revoked INTEGER,
    issued_at INTEGER NOT NULL
);
CREATE INDEX veh_cert_lookup ON vehicle_certificates(vehicle,start,finish);
CREATE TABLE trips(
    code TEXT PRIMARY KEY,
    sender TEXT NOT NULL REFERENCES employers(code),
    destination TEXT NOT NULL REFERENCES employers(code),
    receiver TEXT NOT NULL REFERENCES workers(code),
    patient_alias TEXT NOT NULL,
    carrier TEXT NOT NULL REFERENCES employers(code),
    window_start INTEGER NOT NULL,
    window_end INTEGER NOT NULL CHECK(window_end > window_start),
    equipment TEXT NOT NULL,
    stage TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    current_plan TEXT REFERENCES plans(code),
    custody_org TEXT NOT NULL REFERENCES employers(code),
    custody_worker TEXT REFERENCES workers(code),
    suspended INTEGER NOT NULL DEFAULT 0 CHECK(suspended IN (0,1)),
    suspend_reason TEXT,
    created_at INTEGER NOT NULL,
    changed_at INTEGER NOT NULL
);
CREATE INDEX trip_sender_idx ON trips(sender,code);
CREATE INDEX trip_destination_idx ON trips(destination,code);
CREATE INDEX trip_carrier_idx ON trips(carrier,stage,code);
CREATE TABLE plans(
    code TEXT PRIMARY KEY,
    trip TEXT NOT NULL REFERENCES trips(code),
    dispatcher TEXT NOT NULL REFERENCES workers(code),
    driver TEXT NOT NULL REFERENCES workers(code),
    driver_certificate TEXT NOT NULL REFERENCES worker_certificates(code),
    driver_epoch INTEGER NOT NULL,
    escort TEXT NOT NULL REFERENCES workers(code),
    escort_certificate TEXT NOT NULL REFERENCES worker_certificates(code),
    escort_epoch INTEGER NOT NULL,
    vehicle TEXT NOT NULL REFERENCES vehicles(code),
    vehicle_certificate TEXT NOT NULL REFERENCES vehicle_certificates(code),
    vehicle_epoch INTEGER NOT NULL,
    issued_at INTEGER NOT NULL,
    closed_at INTEGER,
    close_reason TEXT
);
CREATE INDEX plans_busy_driver ON plans(driver,closed_at);
CREATE INDEX plans_busy_escort ON plans(escort,closed_at);
CREATE INDEX plans_busy_vehicle ON plans(vehicle,closed_at);
CREATE INDEX plans_trip_idx ON plans(trip,issued_at);
CREATE TABLE acknowledgments(
    plan TEXT NOT NULL REFERENCES plans(code),
    worker TEXT NOT NULL REFERENCES workers(code),
    certificate TEXT NOT NULL REFERENCES worker_certificates(code),
    badge TEXT NOT NULL REFERENCES badges(code),
    affirmed_at INTEGER NOT NULL,
    PRIMARY KEY(plan,worker)
);
CREATE TABLE ceremonies(
    code TEXT PRIMARY KEY,
    trip TEXT NOT NULL REFERENCES trips(code),
    plan TEXT NOT NULL REFERENCES plans(code),
    stage TEXT NOT NULL CHECK(stage IN ('pickup','arrival')),
    trip_version INTEGER NOT NULL,
    starter TEXT NOT NULL REFERENCES workers(code),
    starter_org TEXT NOT NULL REFERENCES employers(code),
    starter_person TEXT NOT NULL DEFAULT '',
    starter_role TEXT NOT NULL DEFAULT '',
    starter_display TEXT NOT NULL DEFAULT '',
    starter_epoch INTEGER NOT NULL,
    starter_badge TEXT NOT NULL REFERENCES badges(code),
    starter_certificate TEXT NOT NULL REFERENCES worker_certificates(code),
    counterpart TEXT NOT NULL REFERENCES workers(code),
    counterpart_person TEXT NOT NULL DEFAULT '',
    counterpart_role TEXT NOT NULL DEFAULT '',
    counterpart_display TEXT NOT NULL DEFAULT '',
    started_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('open','completed','void')),
    changed_at INTEGER NOT NULL,
    reason TEXT
);
CREATE UNIQUE INDEX ceremony_one_open ON ceremonies(trip) WHERE state='open';
CREATE TABLE custody_receipts(
    seq INTEGER PRIMARY KEY,
    ceremony TEXT NOT NULL UNIQUE REFERENCES ceremonies(code),
    trip TEXT NOT NULL REFERENCES trips(code),
    plan TEXT NOT NULL REFERENCES plans(code),
    stage TEXT NOT NULL,
    first_worker TEXT NOT NULL REFERENCES workers(code),
    first_person TEXT NOT NULL DEFAULT '',
    first_role TEXT NOT NULL DEFAULT '',
    first_display TEXT NOT NULL DEFAULT '',
    first_badge TEXT NOT NULL REFERENCES badges(code),
    first_certificate TEXT NOT NULL REFERENCES worker_certificates(code),
    second_worker TEXT NOT NULL REFERENCES workers(code),
    second_person TEXT NOT NULL DEFAULT '',
    second_role TEXT NOT NULL DEFAULT '',
    second_display TEXT NOT NULL DEFAULT '',
    second_badge TEXT NOT NULL REFERENCES badges(code),
    second_certificate TEXT NOT NULL REFERENCES worker_certificates(code),
    sender TEXT NOT NULL REFERENCES employers(code),
    destination TEXT NOT NULL REFERENCES employers(code),
    carrier TEXT NOT NULL REFERENCES employers(code),
    from_employer TEXT NOT NULL REFERENCES employers(code),
    to_employer TEXT NOT NULL REFERENCES employers(code),
    old_version INTEGER NOT NULL,
    new_version INTEGER NOT NULL,
    transferred_at INTEGER NOT NULL,
    UNIQUE(trip,stage)
);
CREATE INDEX custody_receipt_trip_idx ON custody_receipts(trip,seq);
CREATE TABLE relays(
    code TEXT PRIMARY KEY,
    trip TEXT NOT NULL REFERENCES trips(code),
    plan TEXT NOT NULL REFERENCES plans(code),
    new_plan TEXT NOT NULL,
    seat TEXT NOT NULL CHECK(seat IN ('driver','escort')),
    from_worker TEXT NOT NULL REFERENCES workers(code),
    from_person TEXT NOT NULL REFERENCES persons(code),
    to_worker TEXT NOT NULL REFERENCES workers(code),
    to_person TEXT NOT NULL REFERENCES persons(code),
    initiated_by TEXT NOT NULL REFERENCES workers(code),
    initiated_at INTEGER NOT NULL,
    from_confirmed_at INTEGER,
    to_confirmed_at INTEGER,
    completed_at INTEGER,
    state TEXT NOT NULL CHECK(state IN ('open','completed','void')),
    reason TEXT,
    created_at INTEGER NOT NULL
);
CREATE UNIQUE INDEX relay_one_open_seat ON relays(trip,seat) WHERE state='open';
CREATE INDEX relay_trip_idx ON relays(trip,created_at);
CREATE TABLE events(
    seq INTEGER PRIMARY KEY,
    at INTEGER NOT NULL,
    action TEXT NOT NULL,
    actor TEXT NOT NULL,
    trip TEXT REFERENCES trips(code),
    subject TEXT NOT NULL,
    facts TEXT NOT NULL,
    audiences TEXT NOT NULL,
    prev TEXT NOT NULL,
    checksum TEXT NOT NULL UNIQUE
);
CREATE TABLE event_access(
    employer TEXT NOT NULL REFERENCES employers(code),
    seq INTEGER NOT NULL REFERENCES events(seq),
    PRIMARY KEY(employer,seq)
);
CREATE TRIGGER receipt_immutable_update BEFORE UPDATE ON custody_receipts
BEGIN SELECT RAISE(ABORT,'immutable'); END;
CREATE TRIGGER receipt_immutable_delete BEFORE DELETE ON custody_receipts
BEGIN SELECT RAISE(ABORT,'immutable'); END;
CREATE TRIGGER event_immutable_update BEFORE UPDATE ON events
BEGIN SELECT RAISE(ABORT,'immutable'); END;
CREATE TRIGGER event_immutable_delete BEFORE DELETE ON events
BEGIN SELECT RAISE(ABORT,'immutable'); END;
CREATE TABLE actions(
    worker TEXT NOT NULL REFERENCES workers(code),
    identifier TEXT NOT NULL,
    digest TEXT NOT NULL,
    result TEXT NOT NULL,
    decided_at INTEGER NOT NULL,
    PRIMARY KEY(worker,identifier)
);
"""


class Database:
    """公开操作按事务确定真实的资格和交接顺序。"""

    def __init__(self, path, timeout=4):
        self.path = Path(path).resolve()
        self.timeout = timeout

    def connect(self, create=False):
        mode = "rwc" if create else "rw"
        cx = sqlite3.connect(
            f"{self.path.as_uri()}?mode={mode}", uri=True, timeout=self.timeout, isolation_level=None,
        )
        cx.row_factory = sqlite3.Row
        cx.execute("PRAGMA foreign_keys = ON")
        cx.execute("PRAGMA trusted_schema = OFF")
        return cx

    def initialize(self):
        cx = self.connect(create=True)
        try:
            cx.execute("PRAGMA journal_mode = WAL")
            cx.execute("BEGIN IMMEDIATE")
            version = cx.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 1, SCHEMA_VERSION):
                raise RuntimeError("无法打开未知数据库版本")
            if version == 0:
                statement = ""
                for line in SCHEMA.splitlines(keepends=True):
                    statement += line
                    if sqlite3.complete_statement(statement):
                        cx.execute(statement)
                        statement = ""
                if statement.strip():
                    raise RuntimeError("数据库结构有未结束的语句")
                cx.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            elif version == 1:
                self.migrate_v1_to_v2(cx)
                cx.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            cx.commit()
        finally:
            cx.close()

    @staticmethod
    def migrate_v1_to_v2(cx):
        """把单岗位名册升级为实名主体 + 多岗位 + 当班区间，旧行各自成为主体。"""
        cx.execute("ALTER TABLE workers ADD COLUMN person TEXT")
        cx.execute("CREATE TABLE persons("
                   "code TEXT PRIMARY KEY,display TEXT NOT NULL,created_at INTEGER NOT NULL)")
        cx.execute("INSERT INTO persons(code,display,created_at) "
                  "SELECT code,display,0 FROM workers")
        cx.execute("UPDATE workers SET person=code WHERE person IS NULL")
        cx.execute("CREATE INDEX worker_person_idx ON workers(person,code)")
        cx.execute("CREATE TABLE duties("
                   "code TEXT PRIMARY KEY,worker TEXT NOT NULL REFERENCES workers(code),"
                   "person TEXT NOT NULL REFERENCES persons(code),start INTEGER NOT NULL,"
                   "finish INTEGER NOT NULL CHECK(finish>start),"
                   "state TEXT NOT NULL DEFAULT 'active' CHECK(state IN ('active','closed')),"
                   "closed_at INTEGER,close_reason TEXT,created_at INTEGER NOT NULL)")
        cx.execute("CREATE INDEX duties_worker_time ON duties(worker,state,start,finish)")
        cx.execute("CREATE INDEX duties_person_time ON duties(person,state,start,finish)")
        cx.execute("ALTER TABLE challenges ADD COLUMN position TEXT")
        cx.execute("ALTER TABLE challenges ADD COLUMN person TEXT")
        cx.execute("UPDATE challenges SET position=(SELECT b.worker FROM badges b WHERE b.code=challenges.badge),"
                   "person=(SELECT w.person FROM badges b JOIN workers w ON w.code=b.worker "
                   "WHERE b.code=challenges.badge)")
        for column in ("starter_person", "starter_role", "starter_display",
                       "counterpart_person", "counterpart_role", "counterpart_display"):
            cx.execute(f"ALTER TABLE ceremonies ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
        cx.execute("UPDATE ceremonies SET starter_person=(SELECT person FROM workers WHERE code=starter),"
                   "starter_role=(SELECT role FROM workers WHERE code=starter),"
                   "starter_display=(SELECT display FROM workers WHERE code=starter)")
        cx.execute("UPDATE ceremonies SET counterpart_person=(SELECT person FROM workers WHERE code=counterpart),"
                   "counterpart_role=(SELECT role FROM workers WHERE code=counterpart),"
                   "counterpart_display=(SELECT display FROM workers WHERE code=counterpart)")
        for column in ("first_person", "first_role", "first_display",
                       "second_person", "second_role", "second_display"):
            cx.execute(f"ALTER TABLE custody_receipts ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
        cx.execute("UPDATE custody_receipts SET first_person=(SELECT person FROM workers WHERE code=first_worker),"
                   "first_role=(SELECT role FROM workers WHERE code=first_worker),"
                   "first_display=(SELECT display FROM workers WHERE code=first_worker)")
        cx.execute("UPDATE custody_receipts SET second_person=(SELECT person FROM workers WHERE code=second_worker),"
                   "second_role=(SELECT role FROM workers WHERE code=second_worker),"
                   "second_display=(SELECT display FROM workers WHERE code=second_worker)")
        cx.execute("CREATE TABLE relays("
                   "code TEXT PRIMARY KEY,trip TEXT NOT NULL REFERENCES trips(code),"
                   "plan TEXT NOT NULL REFERENCES plans(code),new_plan TEXT NOT NULL,"
                   "seat TEXT NOT NULL CHECK(seat IN ('driver','escort')),"
                   "from_worker TEXT NOT NULL REFERENCES workers(code),"
                   "from_person TEXT NOT NULL REFERENCES persons(code),"
                   "to_worker TEXT NOT NULL REFERENCES workers(code),"
                   "to_person TEXT NOT NULL REFERENCES persons(code),"
                   "initiated_by TEXT NOT NULL REFERENCES workers(code),initiated_at INTEGER NOT NULL,"
                   "from_confirmed_at INTEGER,to_confirmed_at INTEGER,completed_at INTEGER,"
                   "state TEXT NOT NULL CHECK(state IN ('open','completed','void')),"
                   "reason TEXT,created_at INTEGER NOT NULL)")
        cx.execute("CREATE UNIQUE INDEX relay_one_open_seat ON relays(trip,seat) WHERE state='open'")
        cx.execute("CREATE INDEX relay_trip_idx ON relays(trip,created_at)")

    @contextmanager
    def transaction(self, *, write=False):
        cx = self.connect()
        try:
            if cx.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
                raise RuntimeError("数据库尚未初始化或版本不兼容")
            if not write:
                cx.execute("PRAGMA query_only = ON")
            cx.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield cx
            cx.commit()
        except sqlite3.OperationalError as exc:
            if getattr(exc, "sqlite_errorcode", 0) & 255 in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise Fault("storage_busy", "数据暂时忙，请稍后使用相同操作编号重试", 503) from exc
            raise
        finally:
            cx.close()
