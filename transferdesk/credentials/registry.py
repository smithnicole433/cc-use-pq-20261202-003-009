"""登记机构、实名主体、多岗位、当班区间、资格和车辆认证。"""

import hashlib
import json

from ..contract import (
    EQUIPMENT, IDENTIFIER, ORG_ROLES, ORG_TYPES, boolean, clash, deny, equipment, identifier,
    interval, missing, obj, reject, selection, text,
)
from ..evidence import ledger

MAX_CERTIFICATE_PERIOD = 370 * 86_400
MAX_DUTY_PERIOD = 370 * 86_400
MAX_ROSTER_GROUP = 100

PERSON_KEYS = ("persons", "people", "subjects")
WORKER_PERSON_KEYS = ("person", "subject", "person_code", "natural_person")
DUTY_KEYS = ("duties", "shifts", "duty_shifts", "schedules", "on_duties")
DUTY_WORKER_KEYS = ("worker", "position", "post", "worker_code")
POSITION_GROUP_KEYS = ("positions", "staff")


def find(cx, table, code):
    if table not in {"employers", "workers", "vehicles", "worker_certificates", "vehicle_certificates",
                     "badges", "persons", "duties", "relays"}:
        raise ValueError("不支持的名册集合")
    row = cx.execute(f"SELECT * FROM {table} WHERE code=?", (code,)).fetchone()
    if row is None:
        missing()
    return row


def unique(cx, table, code):
    if cx.execute(f"SELECT 1 FROM {table} WHERE code=?", (code,)).fetchone():
        clash("roster_conflict", "名册编号已使用")


def employer(cx, code, *, kinds=None, active=True):
    row = find(cx, "employers", code)
    if active and not row["active"]:
        deny("机构已停用")
    if kinds is not None and row["kind"] not in kinds:
        deny("机构类型与业务要求不符")
    return row


def register_employer(cx, now, data):
    obj(data, required=("code", "label", "kind", "region"))
    code = identifier(data["code"], "机构编号")
    label = text(data["label"], "机构名称")
    kind = selection(data["kind"], ORG_TYPES, "机构类型")
    region = identifier(data["region"], "服务区域")
    unique(cx, "employers", code)
    cx.execute(
        "INSERT INTO employers(code,label,kind,region) VALUES(?,?,?,?)",
        (code, label, kind, region),
    )
    ledger.append(cx, now, "employer_added", "registry", code, audience=(code,), facts={"kind": kind})
    return code


def register_person(cx, now, data):
    """登记一个实名主体；同一自然人的所有岗位都挂在同一编号下。"""
    obj(data, required=("code", "display"))
    code = identifier(data["code"], "实名主体编号")
    display = text(data["display"], "实名显示名", limit=100)
    unique(cx, "persons", code)
    cx.execute("INSERT INTO persons(code,display,created_at) VALUES(?,?,?)", (code, display, now))
    ledger.append(cx, now, "person_registered", "registry", code, audience=(),
                  facts={"display": display})
    return code


def ensure_person(cx, code, display, now):
    row = cx.execute("SELECT code FROM persons WHERE code=?", (code,)).fetchone()
    if row is None:
        cx.execute("INSERT INTO persons(code,display,created_at) VALUES(?,?,?)",
                   (code, display or code, now))
    return code


def auto_duty_code(worker_code):
    code = f"duty-{worker_code}"
    if len(code) <= 64:
        return code
    digest = hashlib.sha1(worker_code.encode("utf-8")).hexdigest()[:16]
    return f"duty-{digest}"


def register_duty(cx, now, data):
    """为一个岗位登记半开当班区间；同一岗位区间不得重叠，跨岗位允许重叠。"""
    obj(data, required=("code", "start", "finish"), optional=(*DUTY_WORKER_KEYS, "person", "reason"))
    code = identifier(data["code"], "当班区间编号")
    worker_value = next((data[key] for key in DUTY_WORKER_KEYS if key in data), None)
    if worker_value is None:
        reject("invalid_fields", "当班区间须指定所属岗位")
    worker_code = identifier(worker_value, "岗位编号")
    worker = find(cx, "workers", worker_code)
    start, finish = interval(data, "start", "finish", maximum=MAX_DUTY_PERIOD)
    unique(cx, "duties", code)
    overlap = cx.execute(
        """SELECT 1 FROM duties WHERE worker=? AND state='active'
            AND start<? AND finish>? LIMIT 1""",
        (worker_code, finish, start),
    ).fetchone()
    if overlap:
        clash("duty_overlap", "同一岗位已有覆盖该时段的当班区间")
    person = data.get("person") or worker["person"]
    person = identifier(person, "实名主体编号")
    ensure_person(cx, person, worker["display"], now)
    if person != worker["person"]:
        clash("duty_person_mismatch", "当班区间所属主体与岗位登记主体不一致")
    reason = text(data["reason"], "排班说明", limit=120) if data.get("reason") else None
    cx.execute(
        """INSERT INTO duties(code,worker,person,start,finish,state,closed_at,close_reason,created_at)
           VALUES(?,?,?,?,?,'active',NULL,?,?)""",
        (code, worker_code, person, start, finish, reason, now),
    )
    ledger.append(cx, now, "duty_registered", "registry", code, audience=(worker["employer"],),
                  facts={"worker": worker_code, "person": person, "start": start, "finish": finish})
    return code


