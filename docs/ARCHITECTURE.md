# MCAI 架构说明

## 设计目标

- **解耦**：Minecraft Mod 不依赖任何模型厂商；AI 服务不依赖 Minecraft 内部类。
- **新手可用**：Python 服务零第三方依赖，默认 mock 模式无需密钥即可验证。
- **可扩展**：角色、模型、记忆、动作规范和游戏执行器都有明确边界。
- **可控自主**：低频大模型决策与高频 Minecraft 寻路分离，所有动作双重白名单校验。

## 模块边界

```text
Minecraft/Fabric 1.21.1
  CompanionEntity        实体、装备、18 格背包、基础寻路
  CompanionCommands      /companion 命令入口
  CompanionChatListener  监听附近主人的普通游戏聊天并异步转交 AI
  AutonomyController     低频自主事件，默认 30 秒且可关闭
  ReflexController       4Hz 生存反射：进食、近身防御/撤退
  SkillController        4Hz 持续技能、卡路恢复、完成验证
  ServiceClient          异步 HTTP，不阻塞游戏主线程
  ActionExecutor         游戏端第二道白名单与参数边界
           |
           | JSON protocol v1 over 127.0.0.1
           v
Python sidecar
  HTTP API               /health /v1/chat /v1/events /v1/actions
  CompanionAgent         人格、上下文、提示词、决策编排
  InitiativePlanner      候选目标、偏好评分、重复目标降权
  TaskCoordinator        持久任务 ID、语义技能、前置步骤队列、断线恢复
  Provider               mock / OpenAI-compatible
  ActionPolicy           服务端第一道白名单与参数校验
  MemoryStore            SQLite 对话、情节、世界模型、关系、内在状态与任务进度
```

## 为什么不每 tick 调模型

Minecraft 的移动、跟随和寻路由本地 Goal/Navigation 完成。模型只处理聊天、重要事件和限频自主事件。这样模型断线时实体仍能存在和执行基础行为，也避免延迟、费用和卡顿随帧率增长。

持续任务采用两层循环：模型只选择“收集 20 个泥土并回来”这样的语义目标；游戏技能控制器负责扫描、寻路、挖掘、拾取和计数。状态上报不会把“开始移动”当作成功，只有游戏世界或背包变化达到完成条件时才返回 `completed`。SQLite 中的任务参数与进度可在控制器丢失后重新下发。

制作项目会进一步拆成持久的前置步骤队列。例如从零制作铁镐会建立原木、木板、木棍、工作台、木镐、石料、石镐、铁矿、燃料、熔炉、熔炼和最终合成的完整依赖链。工作台与熔炉由 `place` 持续技能在真实世界中寻找安全位置放置；3×3 配方只有在工作台附近才能执行。采集控制器会按目标方块自动选择正确工具。每个已验证完成的子步骤由 `/v1/results` 推进队列，继续使用原任务 ID；中间步骤只产生 `task_progressed`，最后一步才产生 `task_completed`，避免角色做到一半就宣布完成。

失败结果不会立即终结项目。`TaskCoordinator` 根据失败类型和最新世界快照注入补救步骤：扩大采集半径、重建被移走的设施、补充燃料或原料、重新计算配方依赖。API 将这种情况标记为 `task_replanned`，Mod 会直接执行返回的新 `begin_skill`。任务保存每个 `kind:target` 的恢复次数，同一步最多两次补救，之后才进入最终 `failed`，从而兼顾自主恢复与循环收敛。

世界观察先更新结构化世界模型，再用“玩家消息 + 当前目标 + 任务 + 反思 + 近期发现”检索对话记忆和情节记忆。眼前快照始终高于旧世界模型；模型被要求在冲突时修正旧认知。`travel` 技能只接受实体 waypoint 中真实存在且坐标一致的目标，避免语言模型捏造远程位置。

## 信任边界

1. 服务默认只监听 `127.0.0.1`。
2. 可配置共享令牌；密钥仅保存在被 `.gitignore` 排除的 `.env`。
3. 模型输出先经过 Python `ActionPolicy`。
4. Mod 再使用独立的 `ALLOWED` 集合验证，不能通过提示词开启任意 Java、文件或 Shell 能力。
5. 移动半径、世界坐标、动作数和请求体大小均有限制。

## 数据所有权

- 人格：`characters/*.toml`
- 非秘密配置：`config/companion.toml`
- 密钥和本机覆盖：`.env`
- 长期记忆：`data/memory.sqlite3`
- Mod 连接配置：游戏实例的 `config/mcai-companion.json`（首次启动自动生成）
- 实体背包：保存于世界实体 NBT，重进世界不会丢失
- 情节记忆：SQLite `episodes`，包含事件、地点、参与者、结果和显著性
- 世界模型：SQLite `companion_state.world_json`，保存地标、资源、容器、危险和近期发现

## 协议

服务返回：

```json
{
  "protocol_version": 1,
  "reply": "我跟着你。",
  "mood": "专注",
  "thought": "先跟上玩家。",
  "actions": [{"type": "begin_skill", "args": {
    "kind": "follow", "target": "player", "count": 1,
    "radius": 24, "task_id": "...", "player_directed": true
  }}],
  "request_id": "...",
  "warnings": []
}
```

JSON Schema 位于 `protocol/action-envelope.schema.json`。`thought` 只用于本地调试，Mod 不展示它。
