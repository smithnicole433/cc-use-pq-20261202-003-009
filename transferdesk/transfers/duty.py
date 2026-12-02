"""多岗位值班与换班接力：同一实名主体管理多个经机构认可的岗位。

接力是可重复的值班交接流程：

1. 承运机构调度员用 ``relay-crew`` 发起某个乘务岗位（司机/随车照护员）的换班，
   指定经本机构认可、当前有资格且在当班区间内的接替岗位和新派遣代次；
2. 交出人与接管人分别用自己的当班设备证明调用 ``relay-confirm`` 核验；
3. 双方核验齐备后，旧派遣代次的岗位承诺关闭，新派遣代次生效，未完成的旧交接
   一律作废并须在新代次上重新发起；已经冻结的照护责任和回执主体保持不变。
"""

from ..contract import clash, deny, identifier, integer, missing, obj, selection, text
from ..credentials import registry
from ..evidence import ledger
from . import dispatch, orders

SEATS = ("driver", "escort")
RELAY_STATES = ("open", "completed", "void")
RELAY_REASONS = {"shift_change", "duty_ended", "crew_unavailable", "schedule_conflict", "other"}


def load_relay(cx, code):
    result = cx.execute("SELECT * FROM relays WHERE code=?", (identifier(code, "接力编号"),)).fetchone()
    if result is None:
        missing()
    return result


def relay_view(row):
    return {
        "relay": row["code"], "trip": row["trip"], "plan": row["plan"], "new_plan": row["new_plan"],
        "seat": row["seat"], "state": row["state"],
        "from_worker": row["from_worker"], "from_person": row["from_person"],
        "to_worker": row["to_worker"], "to_person": row["to_person"],
        "initiated_by": row["initiated_by"], "initiated_at": row["initiated_at"],
        "from_confirmed_at": row["from_confirmed_at"], "to_confirmed_at": row["to_confirmed_at"],
        "completed_at": row["completed_at"], "reason": row["reason"],
        "from_confirmed": row["from_confirmed_at"] is not None,
        "to_confirmed": row["to_confirmed_at"] is not None,
    }


def _first_field(data, keys, default=None):
    for key in keys:
        if key in data and data[key] is not None:
            return data[key]
    return default


def _relay_code_default(trip_code, seat):
    candidate = f"relay-{trip_code}-{seat}"
    if len(candidate) <= 64:
        return candidate
    import hashlib
    return "relay-" + hashlib.sha1(candidate.encode("utf-8")).hexdigest()[:16]


