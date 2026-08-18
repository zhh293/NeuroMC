# MCAI Cyber Companion

一个面向 Minecraft Java 1.21.1 + Fabric 的赛博伙伴原型。她有独立实体、装备、18 格背包、长期记忆、人格边界、持续任务和自主行为；可以直接听见附近主人的普通游戏聊天，也可以通过游戏命令或外部控制台对话。

自主系统不是简单的定时说话：伙伴每秒感知玩家和环境变化，在玩家/自身受伤、敌怪出现、掉落物出现、距离拉远、昼夜或天气变化时主动判断；平时则由社交欲、好奇心、安全感、精力和持续目标驱动低频行动。事件有冷却与去重，不会每秒调用模型或刷屏。

自主决策前会根据当前观察生成一组可执行的小目标，例如收好即将消失的掉落物、采集资源、补充基础用品、处理威胁、建造或探索环境。模型可以自行选择目标；如果它只口头承诺或退化成无目的闲逛，主动意图层会为最高优先级目标补全真实动作。无聊度、信心、独立性、专注度、行为偏好和近期目标会持久保存；重复做同一件事会被降权，成功和失败会改变之后的选择。

伙伴还维护结构化世界模型与情节记忆：维度、最近位置、天气、昼夜、地标、资源、容器、危险、背包摘要和近期发现都会写入 SQLite。聊天、重要事件、任务开始与任务结果会形成带地点、参与者、结果和显著性的亲历事件；后续对话和自主回合会按当前目标检索相关经历。普通自主回合的空洞发言会被节律门控，受伤、威胁和任务完成等事件仍会立即开口。

连续采集、拾取、探索、地标导航、跟随、守卫、合成、熔炼、建造、农耕和仓储由 `begin_skill` 启动。Minecraft 内的技能控制器以 4Hz 执行寻路和子步骤，回传 `starting/running/waiting/completed/failed`，只有实际验证完成才会结束任务。服务或游戏重启后，未完成任务会用同一任务 ID 和既有进度恢复。

高级生存动作包括：锁定并近战攻击敌怪、挖掘附近可破坏方块、使用自身背包方块进行受限蓝图搭建、调用服务器真实配方表合成、操作箱子与炉子、进食治疗、自动换装、农田收割补种、睡觉、开关门/按钮，以及记录地标和路线探索。挖掘不限制方块类型；搭建仍不能隔空放置，也不会凭空生成材料。

伙伴生成后默认自由活动，不会永久黏着玩家。自然语言“跟着我”会开启持续跟随；“别一直跟着我，自己逛逛”会切回自由活动；`/companion stay` 会让她坐下停留。挖掘不再设置方块类型白名单：附近任何普通可破坏方块都能由她自主挖掘，包括地形、建筑和容器方块。

当前项目针对这台电脑上的 PCL 实例设计：Minecraft `1.21.1`、Fabric Loader `0.19.3`、Java `21`、Fabric API `0.116.15+1.21.1`，兼容现有 Iris/Sodium/Complementary 光影组合。

## 新手最快流程

所有步骤都可以双击完成：

1. 双击 `setup.bat`：检查 Python 并运行服务自测。
2. 双击 `configure.bat`：首次建议直接选 `1`，使用不需要密钥的离线演示模式。
3. 双击 `build-mod.bat`：自动寻找 PCL 的 Java 21、下载并校验 Gradle、编译 Mod。
4. 双击 `install-mod.bat`：自动识别 PCL 当前实例并复制 Mod。若已存在旧版，会先备份。
5. 双击 `start-all.bat`：打开 AI 服务和外部对话控制台。
6. 用 PCL 启动 `1.21.1-Fabric 0.19.3`，进入单人世界。
7. 输入 `/companion spawn` 生成露米；之后在她附近按 `T` 正常说话即可，也可以用 `/companion say 你好` 明确只对她说。

`install-mod.bat` 是唯一会写入游戏实例的步骤。它不会自动运行，本项目构建与测试不会修改 PCL 或世界文件。

## 游戏内操作