def close_duty(cx, now, code, reason="shift_closed"):
    duty = find(cx, "duties", identifier(code, "当班区间编号"))
    changed = duty["state"] == "active"
    if changed:
        cx.execute("UPDATE duties SET state='closed',closed_at=?,close_reason=? WHERE code=?",
                   (now, reason, code))
        ledger.append(cx, now, "duty_closed", "registry", code, audience=(),
                      facts={"worker": duty["worker"], "reason": reason})
    return {"duty": code, "changed": changed}


def register_worker(cx, now, data):
    extra = ("person", "subject", "person_code", "natural_person", "duty", "duty_code",
             "duty_start", "duty_finish", "start", "finish")
    obj(data, required=("code", "employer", "display", "role"), optional=extra)
    code = identifier(data["code"], "人员岗位编号")
    company = employer(cx, identifier(data["employer"], "机构编号"))
    role = selection(data["role"], ORG_ROLES[company["kind"]], "岗位")
    label = text(data["display"], "名册显示名")
    unique(cx, "workers", code)
    person_value = next((data[key] for key in WORKER_PERSON_KEYS if key in data), code)
    person_code = identifier(person_value, "实名主体编号")
    ensure_person(cx, person_code, label, now)
    cx.execute(
        "INSERT INTO workers(code,person,employer,role,display) VALUES(?,?,?,?,?)",
        (code, person_code, company["code"], role, label),
    )
    ledger.append(cx, now, "worker_added", "registry", code, audience=(company["code"],),
                  facts={"role": role, "person": person_code})
    # 岗位行内可直接携带一条当班区间，便于单岗位机构按原名册习惯登记。
    inline = None
    if any(key in data for key in ("duty_start", "duty_finish", "start", "finish")):
        inline = {
            "code": data.get("duty_code") or (data["duty"] if isinstance(data.get("duty"), str) else None)
                     or auto_duty_code(code),
            "start": data.get("duty_start", data.get("start")),
            "finish": data.get("duty_finish", data.get("finish")),
        }
    elif isinstance(data.get("duty"), dict):
        duty_doc = data["duty"]
        inline = {
            "code": duty_doc.get("code") or duty_doc.get("duty") or auto_duty_code(code),
            "start": duty_doc.get("start", duty_doc.get("duty_start")),
            "finish": duty_doc.get("finish", duty_doc.get("duty_finish")),
        }
    if inline is not None:
        register_duty(cx, now, {"worker": code, **{k: v for k, v in inline.items() if v is not None}})
    return code


def register_position(cx, now, data):
    """``positions`` 数组是多岗位名册的别名形态：每项就是一个实名主体的岗位。"""
    if "code" not in data and "position" in data:
        data = {**data, "code": data["position"]}
    return register_worker(cx, now, data)


def register_vehicle(cx, now, data):
    obj(data, required=("code", "carrier", "label", "capabilities"))
    code = identifier(data["code"], "车辆编号")
    org = employer(cx, identifier(data["carrier"], "承运机构"), kinds={"carrier"})
    label = text(data["label"], "车辆名称")
    capabilities = equipment(data["capabilities"])
    unique(cx, "vehicles", code)
    encoded = json.dumps(capabilities, ensure_ascii=False)
    cx.execute(
        "INSERT INTO vehicles(code,carrier,label,capabilities) VALUES(?,?,?,?)",
        (code, org["code"], label, encoded),
    )
    ledger.append(cx, now, "vehicle_added", "registry", code, audience=(org["code"],),
                  facts={"equipment": capabilities})
    return code


def certificate_table(kind):
    if kind == "worker":
        return "worker_certificates", "worker", "workers", "employer"
    if kind == "vehicle":
        return "vehicle_certificates", "vehicle", "vehicles", "carrier"
    reject("certificate_type", "资格类型不支持")