def open_relay(cx, now, identity, data):
    obj(data, required=("trip", "version"),
        optional=("plan", "current_plan", "old_plan", "relay", "code", "relay_code",
                  "seat", "role", "to_worker", "to", "successor", "new_worker",
                  "replacement", "new_escort", "new_driver", "escort", "driver",
                  "new_plan", "plan_code", "reason"))
    trip = orders.fetch(cx, data["trip"])
    dispatch.assigned_dispatcher(identity, trip)
    orders.has_version(trip, data["version"])
    if trip["stage"] not in {"assigned", "ready", "in_care"}:
        clash("stage_locked", "当前阶段没有可接力的在途派遣")
    current = dispatch.current_plan(cx, trip)
    # ``plan`` 在 acknowledge/release 中表示当前派遣，在 assign/refresh 中表示新代次；
    # 这里两种形态都接受：与当前一致则为旧代次引用，否则视为新派遣编号。
    body_plan = data.get("plan")
    for key in ("current_plan", "old_plan"):
        if data.get(key) is not None and identifier(data[key], "当前派遣编号") != current["code"]:
            clash("plan_changed", "只能对当前派遣发起接力")
    if body_plan is not None:
        body_plan = identifier(body_plan, "派遣编号")
        if body_plan not in (current["code"],) and data.get("new_plan") is None and data.get("plan_code") is None:
            new_plan_explicit = body_plan
        else:
            new_plan_explicit = None
        if body_plan == current["code"]:
            pass
    else:
        new_plan_explicit = None
    seat = selection(data.get("seat", data.get("role")), SEATS, "接力岗位")
    from_code = current[seat]
    successor_value = next((data[key] for key in (
        "to_worker", "to", "successor", "new_worker", "replacement", f"new_{seat}", seat,
    ) if data.get(key) is not None), None)
    if successor_value is None:
        reject("invalid_fields", "须指定接管的接替岗位")
    to_code = identifier(successor_value, "接替岗位编号")
    if to_code == from_code:
        clash("relay_same_post", "接替岗位不能与原岗位相同")
    from_row = registry.worker_at(cx, from_code, now)
    stop = max(now + 1, trip["window_end"])
    to_row, to_cert = registry.operational_worker(cx, to_code, seat, now, stop)
    if to_row["employer"] != trip["carrier"]:
        deny("接替人员须属于当前承运机构")
    if to_row["person"] == from_row["person"]:
        deny("接力的交出人与接管人必须是不同的实名主体")
    # 新代次上另一个乘务岗位保持不变：接替者也不得与留任者是同一自然人，
    # 否则同一派遣的司机与随车照护两个岗位仍由同一主体占据。
    other_seat = "escort" if seat == "driver" else "driver"
    retained_row = registry.worker_at(cx, current[other_seat], now)
    if retained_row is not None and to_row["person"] == retained_row["person"]:
        deny("同一实名主体不能同时占据同一派遣的两个乘务岗位")
    relay_code = identifier(
        _first_field(data, ("relay", "code", "relay_code"), _relay_code_default(trip["code"], seat)),
        "接力编号",
    )
    if cx.execute("SELECT 1 FROM relays WHERE code=?", (relay_code,)).fetchone():
        clash("relay_exists", "接力编号已使用")
    pending = cx.execute(
        "SELECT code FROM relays WHERE trip=? AND seat=? AND state='open'",
        (trip["code"], seat),
    ).fetchone()
    if pending is not None:
        clash("relay_in_progress", "该岗位已有待实际交接人核验的接力")
    new_plan_value = data.get("new_plan") or data.get("plan_code") or new_plan_explicit or \
        f"plan-relay-{relay_code}"
    new_plan_code = identifier(new_plan_value, "新派遣编号")
    if new_plan_code == current["code"]:
        clash("plan_changed", "接力需要新的派遣代次编号")
    if cx.execute("SELECT 1 FROM plans WHERE code=?", (new_plan_code,)).fetchone():
        clash("plan_exists", "新派遣编号已存在")
    reason_value = _first_field(data, ("reason",), "shift_change")
    reason = selection(reason_value, RELAY_REASONS, "接力原因") if reason_value else "shift_change"
    cx.execute(
        """INSERT INTO relays(code,trip,plan,new_plan,seat,from_worker,from_person,to_worker,to_person,
                              initiated_by,initiated_at,state,reason,created_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,'open',?,?)""",
        (relay_code, trip["code"], current["code"], new_plan_code, seat, from_code, from_row["person"],
         to_code, to_row["person"], identity.worker, now, reason, now),
    )
    ledger.append(cx, now, "relay_opened", identity.worker, relay_code, trip=trip["code"],
                  audience=orders.participant_orgs(trip),
                  facts={"seat": seat, "from_worker": from_code, "from_person": from_row["person"],
                         "to_worker": to_code, "to_person": to_row["person"],
                         "new_plan": new_plan_code, "version": trip["version"]})
    return relay_view(load_relay(cx, relay_code))


def _attest_side(identity, relay):
    """按本次命令声明的当班岗位确定核验方；岗位编号优先，主体兜底。"""
    if identity.worker == relay["from_worker"]:
        return "from"
    if identity.worker == relay["to_worker"]:
        return "to"
    if identity.person and identity.person == relay["from_person"]:
        return "from"
    if identity.person and identity.person == relay["to_person"]:
        return "to"
    deny("只有接力的实际交出人或接管人可以核验本次接力")


def _seat_still_ready(cx, now, worker_code, seat):
    row = registry.worker_at(cx, worker_code, now)
    if not registry.active_worker(row) or row["role"] != seat:
        deny("核验所用岗位与接力岗位不符")
    if registry.current_certificate(cx, "worker", worker_code, now) is None:
        clash("worker_unqualified", "该岗位当前没有有效资格")
    registry.require_duty_live(cx, now, worker_code)
    return row


