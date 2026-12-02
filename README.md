# 非急救转运身份交接台

出发机构登记转运区间、目的地、指定接收人和一次行程使用的患者代号。承运方安排具备资格的司机、随车照护人员和车辆。乘务人员须分别用自己的设备凭据确认，病区和随车人员共同完成起运签认，随车人员和指定接收人共同完成到达签认。每次接收都将当前责任、实际签认人、所用资格和办理版本写入冻结回执。系统处理合成的非急救转运和身份交接，不判断医疗需求，也不发送急救调度指令。

同一个自然人可以在多家机构、同一机构的多个岗位上被分别认可（例如医院病区交接岗与接收区接收人岗、医院病区岗与承运机构随车照护岗）。系统以实名主体 `persons` 统管这些岗位 `workers`，每个岗位有各自的半开当班区间 `duties`；操作者每次命令显式选择本次有效的岗位身份，资格、当班权限和设备证明在发起与确认交接时双重核对。换班可经“机构发起 + 交出人/接管人分别核验”的接力流程合法续办，旧岗位承诺同步失效，而已经冻结的照护事实与在途责任不随排班自动转移。只登记单岗位、不设当班区间的旧名册行为完全不变。

## 运行与操作

需要 Python 3.11 及其 SQLite 3.35 以上版本，无第三方依赖。从项目目录运行：

```sh
python3 -m unittest discover -s tests -v
python3 -m compileall -q transferdesk tests
python3 -m transferdesk demo
python3 -m transferdesk initialize
python3 -m transferdesk create-master
python3 -m transferdesk serve
```

演示启动回环服务，登记合成机构、人员与车辆，完成起运签认、在途资格暂停及复核，再在指定照护点确认到达。临时目录随演示结束清理。日常实例默认定位本机回环端口 8061。`--db` 和 `--master` 可为不同实例选择独立路径。服务信任本机管理员、系统时钟与文件权限，设备凭据只交付登记的设备持有人。

登记员使用 `import-roster` 导入权限为 `0600` 的 UTF-8 JSON。顶层是对象，可含下列表中的数组。每个数组最多 100 项，按名册依赖顺序处理（实名主体先于岗位，岗位先于资格与当班区间），一项失败则整批回滚。

| 数组 | 每项字段 |
| --- | --- |
| `persons` | `code`、`display`（同一自然人的实名主体；`people`、`subjects` 为别名） |
| `employers` | `code`、`label`、`kind`、`region` |
| `workers` | `code`、`employer`、`display`、`role`；可选 `person`（所属实名主体编号，缺省取 `code`，旧单岗位名册因此自动成为独立主体），以及内联当班区间 `duty_start`/`duty_finish`（或 `start`/`finish`，`duty` 可给区间编号） |
| `vehicles` | `code`、`carrier`、`label`、`capabilities` |
| `worker_certificates` | `code`、`worker`、`start`、`finish` |
| `vehicle_certificates` | `code`、`vehicle`、`start`、`finish` |
| `duties` | `code`、`worker`（也接受 `position`/`post`）、`start`、`finish`；`shifts`、`schedules` 为别名 |

机构类型包括出发医院等服务机构 `facility`、承运机构 `carrier` 和家庭照护点 `household`。医院岗位有预约人 `planner`、病区交接人 `ward`、接收人 `receiver` 和审计员 `auditor`。承运机构可登记调度员 `dispatcher`、司机 `driver`、随车照护员 `escort` 和审计员。家庭照护点只登记接收人。车辆装备支持 `wheelchair`、`stretcher`、`lift`。

时间都是 UTC Unix 秒，以半开区间计算。预约窗口最长 12 小时，最晚可安排在当前时间之后 14 天。窗口重叠的转运不可占用同一位司机、随车照护员或车辆；同一实名主体即使以不同 `workers` 岗位编号登记，也按主体判定重叠与同岗竞争。已经承接但尚未交付的转运继续占用资源，哪怕原计划窗口已过。人员和车辆资格须覆盖派遣时核定的剩余计划区间；岗位当班区间在派遣/预约时同样须覆盖该区间，命令当下与交接发起、确认时也都需要有效。重新签认时会以当时登记的资格和照护事实为准。

`workers` 的每一行是一个经某机构认可的**岗位**；同一 `person` 下可以有多行，可跨机构、跨角色（医院病区岗与接收区岗、医院病区岗与承运随车岗等）。`duties` 是岗位的半开当班区间：同一岗位的区间不得重叠，同一主体不同岗位的区间允许重叠。**从未登记 `duties` 的岗位视为长期当班**，所以原有只登记单岗位的机构继续使用现有操作，全部旧测试与演示不受影响。变更某条当班区间、关闭区间或停用某个岗位，只影响该岗位自身及其设备代次，不会删除同一主体的其他岗位、资格或设备。