def register_certificate(cx, now, data, kind):
    table, key, subjects, org_key = certificate_table(kind)
    obj(data, required=("code", key, "start", "finish"))
    code = identifier(data["code"], "资格编号")
    subject = find(cx, subjects, identifier(data[key], "资格主体"))
    start, finish = interval(data, "start", "finish", maximum=MAX_CERTIFICATE_PERIOD)
    unique(cx, table, code)
    overlap = cx.execute(
        f"""SELECT 1 FROM {table} WHERE {key}=? AND revoked IS NULL
            AND start<? AND finish>? LIMIT 1""",
        (subject["code"], finish, start),
    ).fetchone()
    if overlap:
        clash("certificate_overlap", "同一主体有覆盖该时段的未撤销资格")
    cx.execute(
        f"INSERT INTO {table}(code,{key},start,finish,issued_at) VALUES(?,?,?,?,?)",
        (code, subject["code"], start, finish, now),
    )
    ledger.append(cx, now, "certificate_added", "registry", code, audience=(subject[org_key],),
                  facts={"type": kind, "subject": subject["code"], "start": start, "finish": finish})
    return code


def import_roster(cx, now, data):
    # 处理顺序即依赖顺序：实名主体先于岗位，岗位先于资格与当班区间。
    kinds = [
        ("persons", PERSON_KEYS, register_person),
        ("employers", ("employers",), register_employer),
        ("workers", ("workers",), register_worker),
        ("positions", POSITION_GROUP_KEYS, register_position),
        ("vehicles", ("vehicles",), register_vehicle),
        ("worker_certificates", ("worker_certificates",),
         lambda conn, at, item: register_certificate(conn, at, item, "worker")),
        ("vehicle_certificates", ("vehicle_certificates",),
         lambda conn, at, item: register_certificate(conn, at, item, "vehicle")),
        ("duties", DUTY_KEYS, register_duty),
    ]
    all_keys = {key for _, keys, _ in kinds for key in keys}
    obj(data, optional=tuple(sorted(all_keys)))
    if not data or not any(data.values()):
        reject("empty_manifest", "本次未提供名册项目")
    for key, values in data.items():
        if key not in all_keys or not isinstance(values, list) or len(values) > MAX_ROSTER_GROUP:
            reject("manifest_limit", f"{key} 必须是至多 {MAX_ROSTER_GROUP} 项的数组")
    result = {}
    for canonical, keys, action in kinds:
        for key in keys:
            if key in data:
                result[key] = [action(cx, now, item) for item in data[key]]
    return result


def current_certificate(cx, kind, subject, at, *, until=None):
    table, key, _, _ = certificate_table(kind)
    end = at if until is None else until
    comparator = ">" if until is None else ">="
    return cx.execute(
        f"""SELECT * FROM {table} WHERE {key}=? AND revoked IS NULL AND start<=?
            AND finish{comparator}? ORDER BY start DESC LIMIT 1""",
        (subject, at, end),
    ).fetchone()


def held_certificate(cx, kind, code, subject, now):
    table, key, _, _ = certificate_table(kind)
    return cx.execute(
        f"""SELECT * FROM {table} WHERE code=? AND {key}=? AND revoked IS NULL
            AND start<=? AND finish>?""",
        (code, subject, now, now),
    ).fetchone()


def worker_at(cx, code, now=None):
    return cx.execute(
        """SELECT w.*,e.active AS employer_active
           FROM workers w JOIN employers e ON w.employer=e.code WHERE w.code=?""",
        (code,),
    ).fetchone()


def active_worker(row):
    return bool(row and row["enabled"] and row["employer_active"])


def duty_at(cx, worker_code, at):
    """返回岗位在时刻 ``at`` 有效的当班区间（半开），没有则 None。"""
    return cx.execute(
        """SELECT * FROM duties WHERE worker=? AND state='active'
            AND start<=? AND finish>? ORDER BY start DESC LIMIT 1""",
        (worker_code, at, at),
    ).fetchone()


def position_has_duties(cx, worker_code):
    return cx.execute("SELECT 1 FROM duties WHERE worker=? LIMIT 1", (worker_code,)).fetchone() is not None


def require_duty_live(cx, now, worker_code):
    """命令当下核对当班权限；从未登记当班区间的旧岗位保持始终可用。"""
    if not position_has_duties(cx, worker_code):
        return None
    row = duty_at(cx, worker_code, now)
    if row is None:
        clash("duty_not_active", "该岗位当前不在登记的当班区间内，不能以此当班身份办理")
    return row


def require_duty_covering(cx, worker_row, at, until):
    """派遣/预约时要求当班区间覆盖核定的计划区间，与资格覆盖口径一致。"""
    code = worker_row["code"]
    if not position_has_duties(cx, code):
        return None
    row = cx.execute(
        """SELECT * FROM duties WHERE worker=? AND state='active'
            AND start<=? AND finish>=? ORDER BY start DESC LIMIT 1""",
        (code, at, until),
    ).fetchone()
    if row is None:
        clash("duty_outside_window", "当班区间未覆盖本次转运核定的计划区间")
    return row