| 操作 | 作用 |
|---|---|
| 普通聊天（按 `T`） | 32 格内归属于你的伙伴会听见并自然回应，无需输入 `/companion chat` |
| `/companion spawn` | 在玩家旁边生成并绑定一名伙伴 |
| `/companion say <内容>` | 把对话交给 AI，并执行通过白名单的动作 |
| `/companion chat <内容>` | `say` 的等价别名，方便按聊天习惯输入 |
| `/companion follow` | 不经过模型，立即开始跟随 |
| `/companion stay` | 不经过模型，立即停留 |
| `/companion status` | 查看生命、背包占用、状态和 AI 地址 |
| `/companion inventory` | 列出伙伴背包每个非空槽位的物品和数量 |
| `/companion hand <槽位>` | 不经过模型，直接把指定背包槽与伙伴主手交换，用于检查手持渲染 |
| `/companion waypoints` | 查看伙伴持久化记住的所有地标 |
| Shift + 右键（手持物品） | 把手中物品放入伙伴的 18 格背包 |
| Shift + 空手右键 | 从伙伴背包取回最后一个物品 |

伙伴的背包存进实体 NBT，退出并重进世界仍会保留。AI 可以使用 `equip`、`unequip`、`drop_item`、`pick_up_nearby` 等受控动作管理背包和装备。

装备到 `mainhand` 或由 `equip_best` 自动选中的物品会由客户端真实渲染在伙伴手中。箱子、熔炉、床、成熟作物、门/按钮和已记忆地标会进入世界快照，模型只能操作快照里真实存在且距离足够近的目标。

新增生存动作包括：

| 动作 | 能力 |
|---|---|
| `sort_inventory` / `sort_container` | 合并堆叠并按物品 ID 整理背包或箱子 |
| `transfer_container` | 在伙伴背包和附近容器之间存取指定槽位物品 |
| `use_furnace` | 装入原料、燃料或收取已经完成的炉子产物 |
| `consume_item` / `equip_best` | 进食恢复生命并自动换上更好的装备 |
| `farm_block` | 收割成熟作物、扣除一份种子并补种 |
| `sleep_nearby` / `interact_block` | 在床上休息，或操作门、栅栏门、按钮、拉杆 |
| `craft_item` | 使用当前服务器数据包中的普通工作台配方合成物品 |
| `build_blueprint` | 建造标记、墙、地板或小型庇护所，单次最多 32 方块 |
| `remember_waypoint` / `go_to_waypoint` / `explore_route` | 持久化地标、前往地标并探索新路线 |
| `begin_skill` / `cancel_skill` | 启动或取消可持续执行、可恢复且会验证完成条件的高层技能 |

对已记录的地标说“我们回家吧”或“去 `<地标名>`”，会启动 `travel` 持续技能。目标坐标必须与实体真实保存的 waypoint 匹配，模型不能凭空编造远程坐标。

## 配置真实模型

双击 `configure.bat` 选 `2`，填写三个值：

- API Base：兼容 Chat Completions 的 `/v1` 地址
- Model：该服务使用的模型名称
- API Key：输入时不会显示

向导会把秘密写入 `.env`，该文件已被 Git 忽略。也可以复制 `.env.example` 手工编辑：

```env
MCAI_PROVIDER=openai_compatible
MCAI_API_BASE=https://your-provider.example/v1
MCAI_API_KEY=replace-me
MCAI_MODEL=your-model-name
```

模型接口当前使用兼容 OpenAI Chat Completions 的 JSON 格式，但工程不依赖某个厂商 SDK。要支持完全不同的协议，只需新增 Provider。

## 角色配置

默认人格在 `characters/lumi.toml`。`configure.bat` 可以生成自己的 `characters/custom.toml`，无需改 Python 或 Java。

重要字段：

- `personality.summary`：稳定性格
- `speech_style`：语言习惯
- `values`：她看重的事情
- `boundaries`：会拒绝的事情
- `relationship`：初始信任、亲密和尊重

“可以不听话”不是随机拒绝：模型会结合人格边界、关系状态、危险和当前观察给出角色内理由。真正的游戏动作仍需通过双重白名单。

## 自主行为

Mod 默认每 30 秒最多产生一次自主决策事件，不会每 tick 调模型。寻路、跟随等高频行为由 Minecraft 本地 AI 完成。

首次启动后，实例会生成：

```text
config/mcai-companion.json
```

可以修改：

```json
{
  "serviceUrl": "http://127.0.0.1:8765",
  "companionId": "lumi",
  "sharedToken": "",
  "requestTimeoutSeconds": 45,
  "companionSearchRadius": 48.0,
  "listenToNormalChat": true,
  "normalChatRadius": 32.0,
  "autonomyEnabled": true,
  "autonomyIntervalSeconds": 30
}
```