## 设备与终端

登记员使用 `issue-badge` 为指定人员签发有到期时间的独占设备文件，命令只显示保存的位置。服务将设备与人员和登记代次关联，数据库中只保存关联元数据。停用人员、停用机构或登记设备退出会使旧凭据无效。主密钥单独保存，机构编号、患者代号和设备密钥不写入服务访问日志。

设备操作可用 `python3 -m transferdesk.client --help` 查看。终端的 `submit` 从文件或标准输入读取一项操作的 JSON。加上 `--badge` 指定经办人自己的凭据；`work` 列出本人可见转运，`pending` 列出本人参与的待签认交接。命令结果以 UTF-8 JSON 返回。

在网络暂时不可用时，`python3 -m transferdesk.terminal_queue --help` 中的 `prepare` 只在独占本机文件内暂存请求。恢复连接后由操作者运行 `send`，这时才取得服务挑战并签认。应用成功或明确业务拒绝后可通过 `status` 查看返回，连接或认证暂时失败会保留待发状态。重试原内容应沿用其请求编号。

## 回环 API

客户端先把 `badge`、`request`、`action` 和 `body` 作为 JSON 发送到 POST `/v1/challenges`。验证服务下发的操作、期限和正文摘要后，客户端针对一次性挑战和本次操作计算设备证明。它将同一请求加上 `challenge` 和 `response` 后发送到 POST `/v1/commands`。成功响应位于 `data`，拒绝位于带稳定代码的 `error`。命令用有效的新设备挑战重试，已成功的写操作按同一人员、请求编号和正文返回原结果。

| 操作 | 正文与条件 |
| --- | --- |
| `request-trip` | `code`、`destination`、`receiver`、`patient_alias`、`carrier`、`window_start`、`window_end`、`equipment` |
| `amend-trip` | 起运前提交 `trip`、`version`、`carrier`、`receiver`、`window_start`、`window_end` 和 `equipment` |
| `cancel-trip` | 本机构的预约人用 `trip`、`version` 和 `reason` 取消尚未起运的转运 |
| `assign-crew` | `trip`、`version`、新 `plan`、`driver`、`escort`、`vehicle` |
| `release-crew` | 调度员用 `trip`、`version`、`plan` 和撤回原因，释放起运前派遣。原因可选 `crew_unavailable`、`vehicle_not_present`、`schedule_conflict` |
| `acknowledge` | 两名乘务人员分别提交 `trip` 和 `plan` |
| `refresh-crew` | 在途中由调度员用 `trip`、`version` 和新 `plan` 重新核对同一组资源，之后再次确认两位乘务人员 |
| `relay-crew` | 调度员发起乘务岗位换班接力：`trip`、`version`、`seat`（`driver`/`escort`）、`to_worker`（接替岗位）、`relay`（接力编号）、`new_plan`（新派遣代次），可选 `plan`（当前派遣，缺省取当前代次）与 `reason`。别名 `open-relay`、`shift-relay` |
| `relay-confirm` | 交出人或接管人分别用自己的当班设备提交 `relay` 核验；双方齐备后原子切换派遣代次。别名 `confirm-relay` |
| `void-relay` | 调度员用 `relay`、`version` 作废未完成的接力。别名 `cancel-relay` |
| `list-relays` | 按 `trip`（可选）、`after`、`limit` 查询本人参与或本机构有权查看的接力记录。别名 `relay-list`、`relay-history` |
| `open-custody` | `trip`、`version`、新 `ceremony`、`kind` 和 `patient_alias` |
| `confirm-custody` | 指定经办人提交 `ceremony` 和同一 `patient_alias` |
| `abort-custody` | 发起人员使用 `ceremony` 取消自己未完成的签认 |
| `review-trip` | 调度员或预约人用 `trip`、`version` 复核预约风险或在途资格 |
| `view-trip`、`list-trips` | 按 `trip` 查阅，或用可选的 `after`、`limit`、`stage` 查询 |
| `list-receipts` | `trip` 必填，可按回执序号 `after` 和 `limit` 查询 |
| `pending-stamps`、`view-audit` | 可选 `after` 和 `limit`，审计记录限定本方机构 |