def resolve_selector(cx, now, anchor, selection):
    """把命令声明的岗位选择解析为同一实名主体名下的岗位行。

    选择值可以是岗位编号，也可以是角色名（该主体名下该角色须唯一）。
    设备凭据锚定的岗位与被选岗位必须属于同一实名主体。
    """
    if not isinstance(selection, str) or not selection.strip():
        reject("invalid_choice", "须明确选择本次命令有效的岗位")
    wanted = selection.strip()
    row = None
    if IDENTIFIER.fullmatch(wanted):
        row = cx.execute(
            """SELECT w.*, e.active AS employer_active
               FROM workers w JOIN employers e ON w.employer=e.code WHERE w.code=?""",
            (wanted,),
        ).fetchone()
    if row is None:
        candidates = cx.execute(
            """SELECT w.*, e.active AS employer_active FROM workers w
               JOIN employers e ON w.employer=e.code
               WHERE w.person=? AND w.role=? ORDER BY w.code""",
            (anchor["person"], wanted),
        ).fetchall()
        if not candidates:
            reject("position_unavailable", "该实名主体没有所声明的授权岗位")
        if len(candidates) > 1:
            clash("selection_ambiguous", "同一主体有多个该角色岗位，请用岗位编号明确选择")
        row = candidates[0]
    if row["person"] != anchor["person"]:
        deny("只能选择本设备持有人所属实名主体名下的岗位")
    if not active_worker(row):
        deny("所选择的岗位或其机构已停用")
    return row


def operational_worker(cx, code, role, at, until):
    row = worker_at(cx, code, at)
    if not active_worker(row) or row["role"] != role:
        deny("指定人员岗位或登记状态无法承担此操作")
    certificate = current_certificate(cx, "worker", code, at, until=until)
    if certificate is None:
        clash("worker_unqualified", "名册上没有覆盖转运区间的人员资格")
    require_duty_covering(cx, row, at, until)
    return row, certificate


def operational_vehicle(cx, code, expected_org, at, until, required):
    vehicle = find(cx, "vehicles", code)
    if not vehicle["enabled"] or vehicle["carrier"] != expected_org:
        deny("车辆不属于当前承运机构或已停用")
    if not set(required).issubset(json.loads(vehicle["capabilities"])) or not set(required).issubset(EQUIPMENT):
        clash("equipment_missing", "车辆已登记装备未覆盖申请要求")
    certificate = current_certificate(cx, "vehicle", code, at, until=until)
    if certificate is None:
        clash("vehicle_unqualified", "车辆资格未覆盖转运区间")
    return vehicle, certificate


def set_enabled(cx, now, kind, code, enabled):
    boolean(enabled, "启用状态")
    tables = {"employer": ("employers", "active"), "worker": ("workers", "enabled"),
              "vehicle": ("vehicles", "enabled")}
    if kind not in tables:
        reject("status_type", "状态对象不支持")
    table, column = tables[kind]
    row = find(cx, table, identifier(code))
    if bool(row[column]) == enabled:
        return {"changed": False, "code": code, "enabled": enabled}
    if kind != "employer":
        owner = row["employer"] if kind == "worker" else row["carrier"]
        if enabled:
            employer(cx, owner)
        cx.execute(f"UPDATE {table} SET {column}=?,epoch=epoch+1 WHERE code=?", (int(enabled), code))
    else:
        owner = code
        cx.execute(f"UPDATE {table} SET {column}=? WHERE code=?", (int(enabled), code))
        if not enabled:
            cx.execute("UPDATE workers SET epoch=epoch+1 WHERE employer=?", (code,))
            cx.execute("UPDATE vehicles SET epoch=epoch+1 WHERE carrier=?", (code,))
    ledger.append(cx, now, "roster_status", "registry", code, audience=(owner,),
                  facts={"kind": kind, "enabled": enabled})
    return {"changed": True, "code": code, "enabled": enabled}


def withdraw_certificate(cx, now, kind, code):
    table, key, subject_table, org_key = certificate_table(kind)
    row = find(cx, table, identifier(code, "资格编号"))
    holder = find(cx, subject_table, row[key])
    if row["revoked"] is None:
        cx.execute(f"UPDATE {table} SET revoked=? WHERE code=?", (now, code))
        ledger.append(cx, now, "certificate_withdrawn", "registry", code, audience=(holder[org_key],),
                      facts={"kind": kind})
    return {"changed": row["revoked"] is None, "certificate": code, "holder": holder["code"]}