def attest_relay(cx, now, identity, data):
    obj(data, required=("relay",), optional=("code",))
    relay = load_relay(cx, data["relay"] if "relay" in data else data["code"])
    if relay["state"] == "completed":
        return relay_view(relay)
    if relay["state"] == "void":
        clash("relay_ended", "本次接力已作废")
    side = _attest_side(identity, relay)
    worker_code = relay[f"{side}_worker"]
    _seat_still_ready(cx, now, worker_code, relay["seat"])
    column = f"{side}_confirmed_at"
    if relay[column] is None:
        cx.execute(f"UPDATE relays SET {column}=? WHERE code=?", (now, relay["code"]))
        ledger.append(cx, now, "relay_attested", identity.worker, relay["code"],
                      trip=relay["trip"], audience=orders.participant_orgs(
                          orders.fetch(cx, relay["trip"])),
                      facts={"side": side, "seat": relay["seat"], "worker": worker_code,
                             "person": identity.person})
    relay = load_relay(cx, relay["code"])
    outcome = None
    if relay["from_confirmed_at"] is not None and relay["to_confirmed_at"] is not None:
        outcome = complete_relay(cx, now, relay, identity)
        relay = load_relay(cx, relay["code"])
    view = relay_view(relay)
    if outcome is not None:
        view.update({
            "current_plan": outcome["plan"], "stage": outcome["stage"],
            "version": outcome["version"], "suspended": outcome["suspended"],
        })
    return view


def _retained_seat_ready(cx, now, plan_row, seat):
    keep = "escort" if seat == "driver" else "driver"
    if not dispatch.credential_matches(cx, now, plan_row, keep):
        clash("plan_qualification_changed", "未变动乘务岗位的资格或登记代次已变化")
    registry.require_duty_live(cx, now, plan_row[keep])
    vehicle = registry.find(cx, "vehicles", plan_row["vehicle"])
    if not vehicle["enabled"] or vehicle["epoch"] != plan_row["vehicle_epoch"]:
        clash("vehicle_eligibility_changed", "派遣车辆状态已变化")
    if not registry.held_certificate(cx, "vehicle", plan_row["vehicle_certificate"],
                                     plan_row["vehicle"], now):
        clash("vehicle_eligibility_changed", "派遣车辆资格已变化")
    return keep