不希望她自主行动时，把 `autonomyEnabled` 改成 `false`。不希望普通公屏聊天被伙伴听见时，把 `listenToNormalChat` 改成 `false`；`normalChatRadius` 控制听觉距离。

AI 服务的 `config/companion.toml` 还可以调节主动程度与分类权限：

```toml
[agent]
initiative_level = 0.8
autonomous_gathering = true
autonomous_crafting = true
autonomous_combat = true
autonomous_building = true
```

`initiative_level` 范围是 `0.0` 到 `1.0`，它不会解除安全边界。自主建造已启用，但只允许伙伴使用自身背包中的安全建材、近距离空位和最多 32 方块的内置小型蓝图。

多步骤决定会保存任务 ID、来源、优先级、参数、`plan`、前置步骤队列、进度、尝试次数和上一次执行结果。比如从零“制作铁镐”会连续推进原木、木板、木棍、工作台放置、木镐、石料、石镐、铁矿、燃料、熔炉放置、熔铁和最终合成；所有子步骤沿用同一任务 ID，只有最终产物被验证后才算整个项目完成。动作失败时会先尝试重规划，可恢复时立即执行补救步骤；游戏控制器消失时也会自动恢复同一个任务，而不是遗忘或从头重复。

持续任务具备受控的失败重规划：找不到目标会扩大搜索半径，熔炉被拆会补做并重新放置，缺燃料会插入采煤步骤，缺原料会回到采集步骤，材料不足会按最新背包和世界快照重算制作依赖。补救继续使用原任务 ID，并记录失败历史；同一子步骤最多自动补救两次，超过预算才报告最终失败，避免无限循环。

采集方块的进度只按实际破坏成功的方块计数，不会再把随后捡到的掉落物重复计入；掉落物会按实际产物拾取，因此石头变圆石、铁矿石变粗铁等情况不会因为物品 ID 改变而漏捡。采矿前技能控制器会从伙伴背包自动换上对目标方块最合适的工具。

大模型仍按秒级思考，但紧急反应不等待模型：Mod 每 5 tick 检查一次近身威胁、低生命进食和寻路卡住。自主回合里临时靠近玩家不会再把实体永久锁进跟随模式；只有玩家明确要求的持续跟随会保持。

## 项目结构

```text
MCAi/
  service/                 零第三方运行依赖的 Python AI 服务
  mod/                     Fabric 1.21.1 Mod
  characters/              可替换角色档案
  config/                  非秘密配置与动作开关
  protocol/                跨进程 JSON 协议
  docs/                    架构与扩展指南
  scripts/                 Windows 新手脚本
```

详细设计见 [架构说明](docs/ARCHITECTURE.md)，新增模型、动作和记忆实现见 [扩展指南](docs/EXTENDING.md)。

## 开发与验证

AI 服务不需要安装依赖：

```powershell
cd service
python -B -m unittest discover -s tests -v
python -m mcai_companion
```

另开终端：

```powershell
cd service
python -m mcai_companion.console
```

构建 Mod：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build-mod.ps1
```

产物位于 `mod/build/libs/mcai-companion-0.1.0.jar`。

## 当前边界

- 首版是单机/集成服务器优先；多人服务器需要服务端也安装同一个 Mod。
- 当前渲染使用 Minecraft 自带人形模型与占位贴图，后续可独立替换角色模型、贴图和动画。
- 已实现拿放、装备、跟随、停留、移动、观察、拾取、闲逛、受限战斗、任意可破坏方块挖掘、通用合成和受限蓝图建造。
- 通用合成目前覆盖服务器普通工作台配方；超过随身 2×2 范围的配方必须在真实工作台 6 格内执行，伙伴缺工作台时会自行制作并安全放置。锻造台、酿造台、切石机等独立配方类型尚未接入。
- 熔炼遵循原版炉子进度；持续熔炼技能会寻找炉子、装入匹配原料和燃料、等待并收取产物。伙伴睡觉是实体休息行为，不计入玩家跳夜人数。
- “像真人”依靠持续人格、关系和记忆逐步逼近，不应理解成 AI 能越过游戏规则或操作整台电脑。
