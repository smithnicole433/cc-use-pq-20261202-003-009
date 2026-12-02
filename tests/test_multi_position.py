"""第 009 题：同一实名主体的多岗位、按行程阶段选择当班身份与换班接力。

合成主体 ``lin-multi`` 同时持有：
- demo-facility 的病区交接岗 ``lin-ward``（白班）；
- demo-carrier 的随车照护岗 ``lin-escort``（与病区区间重叠）；
- demo-carrier 的司机岗 ``lin-driver``；
- demo-facility 接收区接收人岗 ``lin-receiver``（晚班接收区）。

另两名经办人员为接班随车照护员 ``relay-escort`` 与另一医院病区员 ``other-ward``，
配合基础名册中的 ward-assister、carrier-desk、carrier-driver、home-receiver 走完全程。
"""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from transferdesk.contract import Fault
from support import EPOCH, PATIENT, TRIP, Scenario

LIN = "lin-multi"
LIN_WARD = "lin-ward"
LIN_ESCORT = "lin-escort"
LIN_DRIVER = "lin-driver"
LIN_RECEIVER = "lin-receiver"
RELAY_PERSON = "relay-person"
RELAY_ESCORT = "relay-escort"
OTHER_PLANNER = "other-planner"
OTHER_WARD = "other-ward"