def complete_relay(cx, now, relay, attester):
    """双方核验齐备后原子切换派遣代次，并使旧岗位承诺与旧交接失效。"""
    trip = orders.fetch(cx, relay["trip"])
    if trip["current_plan"] != relay["plan"]:
        clash("plan_changed", "原派遣已被其他变更替换，接力不能完成")
    if trip["stage"] not in {"assigned", "ready", "in_care"}:
        clash("stage_locked", "转运阶段已不允许换班接力")
    current = dispatch.plan(cx, relay["plan"])
    seat = relay["seat"]
    keep = _retained_seat_ready(cx, now, current, seat)
    to_row = _seat_still_ready(cx, now, relay["to_worker"], seat)
    stop = max(now + 1, trip["window_end"])
    to_cert = registry.current_certificate(cx, "worker", relay["to_worker"], now, until=stop)
    if to_cert is None:
        clash("worker_unqualified", "接替岗位资格未覆盖剩余计划区间")

    def seat_values(role):
        if role == seat:
            return relay["to_worker"], to_cert["code"], to_row["epoch"]
        return current[role], current[f"{role}_certificate"], current[f"{role}_epoch"]

    driver, driver_cert, driver_epoch = seat_values("driver")
    escort, escort_cert, escort_epoch = seat_values("escort")
    cx.execute(
        """INSERT INTO plans(code,trip,dispatcher,driver,driver_certificate,driver_epoch,
                             escort,escort_certificate,escort_epoch,vehicle,vehicle_certificate,
                             vehicle_epoch,issued_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (relay["new_plan"], trip["code"], relay["initiated_by"],
         driver, driver_cert, driver_epoch, escort, escort_cert, escort_epoch,
         current["vehicle"], current["vehicle_certificate"], current["vehicle_epoch"], now),
    )
    cx.execute("UPDATE plans SET closed_at=?,close_reason='shift_relay' "
                "WHERE code=? AND closed_at IS NULL", (now, current["code"]))
    cx.execute("UPDATE ceremonies SET state='void',changed_at=?,reason='shift_relay' "
               "WHERE trip=? AND state='open'", (now, trip["code"]))
    cx.execute("UPDATE relays SET state='void' WHERE trip=? AND state='open' AND code<>?",
              (trip["code"], relay["code"]))
    in_care = trip["stage"] == "in_care"
    next_stage = "in_care" if in_care else "assigned"
    suspended = 1 if in_care else 0
    suspend_reason = "awaiting_crew" if in_care else None
    cx.execute(
        """UPDATE trips SET current_plan=?,stage=?,version=version+1,changed_at=?,
                              suspended=?,suspend_reason=? WHERE code=?""",
        (relay["new_plan"], next_stage, now, suspended, suspend_reason, trip["code"]),
    )
    cx.execute("UPDATE relays SET state='completed',completed_at=? WHERE code=?",
               (now, relay["code"]))
    ledger.append(cx, now, "relay_completed", attester.worker, relay["code"], trip=trip["code"],
                  audience=orders.participant_orgs(trip),
                  facts={"seat": seat, "from_worker": relay["from_worker"],
                         "from_person": relay["from_person"], "to_worker": relay["to_worker"],
                         "to_person": relay["to_person"], "old_plan": current["code"],
                         "new_plan": relay["new_plan"], "version": trip["version"] + 1,
                         "care_owner_worker": trip["custody_worker"]})
    return {"trip": trip["code"], "relay": relay["code"], "state": "completed",
            "plan": relay["new_plan"], "stage": next_stage, "version": trip["version"] + 1,
            "suspended": bool(suspended)}


def void_relay(cx, now, identity, data):
    obj(data, required=("relay", "version"), optional=("code", "reason"))
    relay = load_relay(cx, data["relay"] if "relay" in data else data["code"])
    trip = orders.fetch(cx, relay["trip"])
    dispatch.assigned_dispatcher(identity, trip)
    orders.has_version(trip, data["version"])
    if relay["state"] == "completed":
        clash("relay_ended", "接力已完成，不能作废")
    if relay["state"] == "void":
        return relay_view(relay)
    reason = text(data.get("reason", "relay_aborted"), "作废原因", limit=120)
    cx.execute("UPDATE relays SET state='void',completed_at=?,reason=? WHERE code=?",
               (now, reason, relay["code"]))
    ledger.append(cx, now, "relay_voided", identity.worker, relay["code"], trip=trip["code"],
                  audience=orders.participant_orgs(trip), facts={"reason": reason})
    return relay_view(load_relay(cx, relay["code"]))


def list_relays(cx, now, identity, data):
    obj(data, optional=("trip", "after", "limit"))
    limit = integer(data.get("limit", 30), "页长", low=1, high=80)
    after = identifier(data["after"], "游标") if "after" in data else ""
    person = identity.person or identity.worker
    visibility = [
        "(r.initiated_by=? OR r.from_worker=? OR r.to_worker=? "
        "OR r.from_person=? OR r.to_person=?)",
    ]
    args = [identity.worker, identity.worker, identity.worker, person, person]
    if identity.role == "auditor":
        visibility.append("r.trip IN (SELECT code FROM trips WHERE sender=? OR carrier=? OR destination=?)")
        args.extend([identity.employer, identity.employer, identity.employer])
    elif identity.role == "dispatcher":
        visibility.append("r.trip IN (SELECT code FROM trips WHERE carrier=?)")
        args.append(identity.employer)
    elif identity.role == "planner":
        visibility.append("r.trip IN (SELECT code FROM trips WHERE sender=?)")
        args.append(identity.employer)
    if "trip" in data:
        trip = orders.fetch(cx, data["trip"])
        visibility.append("r.trip=?")
        args.append(trip["code"])
    rows = cx.execute(
        f"""SELECT r.* FROM relays r WHERE ({' OR '.join(visibility)}) AND r.code>?
            ORDER BY r.code LIMIT ?""",
        (*args, after, limit + 1),
    ).fetchall()
    items = [relay_view(row) for row in rows[:limit]]
    return {"items": items, "next_after": items[-1]["relay"] if len(rows) > limit else None}
