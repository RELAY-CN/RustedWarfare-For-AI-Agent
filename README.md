# Rusted Warfare AI MCP

让支持图片输入和 MCP stdio 的模型操作 PC 1.15 单机与多人对局。单机在工具调用之间暂停，联网持续运行，模型通过截图和玩家可见的单位数据决策。顶部显示模拟 tick、操作目的、按键或鼠标坐标、本地时间、UTC 偏移及时区。画面和视频均包含这层提示。

![Surrounded 第 8 波的玩家截图，顶部显示建塔操作、坐标、资金、产出与时区](docs/images/surrounded-wave-8.png)

## 接入

使用 Windows、PowerShell 7、Python 3.10+、JDK 25 和 Gradle 9.2.1。准备一份完整的原版 1.15 游戏目录副本，包含 `game-lib.jar`、`libs/` 和素材。游戏会在这个目录读写设置与回放。以下命令从本仓根目录执行，libGDX 源码仓与本仓同级。Gradle 从 JitPack 解析 libGDX 的 `buildSrc/src/main/kotlin/BuildDependencies.kt` 固定的 Framework API 修订，实测修订为 `39fed5bdd5`，包含 `91ffd7f` 的遭遇战人数支持。

- [RustedWarfare-Framework-Api](https://github.com/RELAY-CN/RustedWarfare-Framework-Api) 提供插件、业务客户端和 FrameCapture。
- [RustedWarfare-For-libGDX](https://github.com/RELAY-CN/RustedWarfare-For-libGDX) 提供全地图视频导出和 MaterialDesign 插件中的 `ai-agent` 界面。使用包含 `3163648` 的版本，让操作、资金和时钟分行显示。实测版本为 `46dafc7`。

```powershell
py -3 -m venv .venv
.venv/Scripts/python.exe -m pip install -e '.[test]'
$game = 'C:\Games\Rusted Warfare Copy'
$gdx = (Resolve-Path ..\RustedWarfare-For-libGDX).Path
gradle -p $gdx :Desktop:bundleGame :UI-Plugin:MaterialDesign:bundleDesktop "-PoriginalDir=$game"
```

生成随机令牌并复制给 MCP 客户端的本地配置。以后启动时让两个进程使用同一值。宿主只监听 `127.0.0.1`，一次接受一个控制连接。

```powershell
$env:RW_AGENT_TOKEN = [Guid]::NewGuid().ToString('N')
Set-Clipboard $env:RW_AGENT_TOKEN
./desktop/run.ps1 -GameDir $game -GameJar "$gdx/Desktop/build/dist/game-lib.jar" -UiJar "$gdx/UI-Plugin/MaterialDesign/build/libs/MaterialDesign.jar"
```

保留游戏窗口，在客户端配置中替换路径和令牌。`RW_AGENT_PORT` 默认 43980，`RW_AGENT_RUNS` 默认取 MCP 进程工作目录下的 `runs`。长局导出会报告进度，客户端需允许长时间调用。

```json
{
  "mcpServers": {
    "rusted-warfare": {
      "command": "C:\\path\\to\\RustedWarfare-For-AI-Agent\\.venv\\Scripts\\rw-ai-mcp.exe",
      "env": {
        "RW_AGENT_PORT": "43980",
        "RW_AGENT_TOKEN": "粘贴刚生成的令牌",
        "RW_AGENT_RUNS": "C:\\path\\to\\rw-ai-runs"
      }
    }
  }
}
```

## 模型对局与多人联机

**需要回退、复刻、原版回放或视频时**，在单机 `rw_start` 后使用 `rw_observe`、`rw_units`、`rw_act` 和 `rw_advance`。桌面 MCP 默认使用自由视角。要在观察时看到整张地图，可在启动宿主前设置 `$env:JDK_JAVA_OPTIONS = '-Drw.fullMap=true'`。两种视角都保留玩家迷雾，导入像素操作清单时须沿用录制时的视角。导出视频单独按全地图取景。

构建游戏包时使用包含 `91ffd7f` 的 Framework API，以支持九名电脑。地图必须有足够的出生点。单机 `rw_start` 后在 tick 0 调 `map-model-act`，首次传 `orders=[]`、`ticks=0` 即接管本方所有席位并结束时间线记录。之后每次最多提交 512 条指令，可同时推进 0–600 tick。5v5 用 `ai_count=9, allied_ai_count=4, teamed_up=true`，单模型对九名电脑用 `9, 0, true`。

联网可在窗口加入游戏，也可以调用 `map-model-room`。房主用 `action=host` 创建非公开房间，其他客户端用 `action=join` 并提供 `address`，双方可传玩家名 `name` 和相同房间口令。用 `action=status` 查询阶段与人数，房主用 `action=start` 开局。每个客户端需要独立游戏目录和 MCP 端口。

进入 PLAYING 后调用 `rw_live_join`。`rw_observe`、`rw_units` 和 `rw_act` 随游戏实时运行。模型可用 `map-model-act` 控制本机席位，联网 `ticks` 必须为 0，禁止暂停、步进、回退和回放。`rw_release` 归还输入控制。每条模型命令填写 `team`、`unit` 和 `kind`。`build`、`produce` 的 `type` 取自本单位 `options`，`build`、`move`、`attack` 使用世界坐标 `x,y`。`focus` 用 `target` 指定当前席位可见的敌军 ID，移动战斗单位可执行。失效、不可见或友方目标会跳过。返回值 `accepted` 统计进入原生命令队列的数量，实际建造结果由后续视野快照确认。

首次观测可传 `terrain=true`，缓存 `terrain.rows`、`cols` 和 `cells`。按行读取每个十六进制字符，位值 1、2、4、8 分别表示陆路、建筑、水路和气垫的静态通行条件。格宽和格高分别为 `width/cols` 和 `height/rows`，实际占地仍由游戏校验。

`map-model-act` 为每个席位返回 `credits` 与每秒产出 `income`，后者随房间资源倍率变化。顶部提示在单机模型对局和联网对局显示本席位资金与产出，释放控制或对局进行中同样显示手动时钟。

`map-model-act` 按席位视野返回单位当前 `hp`、`max_hp`、`shield`、`max_shield`、`shield_cooldown`、`airborne`、`underwater`、`touching_water`、`can_attack`。可下令单位有 `speed`，攻击单位提供最大射程 `range` 和可攻击类别 `targets.air/ground/underwater`，自定义单位还有 `shield_regen`、`hp_regen`。若 `ground_requires_water` 为真，对地攻击还要求目标 `touching_water` 为真。`focus` 入队前会按原版规则复查目标是否可攻击。具体炮塔的最小射程、装填时间和对指定单位的攻击限制见图鉴的 `weapons`、`matchup`，预览目标的水面接触状态取决于地图。

`board` 由乘员发出，`target` 指向己方 `dropship`。运输机的 `cargo` 增加后用 `move` 飞往陆地，再用 `unload` 卸载。核井和反核井通过 `produce` 选择 `options` 中的 `upgrade:_0` 备弹，`ammo` 为当前库存。核井 `canLaunch` 为真时可用 `launch` 指定世界坐标 `x,y`。反核井由原版自动拦截。

## 给模型的目标

在支持项目技能的 Codex 中打开本仓，连接上述 MCP，使用 [rw-player 示例 Skill](.agents/skills/rw-player/SKILL.md)。例如：

> $rw-player 打 Fire Bridge，难度 -2。查图鉴选克制兵种，赢后导出回放和视频。

其他 MCP 客户端可选择 `rw_player` 提示，将以下任一句作为 `objective`。服务也会通过 MCP 初始化指令提供操作约定。

> Fire Bridge 双人图，难度 -2，击败电脑。先采矿，再建双机场，编组清理敌方工厂和建造者。确认 victory 后导出，视频步长 60。

> Surrounded 难度 -2，守到第 8 波且指挥中心存活。报告波次与血量，导出指令和回放。

## 操作与复刻

| 工具 | 用法 |
| --- | --- |
| `rw_maps` / `rw_start` | 选地图 `scenario_id` 与 `difficulty`（-2 到 3，默认 0）。遭遇战 `ai_count` 为 1–9，含 `allied_ai_count` 名盟友（0–4），默认一名敌方电脑。开局替换内存时间线，请先导出要保留的记录。 |
| `rw_catalog` | 开局前后查已加载的全部单位类型。`query` 按类型 ID 或当前语言名称做子串匹配，忽略大小写。`against` 填精确的目标 `type`。 |
| `rw_observe` | 获取当前 PNG 和一次性 `frame_id`。坐标从图片左上角起算。 |
| `rw_units` | 读取资金、波次、生命、护盾、建造进度、移动、射程、攻击目标和己方命令。`scope` 可选 `visible`、`own`、`enemy`、`selected`，受玩家视野限制。用 `offset` 和 `limit`（最多 100）翻页。先观察才能取得画面内单位的 `screen`。选中己方单位后查 `selected` 的 `actions`，读取说明、价格、可用性和队列。 |
| `rw_act` | 提交最新 `frame_id`、`intent` 及 1–16 个 `actions`。支持 `click`、`drag`、`scroll`、`key`，点击和拖动可带 `shift`、`ctrl`、`alt`。点击消耗 2 tick，拖动 3 tick。界面变化后重新观察。 |
| `rw_advance` | 每秒 60 模拟 tick，默认单步，最多推进 600 tick，终局提前停止。 |
| `rw_seek` | 指定 `tick` 和可选 `branch`，从开局重演到目标。旧位置继续操作会生成分支。通过 `branch_ends` 查各分支末端。 |
| `rw_export` | 保存所有分支及当前游标，默认附带当前路线的原版回放和静音 MP4。只保存清单可设 `replay=false, video=false`。 |
| `rw_import` | 按 `run_id` 从输出目录载入清单，检查开局与各段状态摘要。复刻时使用相同游戏、地图、设置、模组和窗口尺寸。 |
| `rw_release` | 实局归还玩家输入，只读回放退出到菜单。断线或状态失同步后用 `rw_seek` 恢复内存记录，重启 MCP 后用 `rw_import`。 |

例如，用最新截图中建造者的实际 `screen` 替换下例坐标，再调用 `rw_act`。

```json
{"frame_id":"替换为最新的32位ID","intent":"选中建造者查看炮塔价格","actions":[{"kind":"click","at":{"x":456,"y":480}}]}
```

### 查单位与克制关系

调用 `rw_catalog`，例如查看炮艇机 `gunShip` 对坦克的攻击条件。

```json
{"query":"gunShip","against":"c_tank","offset":0,"limit":10}
```

PC 1.15 中 `gunShip` 价格 800，射程 140。对 `c_tank` 返回 `matchup.can_target=true`、`can_be_targeted=false`。反查时交换两种 `type`。先看兼容性再比较 `range` 和 `enemy_range`，后两者即使无法锁定也可能有值。原生判定基于预览样本，实战还受地形、距离、飞行高度、潜水、变形和其他单位支援影响。

- 省略 `query` 遍历全部，`offset` 从 0 开始，每次加本页 `units` 长度，到 `total` 为止。`limit` 默认 10，范围 1–100。实测原版副本共 173 个类型，含内部对象、替代前的类型及不同形态，数量随加载内容变化。`tank.replaced_by` 为 `c_tank`，以战场 `type` 和选中单位 `actions` 确认可生产兵种。
- `max_hp`、`max_shield`、`max_energy` 和 `armour` 描述防护和能量。使用自定义单位系统的类型还提供 `shield_regen`、`hp_regen`。`rw_units` 另给当前 `hp`、`shield`、`shield_cooldown`、`energy` 和 `ammo`。`speed` 取原生当前值，可能随样本地形或起飞状态变化。
- `price` 和可选 `streaming_price` 分别列出初始及持续费用，包括 `credits`、`energy`、`hp`、`shield`、`ammo`、自定义资源 `custom` 和游戏显示文本 `text`。`tech`、`build_speed` 和 `requires_resource_pool` 描述科技、建造速率和资源点要求。
- `weapons` 按原生炮塔索引返回。检查 `can_attack` 及指定目标时的 `can_target`，再看 `damage`、`delay_ticks`、`warmup_ticks`、`range` 和 `min_range`。例如 `modularSpider` 可以锁定坦克，实际开火取决于已装武器模块。可读取弹药定义时，`projectile` 含直击、范围伤害、半径、穿甲及护盾、机体和建筑倍率。部分硬编码武器的伤害接口会返回 0，连射、联动炮塔和特殊伤害需结合实战判断。

### 输出文件

`RW_AGENT_RUNS/<run_id>/` 下的三个文件可单独使用。

- `instructions.json` 记录输入、操作意图、电脑实际命令、时间线分支和检查点。导入上限 64 MiB。跨机器复刻时复制整个编号目录。
- `game.replay` 使用 PC 原版录制器的文件格式与扩展名，传输上限 23 MiB。`replay_verified` 表示宿主以观众身份播到目标 tick，且原版校验与记录点摘要一致。胜负取自实局。遇到差异请查看 `replay_error`。仅导出回放后，`rw_units(scope="own")` 查询的是观众席位。要继续操作或交还实局，请先用 `rw_seek` 回到导出时的 tick。
- `game.mp4` 由 libGDX Desktop 重演时按整张地图取景，包含双方单位及顶部操作和时间提示。玩家观测仍受迷雾限制。视频为静音 H.264，默认每 4 tick 一帧（15 fps）。`video_stride` 可取 1–60，`video_bitrate_kbps` 可取 100–20000，默认上限 1500 kbps。实际平均码率随画面变化。单项媒体失败时，结果以 `replay_error` 或 `video_error` 报错并保留另一项成功产物；两项都失败时错误包含 `run_id`，可据此取回指令清单。

小体积分享可调用 `rw_export` 并传入下列参数，每秒采样 5 帧。`desktop/run.ps1` 默认从本仓 `.venv` 定位 FFmpeg，也可以在启动游戏前将 `RW_FFMPEG` 设为支持 `libx264` 的可执行文件路径。

```json
{"replay":true,"video":true,"video_stride":12,"video_bitrate_kbps":300}
```

### 在原版 PC 游戏中观看

调用 `rw_export` 并传入 `{"replay":true,"video":false}`，从返回的 `replay` 路径取出 `game.replay`。可改成 `AI-Fire-Bridge.replay` 等便于识别的文件名，保留 `.replay` 后缀。把文件复制到原版游戏安装目录的 `replays/` 下，打开「多人游戏 → Watch Replay」并选择该文件。分享时请确保对方使用相同版本、地图和模组。

原版日志中的命令数包含一条 tick 0 的空命令，让没有操作的短局也能播到录制终点。生存回放的开局存档额外包含 50 个地图外场景对象，其中一个带观众基地标记。这样原版会继续生成波次，并按原有顺序调度单位碰撞。这些对象仅写入回放开局存档，玩家的操作与分支以 `instructions.json` 为准。

## 验证范围

运行 `.venv/Scripts/python.exe -m pytest -q` 以真实 stdio 子进程和测试宿主核对工具、分支、断线恢复、失步检测、清单、视频采样请求和失败清理。桌面端通过 Framework 取得 `GameClient`、`GameContent` 和 `FrameCapture`，PC 1.15 引擎适配集中在 `desktop/src`。单步检查模拟计数器，暂停绘制时检查 tick 保持一致。

要在独占的原版 PC 宿主上重跑图鉴与输入测试，在已配置同一 `RW_AGENT_TOKEN` 和端口的 PowerShell 中执行以下命令。测试会开新局并替换当前对局，逐页核对图鉴、选择并移动建造者，再验证回退、原版回放、H.264 解码帧数、导出前后的玩家视角与清单导入。

```powershell
$env:RW_TEST_PC = '1'
.venv/Scripts/python.exe -m pytest -q tests/test_pc_catalog.py
```

PC 1.15 实机使用 MCP 和脚本辅助输入，以下两局均重新导入清单并在独立原版客户端播完。视频使用 `video_stride=60` 和 `video_bitrate_kbps=300`，按 1280×800 H.264 每秒一帧导出并逐帧解码。

| 地图与难度 | 实局与复刻结果 | 原版回放 | 视频帧数 |
| --- | --- | --- | --- |
| Fire Bridge (2p)，-2 | tick 188875 击败一名电脑，`victory`，摘要 `ea47056` | 1154 条命令，192 次校验一致 | 3149 |
| Surrounded，-2 | tick 24606 到达第 8 波，基地 3760 HP，摘要 `3b889d5` | 196 条命令，32 次校验一致 | 412 |

另用上面的 Surrounded 短提示从新局开始，按截图采矿、建塔、升级和修理。第 8 波时基地剩余 3950/4000 HP，重新导入得到相同的 tick 24606 和摘要 `3fa7799`。独立原版客户端播完 244 条命令，40 次校验一致。内置无尽生存以波次和基地血量验收，此时 `outcome` 为 `playing`。

联网用两个本机客户端实测私房开局、查图鉴、选中指挥中心、生产、释放和重新接管。帧控制仅适用于单机。Android 和其他模型的自主胜率尚未验证。