class MultiPositionFlow(Scenario):
    def setUp(self):
        super().setUp()
        manifest = {
            "persons": [
                {"code": LIN, "display": "林多岗"},
                {"code": RELAY_PERSON, "display": "周接班"},
            ],
            "workers": [
                {"code": LIN_WARD, "person": LIN, "employer": "demo-facility",
                 "role": "ward", "display": "林多岗·病区"},
                {"code": LIN_ESCORT, "person": LIN, "employer": "demo-carrier",
                 "role": "escort", "display": "林多岗·随车"},
                {"code": LIN_DRIVER, "person": LIN, "employer": "demo-carrier",
                 "role": "driver", "display": "林多岗·司机"},
                {"code": LIN_RECEIVER, "person": LIN, "employer": "demo-facility",
                 "role": "receiver", "display": "林多岗·接收区"},
                {"code": RELAY_ESCORT, "person": RELAY_PERSON, "employer": "demo-carrier",
                 "role": "escort", "display": "周接班·随车"},
                {"code": OTHER_PLANNER, "employer": "other-facility",
                 "role": "planner", "display": "外院预约人"},
                {"code": OTHER_WARD, "employer": "other-facility",
                 "role": "ward", "display": "外院病区员"},
            ],
            "worker_certificates": [
                {"code": "cert-" + code, "worker": code, "start": EPOCH - 3600,
                 "finish": EPOCH + 60_000}
                for code in (LIN_WARD, LIN_ESCORT, LIN_DRIVER, LIN_RECEIVER,
                             RELAY_ESCORT, OTHER_PLANNER, OTHER_WARD)
            ],
            "duties": [
                {"code": "duty-lin-ward", "worker": LIN_WARD,
                 "start": EPOCH - 3600, "finish": EPOCH + 60_000},
                {"code": "duty-lin-escort", "worker": LIN_ESCORT,
                 "start": EPOCH - 3600, "finish": EPOCH + 60_000},
                {"code": "duty-lin-driver", "worker": LIN_DRIVER,
                 "start": EPOCH - 3600, "finish": EPOCH + 60_000},
                {"code": "duty-lin-receiver", "worker": LIN_RECEIVER,
                 "start": EPOCH - 3600, "finish": EPOCH + 60_000},
                {"code": "duty-relay-escort", "worker": RELAY_ESCORT,
                 "start": EPOCH - 3600, "finish": EPOCH + 60_000},
                {"code": "duty-other-ward", "worker": OTHER_WARD,
                 "start": EPOCH - 3600, "finish": EPOCH + 60_000},
            ],
        }
        self.gateway.import_roster(manifest)
        self.lin_ward_badge = self.badge(LIN_WARD, "badge-lin-ward")
        self.lin_escort_badge = self.badge(LIN_ESCORT, "badge-lin-escort")
        self.lin_driver_badge = self.badge(LIN_DRIVER, "badge-lin-driver")
        self.lin_receiver_badge = self.badge(LIN_RECEIVER, "badge-lin-receiver")
        self.relay_escort_badge = self.badge(RELAY_ESCORT, "badge-relay-escort")
        self.other_ward_badge = self.badge(OTHER_WARD, "badge-other-ward")

    def ready_with_lin_escort(self, trip=TRIP, plan="plan-lin", driver="carrier-driver"):
        created = self.new_trip(trip)
        self.act("carrier-desk", "assign-crew", {
            "trip": trip, "version": created["version"], "plan": plan,
            "driver": driver, "escort": LIN_ESCORT, "vehicle": "demo-van",
        })
        self.affirm("carrier-driver", trip, plan)
        return self.act(self.lin_escort_badge, "acknowledge", {"trip": trip, "plan": plan})

    # ------------------------------------------------------------------
    # 重叠岗位与显式选择
    # ------------------------------------------------------------------

    def test_one_subject_reports_all_positions_and_overlapping_duties(self):
        facility = self.gateway.roster_report(
            {"type": "worker", "employer": "demo-facility", "limit": 80})
        ward = next(item for item in facility["items"] if item["code"] == LIN_WARD)
        receiver = next(item for item in facility["items"] if item["code"] == LIN_RECEIVER)
        self.assertEqual(ward["person"], LIN)
        self.assertEqual(ward["duty"]["code"], "duty-lin-ward")
        self.assertEqual(receiver["person"], LIN)
        self.assertEqual(receiver["role"], "receiver")
        carrier = self.gateway.roster_report(
            {"type": "worker", "employer": "demo-carrier", "limit": 80})
        escort = next(item for item in carrier["items"] if item["code"] == LIN_ESCORT)
        driver = next(item for item in carrier["items"] if item["code"] == LIN_DRIVER)
        self.assertEqual(escort["person"], LIN)
        self.assertEqual(driver["person"], LIN)
        # 两个岗位的当班区间在同一时刻重叠，系统都视为有效。
        with self.database.transaction() as cx:
            self.assertIsNotNone(cx.execute(
                "SELECT 1 FROM duties WHERE worker=? AND start<=? AND finish>?",
                (LIN_WARD, self.clock(), self.clock())).fetchone())
            self.assertIsNotNone(cx.execute(
                "SELECT 1 FROM duties WHERE worker=? AND start<=? AND finish>?",
                (LIN_ESCORT, self.clock(), self.clock())).fetchone())
        self.assertTrue(self.gateway.inspect()["ok"])

    def test_each_command_must_select_a_position_and_credentials_cannot_cross_identity(self):
        ready = self.ready_with_lin_escort()
        self.assertEqual(ready["stage"], "ready")
        # 用病区岗位设备直接履行随车岗：岗位不符，拒绝。
        self.fault("forbidden", self.act, self.lin_ward_badge, "acknowledge",
                   {"trip": TRIP, "plan": "plan-lin"})
        # 同一台设备（病区岗凭据）显式选择同一主体名下的随车岗位：合法。
        chosen = self.act(self.lin_ward_badge, "acknowledge", {
            "trip": TRIP, "plan": "plan-lin", "position": LIN_ESCORT,
        })
        self.assertEqual(chosen["stage"], "ready")
        # 用角色名选择同一主体下唯一的 escort 岗位也成立（同一次到岗的幂等确认）。
        by_role = self.act(self.lin_escort_badge, "acknowledge", {
            "trip": TRIP, "plan": "plan-lin", "position": "escort",
        })
        self.assertEqual(by_role["valid_confirmations"], 2)
        # 选择其他实名主体的岗位：挑战阶段即拒绝，证明凭据不能跨主体挪用。
        foreign = self.envelope(self.lin_ward_badge, "acknowledge", {
            "trip": TRIP, "plan": "plan-lin", "position": "carrier-escort",
        })
        with self.assertRaises(Fault) as caught:
            self.gateway.request_challenge(foreign.preflight())
        self.assertEqual(caught.exception.code, "forbidden")
        # 选择不存在的岗位编号。
        missing = self.envelope(self.lin_ward_badge, "acknowledge", {
            "trip": TRIP, "plan": "plan-lin", "position": "no-such-post",
        })
        with self.assertRaises(Fault) as caught:
            self.gateway.request_challenge(missing.preflight())
        self.assertEqual(caught.exception.code, "position_unavailable")

    def test_same_natural_person_cannot_be_both_parties_or_occupy_two_crew_seats(self):
        ready = self.ready_with_lin_escort()
        # 林的病区岗发起起运，而当前随车照护员正是林的随车岗：同一自然人双边。
        self.fault("forbidden", self.open, self.lin_ward_badge, ready["version"],
                   "pickup", "self-deal-pickup")
        # 同一主体登记司机与随车两个岗位并占同一派遣：禁止。
        self.new_trip("double-seat")
        self.fault("forbidden", self.act, "carrier-desk", "assign-crew", {
            "trip": "double-seat", "version": 1, "plan": "plan-double",
            "driver": LIN_DRIVER, "escort": LIN_ESCORT, "vehicle": "demo-van",
        })
        # 接力换班同样不能让同一主体在新代次同时占据两个乘务岗位：
        # 主辆次当前随车是林的 lin-escort，若把司机接力给林的 lin-driver 即构成双岗。
        self.fault("forbidden", self.act, "carrier-desk", "relay-crew", {
            "trip": TRIP, "version": ready["version"], "plan": "plan-lin",
            "relay": "relay-driver-self", "seat": "driver", "to_worker": LIN_DRIVER,
            "new_plan": "plan-relay-driver-self",
        })
        # 合法对照：林的病区岗为另一辆次发起，由不同自然人的备用乘务组确认，
        # 并使用备用车辆，避免与主辆次的资源窗口竞争。
        self.new_trip("legal-pickup")
        self.assign("legal-pickup", "plan-legal", 1,
                    driver="backup-driver", escort="backup-escort", vehicle="alt-van")
        self.affirm("backup-driver", "legal-pickup", "plan-legal")
        legal = self.affirm("backup-escort", "legal-pickup", "plan-legal")
        opened = self.open(self.lin_ward_badge, legal["version"], "pickup", "lin-ward-pickup",
                           trip="legal-pickup")
        receipt = self.confirm("backup-escort", opened["ceremony"])
        self.assertEqual(receipt["first_worker"], LIN_WARD)
        self.assertEqual(receipt["first_person"], LIN)
        self.assertEqual(receipt["first_role"], "ward")
        self.assertEqual(receipt["second_worker"], "backup-escort")

    # ------------------------------------------------------------------
    # 换班接力与竞争确认
    # ------------------------------------------------------------------

    def test_shift_relay_verified_by_org_and_both_persons_freezes_facts(self):
        ready = self.ready_with_lin_escort()
        opened = self.open("ward-assister", ready["version"], "pickup", "q9-pickup")
        pickup = self.confirm(self.lin_escort_badge, opened["ceremony"], request="q9-pickup-ack")
        self.assertEqual(pickup["second_person"], LIN)
        self.assertEqual(pickup["second_role"], "escort")
        self.assertEqual(pickup["second_display"], "林多岗·随车")
        desk = self.inspect_trip("carrier-desk")
        self.assertEqual(desk["stage"], "in_care")
        # 已承担照护的人离班前后都仍是明确的在途责任主体。
        self.assertEqual(desk["custody_worker"], LIN_ESCORT)

        old_arrival = self.open(self.lin_escort_badge, pickup["new_version"], "arrival",
                                "q9-arrival-old")
        relay = self.act("carrier-desk", "relay-crew", {
            "trip": TRIP, "version": pickup["new_version"], "plan": "plan-lin",
            "relay": "q9-relay-escort", "seat": "escort", "to_worker": RELAY_ESCORT,
            "new_plan": "plan-q9-relay", "reason": "shift_change",
        })
        self.assertEqual(relay["state"], "open")
        self.assertEqual(relay["from_person"], LIN)
        self.assertEqual(relay["to_person"], RELAY_PERSON)
        # 调度机构核验之外，无关乘务不能替实际交接人核验。
        self.fault("forbidden", self.act, "carrier-driver", "relay-confirm",
                   {"relay": "q9-relay-escort"})
        attested_from = self.act(self.lin_escort_badge, "relay-confirm",
                                 {"relay": "q9-relay-escort"})
        self.assertTrue(attested_from["from_confirmed"])
        self.assertEqual(attested_from["state"], "open")
        completed = self.act(self.relay_escort_badge, "relay-confirm",
                             {"relay": "q9-relay-escort"})
        self.assertEqual(completed["state"], "completed")
        self.assertEqual(completed["new_plan"], "plan-q9-relay")
        self.assertEqual(completed["current_plan"], "plan-q9-relay")
        self.assertTrue(completed["suspended"])
        # 旧岗位承诺与旧交接正确失效。
        self.fault("ceremony_ended", self.confirm, "home-receiver", old_arrival["ceremony"])
        self.fault("forbidden", self.act, self.lin_escort_badge, "acknowledge",
                   {"trip": TRIP, "plan": "plan-q9-relay"})
        # 新代次上未变动的司机与新随车员分别确认。
        driver_ack = self.affirm("carrier-driver", TRIP, "plan-q9-relay")
        self.assertTrue(driver_ack["suspended"])
        new_ack = self.act(self.relay_escort_badge, "acknowledge",
                           {"trip": TRIP, "plan": "plan-q9-relay"})
        self.assertFalse(new_ack["suspended"])
        self.assertEqual(new_ack["stage"], "in_care")
        desk = self.inspect_trip("carrier-desk")
        self.assertEqual(desk["custody_worker"], LIN_ESCORT)
        self.assertEqual(desk["plan"]["code"], "plan-q9-relay")
        self.assertEqual(desk["plan"]["escort"], RELAY_ESCORT)
        self.assertEqual(desk["plan"]["crew"]["escort"]["person"], RELAY_PERSON)
        # 合法的后续到达办理：新当班者发起，指定接收人确认。
        arrival_open = self.act(self.relay_escort_badge, "open-custody", {
            "trip": TRIP, "version": new_ack["version"], "ceremony": "q9-arrival-new",
            "kind": "arrival", "patient_alias": PATIENT,
        })
        final = self.confirm("home-receiver", arrival_open["ceremony"],
                             request="q9-arrival-ack")
        self.assertEqual(final["stage"], "arrival")
        self.assertEqual(final["first_worker"], RELAY_ESCORT)
        self.assertEqual(final["first_person"], RELAY_PERSON)
        self.assertEqual(final["first_role"], "escort")
        self.assertEqual(final["first_display"], "周接班·随车")
        # 同一请求编号重试返回同一份冻结回执。
        self.assertEqual(self.confirm("home-receiver", arrival_open["ceremony"],
                                      request="q9-arrival-ack"), final)
        # 后续接收人通过回执知道是哪位员工以什么岗位完成交接。
        receiver_items = self.finder("home-receiver")
        self.assertEqual([item["seq"] for item in receiver_items], [final["seq"]])
        self.assertEqual(receiver_items[0]["first_role"], "escort")
        self.assertEqual(receiver_items[0]["first_person"], RELAY_PERSON)
        # 审计侧两份冻结回执分别保留当时的角色与主体，无须查询当前排班。
        audit_items = self.finder("facility-auditor")
        self.assertEqual(
            [(item["stage"], item["first_worker"], item["second_worker"]) for item in audit_items],
            [("pickup", "ward-assister", LIN_ESCORT),
             ("arrival", RELAY_ESCORT, "home-receiver")],
        )
        self.assertEqual(audit_items[0]["second_person"], LIN)
        self.assertEqual(audit_items[0]["second_role"], "escort")
        self.assertEqual(audit_items[1]["first_person"], RELAY_PERSON)
        relays = self.act("carrier-desk", "list-relays", {"trip": TRIP})
        self.assertEqual(relays["items"][0]["state"], "completed")
        self.assertEqual(relays["items"][0]["from_worker"], LIN_ESCORT)
        self.assertEqual(relays["items"][0]["to_worker"], RELAY_ESCORT)
        self.assertTrue(self.gateway.inspect()["ok"])

    def test_competing_confirmations_after_shift_change_have_one_winner(self):
        ready = self.ready_with_lin_escort("race-trip", "plan-race-lin")
        opened = self.open("ward-assister", ready["version"], "pickup", "race-pickup",
                          trip="race-trip")
        self.confirm(self.lin_escort_badge, opened["ceremony"], request="race-pickup-ack")
        relay = self.act("carrier-desk", "relay-crew", {
            "trip": "race-trip", "version": self.inspect_trip("carrier-desk", "race-trip")["version"],
            "plan": "plan-race-lin", "relay": "race-relay", "seat": "escort",
            "to_worker": RELAY_ESCORT, "new_plan": "plan-race-relay",
        })
        self.assertEqual(relay["state"], "open")
        self.act(self.lin_escort_badge, "relay-confirm", {"relay": "race-relay"})
        completed = self.act(self.relay_escort_badge, "relay-confirm", {"relay": "race-relay"})
        self.assertEqual(completed["state"], "completed")
        self.affirm("carrier-driver", "race-trip", "plan-race-relay")
        again = self.act(self.relay_escort_badge, "acknowledge",
                         {"trip": "race-trip", "plan": "plan-race-relay"})
        self.assertFalse(again["suspended"])
        ceremony = self.act(self.relay_escort_badge, "open-custody", {
            "trip": "race-trip", "version": again["version"], "ceremony": "race-arrival",
            "kind": "arrival", "patient_alias": PATIENT,
        })
        wait = Barrier(2)

        def attempt(index):
            signed = self.signed("home-receiver", "confirm-custody", {
                "ceremony": ceremony["ceremony"], "patient_alias": PATIENT,
            }, f"race-arrival-claim-{index}")
            wait.wait(timeout=5)
            try:
                return self.gateway.command(signed)["seq"]
            except Fault as exc:
                return exc.code

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(attempt, (0, 1)))
        winning_seqs = [r for r in results if isinstance(r, int)]
        self.assertEqual(len(winning_seqs), 1)
        self.assertEqual(results.count("ceremony_ended"), 1)
        receipts = self.finder("facility-auditor", "race-trip")
        self.assertEqual(len(receipts), 2)
        arrival_receipts = [item for item in receipts if item["stage"] == "arrival"]
        self.assertEqual(len(arrival_receipts), 1)
        self.assertEqual(winning_seqs[0], arrival_receipts[0]["seq"])
        self.assertTrue(self.gateway.inspect()["ok"])

    # ------------------------------------------------------------------
    # 同一医院病区岗 + 接收区岗（开头场景）与排班变更影响范围
    # ------------------------------------------------------------------

    def test_mixed_race_old_pickup_confirmation_against_relay_completion(self):
        """换班瞬间：旧随车员确认起运与新随车员完成接力核验竞争，系统始终只承认一条链。"""
        trip = "mixed-race"
        ready = self.ready_with_lin_escort(trip, "plan-mixed")
        self.open("ward-assister", ready["version"], "pickup", "mixed-pickup", trip=trip)
        relay = self.act("carrier-desk", "relay-crew", {
            "trip": trip, "version": ready["version"], "plan": "plan-mixed",
            "relay": "mixed-relay", "seat": "escort", "to_worker": RELAY_ESCORT,
            "new_plan": "plan-mixed-relay",
        })
        self.assertEqual(relay["state"], "open")
        # 交出人核验先行；接管人核验留到竞争时刻完成接力。
        self.act(self.lin_escort_badge, "relay-confirm", {"relay": "mixed-relay"})
        signed_confirm = self.signed(self.lin_escort_badge, "confirm-custody", {
            "ceremony": "mixed-pickup", "patient_alias": PATIENT}, "mixed-old-confirm")
        signed_relay = self.signed(self.relay_escort_badge, "relay-confirm",
                                   {"relay": "mixed-relay"}, "mixed-to-attest")
        wait = Barrier(2)

        def run(signed):
            wait.wait(timeout=5)
            try:
                return "ok", self.gateway.command(signed)
            except Fault as exc:
                return "fault", exc.code

        with ThreadPoolExecutor(2) as pool:
            f_confirm = pool.submit(run, signed_confirm)
            f_relay = pool.submit(run, signed_relay)
            confirm_outcome = f_confirm.result()
            relay_outcome = f_relay.result()
        self.assertEqual(relay_outcome[0], "ok")
        self.assertEqual(relay_outcome[1]["state"], "completed")
        receipts = self.finder("facility-auditor", trip)
        if confirm_outcome[0] == "ok":
            # 旧确认先赢：起运回执属于林；接力在其后完成，旧交接事实保留。
            self.assertEqual(confirm_outcome[1]["second_worker"], LIN_ESCORT)
            self.assertEqual([r["stage"] for r in receipts], ["pickup"])
            self.assertEqual(self.inspect_trip("carrier-desk", trip)["custody_worker"], LIN_ESCORT)
            self.affirm("carrier-driver", trip, "plan-mixed-relay")
            again = self.act(self.relay_escort_badge, "acknowledge",
                              {"trip": trip, "plan": "plan-mixed-relay"})
            self.assertFalse(again["suspended"])
            arrival = self.act(self.relay_escort_badge, "open-custody", {
                "trip": trip, "version": again["version"], "ceremony": "mixed-arrival",
                "kind": "arrival", "patient_alias": PATIENT})
            self.confirm("home-receiver", arrival["ceremony"])
        else:
            # 接力先完成：旧交接作废，旧确认得到 ceremony_ended；新代次重新起运。
            self.assertEqual(confirm_outcome[1], "ceremony_ended")
            self.assertEqual(receipts, [])
            self.affirm("carrier-driver", trip, "plan-mixed-relay")
            ready_again = self.act(self.relay_escort_badge, "acknowledge",
                                    {"trip": trip, "plan": "plan-mixed-relay"})
            self.assertEqual(ready_again["stage"], "ready")
            pickup2 = self.open("ward-assister", ready_again["version"], "pickup",
                                "mixed-pickup-2", trip=trip)
            self.confirm(self.relay_escort_badge, pickup2["ceremony"])
            arrival = self.act(self.relay_escort_badge, "open-custody", {
                "trip": trip, "version": self.inspect_trip("carrier-desk", trip)["version"],
                "ceremony": "mixed-arrival", "kind": "arrival", "patient_alias": PATIENT})
            self.confirm("home-receiver", arrival["ceremony"])
        final_receipts = self.finder("facility-auditor", trip)
        self.assertEqual([r["stage"] for r in final_receipts], ["pickup", "arrival"])
        self.assertEqual(self.inspect_trip("carrier-desk", trip)["stage"], "delivered")
        self.assertTrue(self.gateway.inspect()["ok"])

    def test_same_hospital_ward_and_receiver_posts_complete_cross_org_trip(self):
        # 外院预约人为一段“外院 -> 演示医院接收区”的转运下单，接收人是林的接收区岗。
        planner_badge = self.badge(OTHER_PLANNER, "badge-other-planner")
        created = self.act(planner_badge, "request-trip", {
            "code": "hospital-round", "destination": "demo-facility", "receiver": LIN_RECEIVER,
            "patient_alias": "sampleb178", "carrier": "demo-carrier",
            "window_start": EPOCH, "window_end": EPOCH + 1200, "equipment": ["stretcher"],
        })
        self.assertEqual(created["stage"], "requested")
        self.act("carrier-desk", "assign-crew", {
            "trip": "hospital-round", "version": created["version"], "plan": "plan-round",
            "driver": "carrier-driver", "escort": "carrier-escort", "vehicle": "demo-van",
        })
        self.affirm("carrier-driver", "hospital-round", "plan-round")
        escort_ack = self.affirm("carrier-escort", "hospital-round", "plan-round")
        self.assertEqual(escort_ack["stage"], "ready")
        opened = self.act(self.other_ward_badge, "open-custody", {
            "trip": "hospital-round", "version": escort_ack["version"],
            "ceremony": "round-pickup", "kind": "pickup", "patient_alias": "sampleb178",
        })
        pickup = self.confirm("carrier-escort", opened["ceremony"], alias="sampleb178")
        self.assertEqual(pickup["to_employer"], "demo-carrier")
        arrival = self.act("carrier-escort", "open-custody", {
            "trip": "hospital-round", "version": pickup["new_version"],
            "ceremony": "round-arrival", "kind": "arrival", "patient_alias": "sampleb178",
        })
        final = self.act(self.lin_receiver_badge, "confirm-custody", {
            "ceremony": arrival["ceremony"], "patient_alias": "sampleb178",
        })
        self.assertEqual(final["to_employer"], "demo-facility")
        self.assertEqual(final["second_worker"], LIN_RECEIVER)
        self.assertEqual(final["second_person"], LIN)
        self.assertEqual(final["second_role"], "receiver")
        self.assertTrue(self.gateway.inspect()["ok"])

    def test_changing_one_duty_keeps_other_positions_and_devices(self):
        # 提前结束林的病区当班区间（排班变更）。
        closed = self.gateway.close_duty("duty-lin-ward", "schedule_change")
        self.assertTrue(closed["changed"])
        # 病区岗设备凭据本身仍可用于只读查询（排班变更没有废弃设备）。
        listing = self.act(self.lin_ward_badge, "list-trips", {})
        self.assertIn("items", listing)
        # 直接核对：以林病区岗发起交接会被当班权限拦截（先构造就绪转运）。
        ready = self.ready_with_lin_escort("duty-change-trip", "plan-duty-change")
        self.fault("duty_not_active", self.open, self.lin_ward_badge, ready["version"],
                   "pickup", "ward-off-duty", trip="duty-change-trip")
        # 同一主体不受影响的随车岗位、设备和当班区间仍可正常办理。
        still = self.act(self.lin_escort_badge, "list-trips", {})
        self.assertTrue(any(item["trip"] == "duty-change-trip" for item in still["items"]))
        report = self.gateway.roster_report(
            {"type": "worker", "employer": "demo-carrier", "limit": 80})
        escort = next(item for item in report["items"] if item["code"] == LIN_ESCORT)
        self.assertEqual(escort["duty"]["code"], "duty-lin-escort")
        # 关闭一个当班区间没有递增任何岗位代次，旧设备证明不被连带废弃。
        with self.database.transaction() as cx:
            epoch = cx.execute("SELECT epoch FROM workers WHERE code=?", (LIN_WARD,)).fetchone()[0]
            badge_epoch = cx.execute(
                "SELECT person_epoch FROM badges WHERE code='badge-lin-ward'").fetchone()[0]
        self.assertEqual((epoch, badge_epoch), (1, 1))

    def test_legacy_single_position_roster_without_person_or_duty_keeps_working(self):
        result = self.gateway.import_roster({"workers": [
            {"code": "legacy-ward-q9", "employer": "demo-facility", "role": "ward",
             "display": "旧名册单岗位员工"},
        ], "worker_certificates": [
            {"code": "cert-legacy-ward-q9", "worker": "legacy-ward-q9",
             "start": EPOCH - 3600, "finish": EPOCH + 60_000},
        ]})
        self.assertEqual(result["workers"], ["legacy-ward-q9"])
        report = self.gateway.roster_report(
            {"type": "worker", "employer": "demo-facility", "limit": 80})
        entry = next(item for item in report["items"] if item["code"] == "legacy-ward-q9")
        self.assertEqual(entry["person"], "legacy-ward-q9")
        self.assertEqual(entry["duty_records"], 0)
        badge = self.badge("legacy-ward-q9", "badge-legacy-q9")
        listing = self.act(badge, "list-trips", {})
        self.assertEqual(listing["items"], [])
        self.assertTrue(self.gateway.inspect()["ok"])
