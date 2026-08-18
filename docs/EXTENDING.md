# 扩展指南

## 新增模型提供方

1. 在 `service/mcai_companion/providers/` 新建类并实现 `ChatProvider.complete`。
2. 在 `providers/factory.py` 增加一个明确的名称映射。
3. 不要让 provider 直接访问 SQLite 或游戏；它只负责模型 I/O。

## 新增动作

一个动作必须同时完成四件事，缺一不可：

1. 在 `service/mcai_companion/tools.py` 注册名称、说明和参数验证器。
2. 在 `config/companion.toml` 的 `allowed_actions` 显式启用。
3. 在 Mod 的 `CompanionActionExecutor.ALLOWED` 加入同名动作。
4. 在 `CompanionActionExecutor.execute` 或 `AdvancedActions.execute` 实现有边界的游戏行为，并补测试或编译验证。
5. 如果动作依赖世界目标，在 `CompanionServiceClient.worldSnapshot` 暴露观察，并在 Agent 的 `_validate_against_world` 校验坐标，禁止模型凭空猜目标。

双端注册是刻意设计的安全冗余，不应改成“执行任意反射方法”。

## 创建新角色

复制 `characters/lumi.toml`，修改人格和初始关系，然后在 `.env` 设置：

```env
MCAI_CHARACTER=characters/your-character.toml
```

外观渲染与人格文件彼此独立。替换模型/贴图不需要修改 AI 服务。

## 更换记忆实现

目前 `MemoryStore` 使用 SQLite，适合单机。若以后需要向量检索，可以保持 `append/recent/search/get_state/update_state` 语义，新增实现后在 `bootstrap.py` 注入。不要让 Agent 依赖某个向量数据库 SDK。
