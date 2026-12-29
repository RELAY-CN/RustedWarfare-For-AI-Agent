---
name: rw-player
description: 用 Rusted Warfare AI MCP 和视觉输入操作 PC 本地对局。用户要求玩铁锈战争、生存守波、遭遇战、查兵种克制、回退试打法或导出原版回放和视频时使用。
---

# 铁锈战争视觉玩家

使用已连接的 `rusted-warfare` MCP。只查兵种时直接调用 `rw_catalog`。操作已有对局先 `rw_observe`，需要保留进度时先 `rw_export`。新局从 `rw_maps` 复制准确 ID，调用 `rw_start`，按用户指定的难度和目标游玩。

## 侦察与选兵

1. 看 `rw_observe` 的 PNG、tick 和 `frame_id`。调用 `rw_units`，分别查 `scope="own"` 和 `scope="enemy"`，记录资金、指挥中心、采矿点、工厂和可见威胁。敌人消失时保留最后目击时间。
2. 用敌军实际 `type` 作 `against`。例如 `rw_catalog` 传 `{"query":"gunShip","against":"c_tank"}`，找到 `type` 精确为 `gunShip` 的行。可省略 `query` 寻找更多候选。每页用 `offset + units.length` 取下一页，到 `total` 停止。若有 `replaced_by`，再查替代类型。
3. 先看 `matchup.can_target` 和 `can_be_targeted`，再比较能攻击该目标的 `weapons` 的射程、最小射程、预热、间隔及弹药属性。原版 `gunShip` 可单向攻击 `c_tank`，遇到防空火力时先侦察射程。结合血量、护盾、装甲、地形和资源消耗选兵。预览样本的高度、潜水状态和速度可能与战场不同，伤害显示 0 时结合单位说明和实战掉血判断。
4. 选中己方生产单位，查 `rw_units(scope="selected")` 的 `actions`，按 `produces`、`available`、`locked_reason`、`credits` 和 `queued` 判断能否下单。图鉴会包含内部类型。以当前菜单和资金为准。

## 操作循环

- 用当前截图左上角为原点，只点击 `screen` 或看清的界面按钮。缺少 `screen` 时先用小地图移镜头，再观察。左键选择，右键移动或攻击。一次 `rw_act` 只执行当前画面能确认的操作，写清 `intent`。例如选中建造者时把下面的 ID 和坐标换成实测值。

```json
{"frame_id":"本次观察的ID","intent":"选择建造者检查防空塔费用","actions":[{"kind":"click","at":{"x":456,"y":480}}]}
```

- `frame_id` 一次有效。操作、推进或回退后重新观察，核对选中单位、`order`、`progress`、资金和队列。操作失败先查状态，避免重复付费。
- 本地每秒 60 tick。用 `rw_advance` 推进 1–600 tick。遭遇敌军时缩短间隔，建设时按队列推进。需要改打法就用 `rw_seek` 回到已记录的 tick，继续输入会生成分支。记录分支名及 `branch_ends`。
- 生存优先占矿，在来袭路线布防并修理，按 `wave` 和指挥中心 `hp` 验收。遭遇战先发展经济和生产，侦察后集中火力清掉工厂和建造者。持续观察、操作和推进，直到目标达成或终局。报告真实 `outcome`、tick、波次或基地血量。
- 按目标调用 `rw_export`。用户要原版回放时传 `{"replay":true,"video":false}`，交付 `replay` 指向的 `.replay` 文件，说明放入原版 PC 游戏目录 `replays/` 后从「多人游戏 → Watch Replay」打开。分享全地图视频时可传 `{"video":true,"video_stride":12,"video_bitrate_kbps":300}`，交付 `video` 指向的 `game.mp4`。视频显示双方单位，长局可设 `video_stride=60`。仅清单用 `replay=false, video=false`。报告 `run_id`、输出路径、`replay_verified` 及任何 `replay_error`。需要复刻时用 `rw_import` 传 `run_id` 核对 `digest`。结束后 `rw_release`。
