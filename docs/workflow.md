# 业务操作路径

石湾旧物合作社从三个转运仓取货。客服接到自提请求时合并材质类别及车门适配候选，再核对寄售权限、装运人员和当日仓口余量。

| 接续来源 | 操作 | 可核验结果 |
|---|---|---|
| 上游登记 | `consignment-depot` | `{"vehicle_class": "van", "depot_name": "石湾仓"}` |
| depots | `consign-agreement` | `{"agreement_state": "listed", "venue": "石湾仓"}` |
| agreements | `furniture-lot` | `{"transfer_width": 58, "label": "oak desk"}` |
| depots | `pickup-slot` | `{"window_size": 240, "booking_kind": "staffed"}` |
| lots、calendar_slots | `lift-check` | `{"handling": "pair", "in_door": 1}` |

先执行 `python3 -m app demo`。示例会在临时数据库内重放当前结果、传入脏输入、撤回源记录、重新读取下游结果。`fixtures/desk.json` 可作为真实输入格式示例。


`reserve-furniture-collection` 携带 `handoff`、`day`、`buyer`、`vehicle_width_cm` 与所见 `lot_revision`。一次只能为一个取货人预留。`verify-furniture-permit` 按 `permit` 重验。发现禁止寄售时由管理员提交 `block-furniture-sale` 的 `lot` 和 `notice`。

整提以交接仓登记的 `gate_cm` 为上限：推荐名单与整提预约都只接受柜宽不超过仓门的批次，超宽柜的整提证一律验不过。

超宽柜可拆提。`reserve-split-collection` 携带 `buyer`、`day`、`vehicle_width_cm`、每只柜子的 `items`（`handoff`、`lot_revision`、拆后实测 `body_cm` 与 `door_cm`）以及仓内 `boxes`（每箱两扇门，恰好一只 `padded`）。柜身与门扇都不得宽过仓门和车门。系统把玻璃门分进软垫箱，其余门扇按箱号顺序装箱，返回每只柜子的取货证和每箱的门扇清单；同一取货人重发返回原结果。`inspect-collection-box` 按箱号读出每扇门属于哪只柜子、是 `packed`、`retained` 还是 `delivered`。`open-collection-box` 开箱并把列出的门扇留仓（已交出的门不能取回）。`release-split-collection` 在门口验货：柜子任何一扇门不在箱内，整套都不放行；证有效且门扇齐全时整批出库。回执丢失后重试返回同一张回执，不重复出库。
