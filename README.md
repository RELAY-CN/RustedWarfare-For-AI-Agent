# Rusted Warfare AI MCP

让支持图片输入和 MCP stdio 的模型操作 PC 1.15 本地对局。游戏在工具调用之间暂停，模型通过截图和玩家可见的单位数据决策。顶部显示模拟 tick、操作目的、按键或鼠标坐标、本地时间、UTC 偏移及时区。画面和视频均包含这层提示。

## 接入

使用 Windows、PowerShell 7、Python 3.10+、JDK 25 和 Gradle 9.2.1。准备一份完整的原版 1.15 游戏目录副本，包含 `game-lib.jar`、`libs/` 和素材。游戏会在这个目录读写设置与回放。以下命令从本仓根目录执行，两个源码仓与本仓同级。

- [RustedWarfare-Framework-Api](https://github.com/RELAY-CN/RustedWarfare-Framework-Api) 提供插件、业务客户端和 FrameCapture。
- [RustedWarfare-For-libGDX](https://github.com/RELAY-CN/RustedWarfare-For-libGDX) 使用 Desktop 主线和含 `ai-agent` 工厂的 MaterialDesign 插件（提交 `32053cf` 或包含该修改的版本）。

```powershell
py -3 -m venv .venv
.venv/Scripts/python.exe -m pip install -e '.[test]'
$game = 'C:\Games\Rusted Warfare Copy'
$gdx = (Resolve-Path ..\RustedWarfare-For-libGDX).Path
gradle -p ..\RustedWarfare-Framework-Api publishToMavenLocal
gradle -p $gdx :Desktop:bundleGame :UI-Plugin:MaterialDesign:bundleDesktop -PframeworkLocal "-PoriginalDir=$game"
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

## 给模型的目标

选择 `rw_player` 提示，将以下任一句作为 `objective`。服务也会通过 MCP 初始化指令提供操作约定。

> Fire Bridge 双人图，难度 -2，击败电脑。先采矿，再建双机场，编组清理敌方工厂和建造者。确认 victory 后导出，视频步长 60。

> Surrounded 难度 -2，守到第 8 波且指挥中心存活。报告波次与血量，导出指令和回放。

## 操作与复刻

| 工具 | 用法 |
| --- | --- |
| `rw_maps` / `rw_start` | 选地图 `scenario_id` 与 `difficulty`（-2 到 3，默认 0）。遭遇战配置一名本地电脑。开局替换内存时间线，请先导出要保留的记录。 |
| `rw_observe` | 获取当前 PNG 和一次性 `frame_id`。坐标从图片左上角起算。 |
| `rw_units` | 读取资金、波次、生命、护盾、建造进度、移动、射程、攻击目标和己方命令。`scope` 可选 `visible`、`own`、`enemy`、`selected`，受玩家视野限制。用 `offset` 和 `limit`（最多 100）翻页。先观察才能取得画面内单位的 `screen`。选中己方单位后查 `selected` 的 `actions`，读取说明、价格、可用性和队列。 |
| `rw_act` | 提交最新 `frame_id`、`intent` 及 1–16 个 `actions`。支持 `click`、`drag`、`scroll`、`key`，点击和拖动可带 `shift`、`ctrl`、`alt`。点击消耗 2 tick，拖动 3 tick。界面变化后重新观察。 |
| `rw_advance` | 每秒 60 模拟 tick，默认单步，最多推进 600 tick，终局提前停止。 |
| `rw_seek` | 指定 `tick` 和可选 `branch`，从开局重演到目标。旧位置继续操作会生成分支。通过 `branch_ends` 查各分支末端。 |
| `rw_export` | 保存所有分支及当前游标，默认附带当前路线的原版回放和静音 MP4。只保存清单可设 `replay=false, video=false`。 |
| `rw_import` | 按 `run_id` 从输出目录载入清单，检查开局与各段状态摘要。复刻时使用相同游戏、地图、设置、模组和窗口尺寸。 |
| `rw_release` | 归还玩家输入。断线或状态失同步后用 `rw_seek` 恢复内存记录，重启 MCP 后用 `rw_import`。 |

例如，用最新截图中建造者的实际 `screen` 替换下例坐标，再调用 `rw_act`。

```json
{"frame_id":"替换为最新的32位ID","intent":"选中建造者查看炮塔价格","actions":[{"kind":"click","at":{"x":456,"y":480}}]}
```

### 输出文件

`RW_AGENT_RUNS/<run_id>/` 下的三个文件可单独使用。

- `instructions.json` 记录输入、操作意图、电脑实际命令、时间线分支和检查点。导入上限 64 MiB。跨机器复刻时复制整个编号目录。
- `game.replay` 使用 PC 原版录制器的文件格式与扩展名，传输上限 23 MiB。`replay_verified` 表示当前宿主重放时的原版校验及记录点摘要是否一致。胜负取自实局。遇到差异请查看 `replay_error`。仅导出回放后可用 `rw_seek` 恢复操作。
- `game.mp4` 从指令重演采集，默认每 4 tick 一帧（15 fps）。`video_stride` 可取 1–60，长局设为 60 可降低编码量。媒体失败时先前保存的清单仍可按错误消息中的编号取回。

## 验证范围

运行 `.venv/Scripts/python.exe -m pytest -q` 以真实 stdio 子进程和测试宿主核对工具、分支、断线恢复、失步检测、清单和视频。桌面端通过 Framework 取得 `GameClient`、`GameContent` 和 `FrameCapture`，PC 1.15 引擎适配集中在 `desktop/src`。单步检查模拟计数器，暂停绘制时检查 tick 保持一致。

实机通过 MCP 与脚本辅助输入，在 Fire Bridge (2p) 难度 -2 对一名电脑于 tick 188875 取得 `victory`，重新导入得到相同摘要 `ea47056`。Surrounded 测试建塔、回退、分支和第 8 波生存。内置无尽生存按波次和基地状态验收。当前入口面向 PC 单机，联网时拒绝帧控制。Android、独立原版播放器和其他模型的自主胜率尚未验证。