除名册导入外，任何命令的正文都可以带可选的 `position`（别名 `post`、`position_code`、`identity`）显式声明本次命令有效的岗位：值为岗位编号，或该实名主体名下唯一的岗位角色（如 `"escort"`）。省略时以设备凭据绑定的登记岗位为准（旧行为）。所选岗位必须与设备持有人属于同一实名主体，挑战会把所选岗位及其资格写入一次性挑战摘要，正文摘要又锁定该选择，因此挑战与证明不能在不同当班身份间挪用。

交接种类包括起运 `pickup` 和到达 `arrival`。病区只能把起运签认发给现任随车照护员。到达签认由现任随车照护员发给预先指定的接收人。两个阶段都要核对患者代号；系统仅在最相关环节向有权交接的人显示代号。签认发起后仍要在接收时重新核验原发起人的设备与资格，并再次核对双方当班权限。接收一经确认，责任、版本、回执和事件统一提交。

### 多岗位、当班身份与换班接力

- **同一实名主体，多个授权岗位**：`persons` 是自然人主体，`workers` 是该主体在某机构、某角色下的岗位。名册把同一人登记成多个岗位编号不会再被当成多个人；设备仍按登记的岗位/设备签发，同一主体也可用一台设备配合 `position` 选择其名下岗位办理。
- **当班区间**：`duties` 或岗位内联区间定义每个岗位的有效当班时间。派遣与预约核对区间覆盖计划段；`acknowledge`、`open-custody`、`confirm-custody`、接力核验在当下核对 `duty_not_active`。无 `duties` 的旧岗位不做当班限制。
- **禁止同一自然人双边签认/占双岗**：起运/到达发起时与确认时都比对实名主体；即使双方使用不同岗位、不同设备或不同终端，同一 `person` 也会收到 `forbidden`。同一派遣的司机与随车照护员若属于同一主体（即使是两个岗位编号），`assign-crew` 拒绝。
- **换班接力流程**（`transferdesk/transfers/duty.py`，可复用）：调度员 `relay-crew` 发起并完成机构核验 → 交出人 `relay-confirm` 证明交出 → 接管人 `relay-confirm` 证明接管；两次核验齐备的同一事务内：新建 `new_plan` 派遣代次（未变动的乘务岗位与车辆沿用并复核）、旧 `plan` 以 `shift_relay` 关闭、该转运未完成的交接作废、在途代次标记 `awaiting_crew`，随后两位乘务在新代次分别 `acknowledge` 即可继续。竞争确认沿用既有单行状态与事务串行化保证，恰有一次成功。
- **在途责任不自动转移**：起运确认后冻结的 `custody_receipts` 记录原随车员主体与岗位，`trips.custody_worker` 保持为已承担照护的人；接力只更换当前派遣代次上的当班岗位，绝不改写旧回执或自动移交照护责任。新当班者完成到达交接后，新回执记录其 `first_person`/`first_role`/`first_display`，接收人凭冻结回执即可知道“哪位员工以什么岗位身份完成交接”，无需查询当前排班。
- **冻结回执字段**：每份回执额外保存 `first_person`、`first_role`、`first_display` 与 `second_*`；交接记录 `ceremonies` 同步冻结双方主体、角色与显示名。`inspect` 会校验这些冻结字段与岗位登记一致，并校验接力的双方核验、新代次、旧承诺关闭与主体互异。
- **验证流程**：`tests/test_multi_position.py` 用一个含病区/随车/司机/接收区四个岗位的合成主体 `lin-multi` 与接班员 `relay-escort`、外院病区员 `other-ward` 等经办人员，覆盖重叠岗位、跨身份凭据拒绝、同主体双边与双岗禁止、换班中并发确认、接力后合法到达办理、排班变更不影响其他岗位设备，以及旧单岗位名册兼容。

## 暂缓与对账

登记员用 `status`、`withdraw-cert` 和 `retire-badge` 停止对象的资格。起运前受影响的资源可释放并重新派遣。在途资格变动只暂缓进一步签认，当前责任和独占资源继续归原承运方。重新启用后由调度员重新核对原人员与车辆及目的地资格，乘务人员分别确认新派遣代次。先前的照护事实仍然存在。

`roster-report`、`qualification-history` 和 `review-active` 均接收独占 JSON 文件，分页上限为 80。名册报告需要 `employer` 和 `type`（`worker` 或 `vehicle`），可传 `at` 和标识游标 `after`。资格历史需要 `type` 和 `code`。派遣复核可按 `after` 继续处理下一页。时钟导致的资格过期即使尚未复核也会阻止新的窗口签认。`inspect` 在本机检查冻结回执、当前照护事实、内部引用和审计链。
