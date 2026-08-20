package dev.mcai.companion.service;

import com.google.gson.JsonObject;
import dev.mcai.companion.entity.CompanionEntity;
import net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents;
import net.minecraft.core.BlockPos;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.util.Mth;
import net.minecraft.world.entity.item.ItemEntity;
import net.minecraft.world.entity.monster.Monster;
import net.minecraft.world.entity.EquipmentSlot;
import net.minecraft.world.Container;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.BlockItem;
import net.minecraft.world.level.block.CropBlock;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.entity.AbstractFurnaceBlockEntity;
import net.minecraft.world.level.block.entity.BlockEntity;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.phys.AABB;
import net.minecraft.world.phys.Vec3;

import java.util.Comparator;
import java.util.HashMap;
import java.util.Locale;
import java.util.Map;
import java.util.UUID;

/** High-frequency executor for semantic, long-running companion skills. */
public final class CompanionSkillController {
    private static final Map<UUID, SkillTask> ACTIVE = new HashMap<>();

    private CompanionSkillController() {
    }

    public static void register() {
        ServerTickEvents.END_SERVER_TICK.register(CompanionSkillController::tick);
    }

    public static StartResult begin(CompanionEntity companion, ServerPlayer player, JsonObject args) {
        String kind = string(args, "kind", "explore");
        String target = string(args, "target", "*").toLowerCase(Locale.ROOT);
        int count = Mth.clamp(integer(args, "count", 1), 1, 256);
        double radius = Mth.clamp(number(args, "radius", 24.0D), 2.0D, 48.0D);
        String taskId = string(args, "task_id", UUID.randomUUID().toString());
        boolean returnToPlayer = bool(args, "return_to_player", false);
        boolean playerDirected = bool(args, "player_directed", false);

        if (!switch (kind) {
            case "collect_blocks", "collect_drops", "explore", "travel", "follow", "guard", "craft", "smelt", "place", "build", "farm", "store" -> true;
            default -> false;
        }) {
            return new StartResult(false, "未知持续技能 " + kind);
        }
        if ("collect_blocks".equals(kind) && !player.mayBuild()) {
            return new StartResult(false, "玩家没有修改世界的权限");
        }
        BlockPos destination = null;
        if ("travel".equals(kind)) {
            if (!args.has("x") || !args.has("y") || !args.has("z")
                || !args.get("x").isJsonPrimitive() || !args.get("y").isJsonPrimitive()
                || !args.get("z").isJsonPrimitive()) {
                return new StartResult(false, "前往地点需要有效的 x/y/z 坐标");
            }
            destination = BlockPos.containing(
                args.get("x").getAsDouble(), args.get("y").getAsDouble(), args.get("z").getAsDouble()
            );
        }

        SkillTask previous = ACTIVE.remove(companion.getUUID());
        if (previous != null) {
            report(companion, player, previous, "cancelled", "被新的高优先级任务替换");
        }
        companion.cancelMining();
        companion.roamFreely();
        SkillTask task = new SkillTask(
            companion.getUUID(), player.getUUID(), taskId, kind, target, count, radius,
            returnToPlayer, playerDirected, companion.blockPosition(), companion.tickCount
        );
        task.progress = Mth.clamp(integer(args, "resume_progress", 0), 0, count);
        task.lastPosition = companion.blockPosition();
        task.destination = destination;
        if ("explore".equals(kind)) {
            task.targetCount = Math.max(count, Mth.ceil(radius));
        }
        ACTIVE.put(companion.getUUID(), task);
        report(companion, player, task, "starting", "技能控制器已接管连续执行");
        return new StartResult(true, "已启动持续技能：" + describe(task));
    }

    public static StartResult cancel(CompanionEntity companion, ServerPlayer player, String reason) {
        SkillTask task = ACTIVE.remove(companion.getUUID());
        companion.cancelMining();
        companion.getNavigation().stop();
        companion.roamFreely();
        if (task == null) {
            return new StartResult(true, "当前没有持续技能");
        }
        report(companion, player, task, "cancelled", reason);
        return new StartResult(true, "已取消持续技能：" + describe(task));
    }

    public static JsonObject snapshot(UUID companionId) {
        SkillTask task = ACTIVE.get(companionId);
        if (task == null) {
            return null;
        }
        JsonObject json = baseStatus(task, "running", task.detail);
        json.addProperty("elapsed_ticks", Math.max(0, task.lastTick - task.startedTick));
        json.addProperty("stalled_ticks", Math.max(0, task.lastTick - task.lastProgressTick));
        return json;
    }

    private static void tick(MinecraftServer server) {
        long tick = server.getTickCount();
        if (tick % 5 != 0 || ACTIVE.isEmpty()) {
            return;
        }
        for (SkillTask task : ACTIVE.values().toArray(SkillTask[]::new)) {
            ServerPlayer player = server.getPlayerList().getPlayer(task.playerId);
            if (player == null || !(player.serverLevel().getEntity(task.companionId) instanceof CompanionEntity companion)
                || !companion.isAlive()) {
                ACTIVE.remove(task.companionId);
                continue;
            }
            task.lastTick = tick;
            try {
                tickTask(companion, player, task, tick);
            } catch (RuntimeException error) {
                finish(companion, player, task, "failed", "技能执行异常：" + error.getClass().getSimpleName());
            }
        }
    }

    private static void tickTask(CompanionEntity companion, ServerPlayer player, SkillTask task, long tick) {
        BlockPos currentPosition = companion.blockPosition();
        if (!currentPosition.equals(task.lastPosition)) {
            task.lastPosition = currentPosition;
            task.lastMotionTick = tick;
        } else if (!companion.getNavigation().isDone() && !companion.isMining()
            && tick - task.lastMotionTick >= 80L) {
            companion.getNavigation().stop();
            task.failures++;
            task.emptyScans++;
            task.lastMotionTick = tick;
            task.detail = "路线受阻，正在换一个方向重新规划";
            if ("travel".equals(task.kind) && task.destination != null) {
                companion.getNavigation().moveTo(
                    task.destination.getX() + 0.5D, task.destination.getY(), task.destination.getZ() + 0.5D, 1.05D
                );
            } else {
                moveSearchPattern(companion, task);
            }
            periodicReport(companion, player, task, "waiting", task.detail, tick, true);
            return;
        }
        if (companion.getHealth() <= Math.max(4.0F, companion.getMaxHealth() * 0.25F)) {
            task.detail = "生命值过低，暂时靠近玩家避险";
            companion.follow(player);
            periodicReport(companion, player, task, "waiting", task.detail, tick);
            return;
        }
        switch (task.kind) {
            case "collect_blocks" -> tickCollectBlocks(companion, player, task, tick);
            case "collect_drops" -> tickCollectDrops(companion, player, task, tick);
            case "explore" -> tickExplore(companion, player, task, tick);
            case "travel" -> tickTravel(companion, player, task, tick);
            case "follow" -> tickFollow(companion, player, task, tick);
            case "guard" -> tickGuard(companion, player, task, tick);
            case "craft" -> tickCraft(companion, player, task);
            case "smelt" -> tickSmelt(companion, player, task, tick);
            case "place" -> tickPlaceUtility(companion, player, task, tick);
            case "build" -> tickBuild(companion, player, task);
            case "farm" -> tickFarm(companion, player, task, tick);
            case "store" -> tickStore(companion, player, task, tick);
            default -> finish(companion, player, task, "failed", "不支持的技能类型");
        }
    }

    private static void tickCollectBlocks(CompanionEntity companion, ServerPlayer player, SkillTask task, long tick) {
        collectNearbyDrops(companion, task, 4.5D, false, false);
        if (task.pendingBlock != null) {
            if (companion.isMining()) {
                task.detail = "正在采集 " + task.pendingBlock.toShortString();
                periodicReport(companion, player, task, "running", task.detail, tick);
                return;
            }
            BlockState after = companion.level().getBlockState(task.pendingBlock);
            if (!matches(after, task.target)) {
                task.progress++;
                task.lastProgressTick = tick;
                task.emptyScans = 0;
                task.detail = "已采集 " + task.progress + "/" + task.targetCount;
                periodicReport(companion, player, task, "running", task.detail, tick, true);
            } else {
                task.failures++;
                task.detail = "目标未被破坏，重新规划接近路线";
            }
            task.pendingBlock = null;
        }
        if (task.progress >= task.targetCount) {
            collectNearbyDrops(companion, task, 6.0D, false, false);
            finish(companion, player, task, "completed", "完成采集，共处理 " + task.progress + " 个目标方块");
            return;
        }

        BlockPos target = findNearestBlock(companion, task.target, Math.min(14, Mth.floor(task.radius)));
        if (target == null) {
            task.emptyScans++;
            task.detail = "附近暂未发现 " + task.target + "，扩大路线继续搜索";
            if (task.emptyScans % 4 == 0) {
                moveSearchPattern(companion, task);
            }
            if (tick - task.lastProgressTick > 1600L) {
                finish(companion, player, task, "failed", "持续搜索仍未找到足够的 " + task.target);
            } else {
                periodicReport(companion, player, task, "waiting", task.detail, tick);
            }
            return;
        }

        double distance = companion.distanceToSqr(Vec3.atCenterOf(target));
        if (distance > 42.0D) {
            companion.getNavigation().moveTo(target.getX() + 0.5D, target.getY(), target.getZ() + 0.5D, 1.05D);
            task.detail = "正在前往 " + target.toShortString();
            periodicReport(companion, player, task, "running", task.detail, tick);
            return;
        }
        equipBestMiningTool(companion, companion.level().getBlockState(target));
        companion.startMining(target, true);
        task.pendingBlock = target.immutable();
        task.detail = "开始采集 " + BuiltInRegistries.BLOCK.getKey(companion.level().getBlockState(target).getBlock());
    }

    private static void tickCollectDrops(CompanionEntity companion, ServerPlayer player, SkillTask task, long tick) {
        int moved = collectNearbyDrops(companion, task, 2.5D, true, true);
        if (moved > 0) {
            task.lastProgressTick = tick;
            task.detail = "已捡取 " + task.progress + "/" + task.targetCount;
        }
        if (task.progress >= task.targetCount) {
            finish(companion, player, task, "completed", "完成拾取，共获得 " + task.progress + " 个物品");
            return;
        }
        ItemEntity target = companion.level().getEntitiesOfClass(
            ItemEntity.class,
            companion.getBoundingBox().inflate(Math.min(24.0D, task.radius)),
            entity -> entity.isAlive() && itemMatches(entity.getItem(), task.target)
        ).stream().min(Comparator.comparingDouble(companion::distanceToSqr)).orElse(null);
        if (target != null) {
            companion.getNavigation().moveTo(target, 1.1D);
            task.detail = "正在接近掉落物 " + target.getItem().getHoverName().getString();
            periodicReport(companion, player, task, "running", task.detail, tick);
            return;
        }
        if (task.progress > 0 && tick - task.lastProgressTick > 100L) {
            finish(companion, player, task, "completed", "已捡完当前可见目标，共 " + task.progress + " 个");
        } else if (tick - task.startedTick > 500L) {
            finish(companion, player, task, "failed", "搜索范围内没有找到匹配的掉落物");
        } else {
            task.detail = "等待或搜索匹配的掉落物";
            periodicReport(companion, player, task, "waiting", task.detail, tick);
        }
    }

    private static void tickExplore(CompanionEntity companion, ServerPlayer player, SkillTask task, long tick) {
        double travelled = Math.sqrt(task.origin.distSqr(companion.blockPosition()));
        task.progress = Math.max(task.progress, Mth.floor(travelled));
        if (task.progress >= task.targetCount || tick - task.startedTick > 1200L) {
            finish(companion, player, task, "completed", "完成探索，最远离出发点约 " + task.progress + " 格");
            return;
        }
        if (companion.getNavigation().isDone() || tick - task.lastNavigationTick > 160L) {
            moveSearchPattern(companion, task);
            task.lastNavigationTick = tick;
        }
        task.detail = "探索进度 " + task.progress + "/" + task.targetCount + " 格";
        periodicReport(companion, player, task, "running", task.detail, tick);
    }

    private static void tickTravel(CompanionEntity companion, ServerPlayer player, SkillTask task, long tick) {
        if (task.destination == null) {
            finish(companion, player, task, "failed", "记住的目标坐标已经丢失");
            return;
        }
        double distance = Math.sqrt(companion.distanceToSqr(Vec3.atCenterOf(task.destination)));
        task.progress = distance <= 2.5D ? 1 : 0;
        if (distance <= 2.5D) {
            finish(companion, player, task, "completed", "已抵达 " + task.target + " 附近");
            return;
        }
        if (tick - task.startedTick > 3600L) {
            finish(companion, player, task, "failed", "前往 " + task.target + " 超时，剩余约 "
                + Math.round(distance) + " 格");
            return;
        }
        if (companion.getNavigation().isDone() || tick - task.lastNavigationTick >= 80L) {
            companion.getNavigation().moveTo(
                task.destination.getX() + 0.5D, task.destination.getY(), task.destination.getZ() + 0.5D, 1.05D
            );
            task.lastNavigationTick = tick;
        }
        task.detail = "正在前往 " + task.target + "，剩余约 " + Math.round(distance) + " 格";
        periodicReport(companion, player, task, "running", task.detail, tick);
    }

    private static void tickFollow(CompanionEntity companion, ServerPlayer player, SkillTask task, long tick) {
        companion.follow(player);
        task.detail = "持续跟随玩家，当前距离 " + String.format(Locale.ROOT, "%.1f", companion.distanceTo(player)) + " 格";
        periodicReport(companion, player, task, "running", task.detail, tick);
    }

    private static void tickGuard(CompanionEntity companion, ServerPlayer player, SkillTask task, long tick) {
        Monster hostile = companion.level().getEntitiesOfClass(
            Monster.class, player.getBoundingBox().inflate(Math.min(16.0D, task.radius)), entity -> entity.isAlive()
        ).stream().min(Comparator.comparingDouble(player::distanceToSqr)).orElse(null);
        if (hostile != null) {
            companion.setTarget(hostile);
            task.detail = "正在拦截 " + hostile.getName().getString();
            task.lastProgressTick = tick;
        } else {
            companion.follow(player);
            task.detail = "守卫中，当前未发现敌对生物";
        }
        periodicReport(companion, player, task, "running", task.detail, tick);
    }

    private static void tickCraft(CompanionEntity companion, ServerPlayer player, SkillTask task) {
        JsonObject args = new JsonObject();
        args.addProperty("item", task.target);
        args.addProperty("batches", Math.min(8, task.targetCount - task.progress));
        AdvancedActions.Result result = AdvancedActions.execute("craft_item", args, companion, player);
        if (result != null && result.success()) {
            task.progress += Math.max(1, result.affected());
            task.lastProgressTick = task.lastTick;
            if (task.progress >= task.targetCount) {
                finish(companion, player, task, "completed", result.detail());
            } else {
                periodicReport(companion, player, task, "running", result.detail(), task.lastTick, true);
            }
        } else {
            finish(companion, player, task, "failed", result == null ? "无法调用合成技能" : result.detail());
        }
    }

    private static void tickPlaceUtility(
        CompanionEntity companion, ServerPlayer player, SkillTask task, long tick
    ) {
        if (!player.mayBuild()) {
            finish(companion, player, task, "failed", "玩家没有修改世界的权限");
            return;
        }
        BlockPos center = companion.blockPosition();
        int observeRadius = Math.min(8, Mth.floor(task.radius));
        for (int y = -2; y <= 2; y++) {
            for (int x = -observeRadius; x <= observeRadius; x++) {
                for (int z = -observeRadius; z <= observeRadius; z++) {
                    BlockState state = companion.level().getBlockState(center.offset(x, y, z));
                    if (BuiltInRegistries.BLOCK.getKey(state.getBlock()).toString().equals(task.target)) {
                        task.progress = task.targetCount;
                        finish(companion, player, task, "completed", "目标设施已经存在于附近，无需重复放置");
                        return;
                    }
                }
            }
        }

        int slot = findInventorySlot(companion, stack ->
            BuiltInRegistries.ITEM.getKey(stack.getItem()).toString().equals(task.target)
                && stack.getItem() instanceof BlockItem blockItem
                && isPlaceableUtility(blockItem.getBlock().defaultBlockState())
        );
        if (slot < 0) {
            finish(companion, player, task, "failed", "背包中没有可放置的目标设施 " + task.target);
            return;
        }
        BlockItem blockItem = (BlockItem) companion.getCompanionInventory().getItem(slot).getItem();
        BlockState placed = blockItem.getBlock().defaultBlockState();
        BlockPos target = null;
        double nearest = Double.MAX_VALUE;
        for (int x = -3; x <= 3; x++) {
            for (int z = -3; z <= 3; z++) {
                if (x == 0 && z == 0) continue;
                BlockPos candidate = center.offset(x, 0, z);
                if (!companion.level().getBlockState(candidate).canBeReplaced()
                    || companion.level().getBlockState(candidate.below()).canBeReplaced()
                    || !placed.canSurvive(companion.level(), candidate)
                    || !companion.level().getEntities(companion, new AABB(candidate)).isEmpty()) {
                    continue;
                }
                double distance = companion.distanceToSqr(candidate.getCenter());
                if (distance < nearest) {
                    nearest = distance;
                    target = candidate.immutable();
                }
            }
        }
        if (target == null) {
            if (tick - task.startedTick > 400L) {
                finish(companion, player, task, "failed", "附近没有找到可安全放置设施的地面");
            } else {
                moveSearchPattern(companion, task);
                periodicReport(companion, player, task, "waiting", "正在寻找安全的设施放置位置", tick);
            }
            return;
        }
        if (!companion.level().setBlock(target, placed, 3)) {
            finish(companion, player, task, "failed", "世界拒绝了设施放置");
            return;
        }
        companion.getCompanionInventory().getItem(slot).shrink(1);
        companion.getCompanionInventory().setChanged();
        task.progress = task.targetCount;
        task.lastProgressTick = tick;
        finish(companion, player, task, "completed", "已放置 " + task.target + " @ " + target.toShortString());
    }

    private static boolean isPlaceableUtility(BlockState state) {
        return state.is(Blocks.CRAFTING_TABLE)
            || state.is(Blocks.FURNACE)
            || state.is(Blocks.BLAST_FURNACE)
            || state.is(Blocks.SMOKER)
            || state.is(Blocks.CHEST)
            || state.is(Blocks.BARREL);
    }

    private static void equipBestMiningTool(CompanionEntity companion, BlockState state) {
        ItemStack current = companion.getMainHandItem();
        double bestScore = miningToolScore(current, state);
        int bestSlot = -1;
        for (int slot = 0; slot < companion.getCompanionInventory().getContainerSize(); slot++) {
            ItemStack candidate = companion.getCompanionInventory().getItem(slot);
            double score = miningToolScore(candidate, state);
            if (score > bestScore) {
                bestScore = score;
                bestSlot = slot;
            }
        }
        if (bestSlot < 0) {
            return;
        }
        ItemStack selected = companion.getCompanionInventory().getItem(bestSlot).copy();
        companion.getCompanionInventory().setItem(bestSlot, current.copy());
        companion.setItemSlot(EquipmentSlot.MAINHAND, selected);
        companion.getCompanionInventory().setChanged();
    }

    private static double miningToolScore(ItemStack stack, BlockState state) {
        if (stack.isEmpty()) {
            return 1.0D;
        }
        double correctToolBonus = stack.isCorrectToolForDrops(state) ? 1000.0D : 0.0D;
        double durability = stack.isDamageableItem()
            ? (stack.getMaxDamage() - stack.getDamageValue()) / (double) Math.max(1, stack.getMaxDamage())
            : 0.0D;
        return correctToolBonus + stack.getDestroySpeed(state) * 10.0D + durability;
    }

    private static void tickSmelt(CompanionEntity companion, ServerPlayer player, SkillTask task, long tick) {
        AbstractFurnaceBlockEntity furnace = null;
        BlockPos furnacePos = null;
        double nearest = Double.MAX_VALUE;
        BlockPos center = companion.blockPosition();
        int radius = Math.min(12, Mth.floor(task.radius));
        for (int y = -3; y <= 3; y++) {
            for (int x = -radius; x <= radius; x++) {
                for (int z = -radius; z <= radius; z++) {
                    BlockPos pos = center.offset(x, y, z);
                    if (!(companion.level().getBlockEntity(pos) instanceof AbstractFurnaceBlockEntity candidate)) {
                        continue;
                    }
                    double distance = companion.distanceToSqr(Vec3.atCenterOf(pos));
                    if (distance < nearest) {
                        nearest = distance;
                        furnace = candidate;
                        furnacePos = pos.immutable();
                    }
                }
            }
        }
        if (furnace == null || furnacePos == null) {
            if (tick - task.startedTick > 600L) {
                finish(companion, player, task, "failed", "搜索范围内没有找到熔炉、高炉或烟熏炉");
            } else {
                moveSearchPattern(companion, task);
                periodicReport(companion, player, task, "waiting", "正在寻找可用熔炉", tick);
            }
            return;
        }
        if (nearest > 30.0D) {
            companion.getNavigation().moveTo(
                furnacePos.getX() + 0.5D, furnacePos.getY(), furnacePos.getZ() + 0.5D, 1.0D
            );
            periodicReport(companion, player, task, "running", "正在前往熔炉", tick);
            return;
        }
        AbstractFurnaceBlockEntity selectedFurnace = furnace;

        ItemStack output = furnace.getItem(2);
        if (!output.isEmpty()) {
            int before = output.getCount();
            JsonObject collect = positionArgs(furnacePos);
            collect.addProperty("mode", "collect_output");
            collect.addProperty("inventory_slot", 0);
            AdvancedActions.Result result = AdvancedActions.execute("use_furnace", collect, companion, player);
            int moved = before - furnace.getItem(2).getCount();
            if (result != null && result.success() && moved > 0) {
                task.progress += moved;
                task.lastProgressTick = tick;
                periodicReport(companion, player, task, "running", result.detail(), tick, true);
                if (task.progress >= task.targetCount) {
                    finish(companion, player, task, "completed", "完成熔炼并收取 " + task.progress + " 个产物");
                }
                return;
            }
        }

        if (furnace.getItem(0).isEmpty()) {
            int inputSlot = findInventorySlot(companion, stack -> itemMatches(stack, task.target)
                && selectedFurnace.canPlaceItem(0, stack));
            if (inputSlot >= 0) {
                JsonObject load = positionArgs(furnacePos);
                load.addProperty("mode", "load_input");
                load.addProperty("inventory_slot", inputSlot);
                AdvancedActions.Result result = AdvancedActions.execute("use_furnace", load, companion, player);
                if (result == null || !result.success()) {
                    finish(companion, player, task, "failed", result == null ? "无法装入熔炼原料" : result.detail());
                    return;
                }
                periodicReport(companion, player, task, "running", result.detail(), tick, true);
            } else if (task.progress == 0) {
                finish(companion, player, task, "failed", "背包里没有匹配且可熔炼的原料 " + task.target);
                return;
            }
        }

        if (furnace.getItem(1).isEmpty()) {
            int fuelSlot = findInventorySlot(companion, stack -> selectedFurnace.canPlaceItem(1, stack));
            if (fuelSlot < 0) {
                periodicReport(companion, player, task, "waiting", "熔炉缺少燃料，需要先取得煤炭或其他燃料", tick, true);
                if (tick - task.lastProgressTick > 1200L) {
                    finish(companion, player, task, "failed", "等待燃料超时");
                }
                return;
            }
            JsonObject fuel = positionArgs(furnacePos);
            fuel.addProperty("mode", "load_fuel");
            fuel.addProperty("inventory_slot", fuelSlot);
            AdvancedActions.Result result = AdvancedActions.execute("use_furnace", fuel, companion, player);
            if (result == null || !result.success()) {
                finish(companion, player, task, "failed", result == null ? "无法装入燃料" : result.detail());
                return;
            }
            periodicReport(companion, player, task, "running", result.detail(), tick, true);
        }
        periodicReport(companion, player, task, "waiting", "熔炉工作中，等待产物", tick);
        if (tick - task.lastProgressTick > 2400L) {
            finish(companion, player, task, "failed", "熔炉长时间没有产生可收取物品");
        }
    }

    private static void tickBuild(CompanionEntity companion, ServerPlayer player, SkillTask task) {
        String blueprint = switch (task.target) {
            case "marker", "wall", "floor", "shelter" -> task.target;
            default -> "shelter";
        };
        AdvancedActions.Result last = null;
        for (int slot = 0; slot < companion.getCompanionInventory().getContainerSize(); slot++) {
            ItemStack material = companion.getCompanionInventory().getItem(slot);
            if (!(material.getItem() instanceof BlockItem)) {
                continue;
            }
            JsonObject args = new JsonObject();
            BlockPos anchor = companion.blockPosition().relative(companion.getDirection(), 2);
            args.addProperty("blueprint", blueprint);
            args.addProperty("x", anchor.getX());
            args.addProperty("y", anchor.getY());
            args.addProperty("z", anchor.getZ());
            args.addProperty("material_slot", slot);
            args.addProperty("size", Mth.clamp(task.targetCount, 1, 5));
            last = AdvancedActions.execute("build_blueprint", args, companion, player);
            if (last != null && last.success()) {
                task.progress = task.targetCount;
                finish(companion, player, task, "completed", last.detail());
                return;
            }
        }
        finish(companion, player, task, "failed", last == null ? "背包里没有可用建材" : last.detail());
    }

    private static void tickFarm(CompanionEntity companion, ServerPlayer player, SkillTask task, long tick) {
        BlockPos center = companion.blockPosition();
        BlockPos cropPos = null;
        double bestDistance = Double.MAX_VALUE;
        int radius = Math.min(12, Mth.floor(task.radius));
        for (int y = -3; y <= 3; y++) {
            for (int x = -radius; x <= radius; x++) {
                for (int z = -radius; z <= radius; z++) {
                    BlockPos pos = center.offset(x, y, z);
                    BlockState state = companion.level().getBlockState(pos);
                    if (!(state.getBlock() instanceof CropBlock crop) || !crop.isMaxAge(state)) {
                        continue;
                    }
                    double distance = companion.distanceToSqr(Vec3.atCenterOf(pos));
                    if (distance < bestDistance) {
                        bestDistance = distance;
                        cropPos = pos.immutable();
                    }
                }
            }
        }
        if (cropPos == null) {
            if (task.progress > 0 || tick - task.startedTick > 500L) {
                String status = task.progress > 0 ? "completed" : "failed";
                finish(companion, player, task, status, task.progress > 0
                    ? "已收割并补种当前所有成熟作物" : "搜索范围内没有成熟作物");
            } else {
                periodicReport(companion, player, task, "waiting", "等待附近作物成熟", tick);
            }
            return;
        }
        if (bestDistance > 30.0D) {
            companion.getNavigation().moveTo(cropPos.getX() + 0.5D, cropPos.getY(), cropPos.getZ() + 0.5D, 1.0D);
            periodicReport(companion, player, task, "running", "正在走向成熟作物", tick);
            return;
        }
        JsonObject args = positionArgs(cropPos);
        AdvancedActions.Result result = AdvancedActions.execute("farm_block", args, companion, player);
        if (result != null && result.success()) {
            task.progress++;
            task.lastProgressTick = tick;
            periodicReport(companion, player, task, "running", result.detail(), tick, true);
            if (task.progress >= task.targetCount) {
                finish(companion, player, task, "completed", "完成农耕任务，共处理 " + task.progress + " 处作物");
            }
        } else {
            task.failures++;
        }
    }

    private static void tickStore(CompanionEntity companion, ServerPlayer player, SkillTask task, long tick) {
        BlockPos center = companion.blockPosition();
        BlockPos containerPos = null;
        double nearest = Double.MAX_VALUE;
        int radius = Math.min(12, Mth.floor(task.radius));
        for (int y = -3; y <= 3; y++) {
            for (int x = -radius; x <= radius; x++) {
                for (int z = -radius; z <= radius; z++) {
                    BlockPos pos = center.offset(x, y, z);
                    BlockEntity blockEntity = companion.level().getBlockEntity(pos);
                    if (!(blockEntity instanceof Container) || blockEntity instanceof AbstractFurnaceBlockEntity) {
                        continue;
                    }
                    double distance = companion.distanceToSqr(Vec3.atCenterOf(pos));
                    if (distance < nearest) {
                        nearest = distance;
                        containerPos = pos.immutable();
                    }
                }
            }
        }
        if (containerPos == null) {
            if (tick - task.startedTick > 500L) {
                finish(companion, player, task, "failed", "搜索范围内没有找到可存取容器");
            } else {
                moveSearchPattern(companion, task);
                periodicReport(companion, player, task, "waiting", "正在寻找附近容器", tick);
            }
            return;
        }
        if (nearest > 30.0D) {
            companion.getNavigation().moveTo(containerPos.getX() + 0.5D, containerPos.getY(), containerPos.getZ() + 0.5D, 1.0D);
            periodicReport(companion, player, task, "running", "正在前往容器", tick);
            return;
        }
        int sourceSlot = -1;
        for (int slot = 0; slot < companion.getCompanionInventory().getContainerSize(); slot++) {
            ItemStack stack = companion.getCompanionInventory().getItem(slot);
            if (!stack.isEmpty() && itemMatches(stack, task.target)) {
                sourceSlot = slot;
                break;
            }
        }
        if (sourceSlot < 0) {
            finish(companion, player, task, "completed", "匹配物资已经全部存入容器，共转移 " + task.progress + " 个");
            return;
        }
        ItemStack source = companion.getCompanionInventory().getItem(sourceSlot);
        int before = source.getCount();
        JsonObject args = positionArgs(containerPos);
        args.addProperty("mode", "deposit");
        args.addProperty("slot", sourceSlot);
        args.addProperty("count", Math.min(64, before));
        AdvancedActions.Result result = AdvancedActions.execute("transfer_container", args, companion, player);
        int moved = before - source.getCount();
        if (result != null && result.success() && moved > 0) {
            task.progress += moved;
            task.lastProgressTick = tick;
            periodicReport(companion, player, task, "running", result.detail(), tick, true);
        } else {
            finish(companion, player, task, "failed", result == null ? "容器转移失败" : result.detail());
        }
    }

    private static BlockPos findNearestBlock(CompanionEntity companion, String target, int scanRadius) {
        BlockPos center = companion.blockPosition();
        BlockPos best = null;
        double bestDistance = Double.MAX_VALUE;
        int vertical = Math.min(8, scanRadius);
        for (int y = -vertical; y <= vertical; y++) {
            for (int x = -scanRadius; x <= scanRadius; x++) {
                for (int z = -scanRadius; z <= scanRadius; z++) {
                    BlockPos pos = center.offset(x, y, z);
                    BlockState state = companion.level().getBlockState(pos);
                    if (!matches(state, target) || state.getDestroySpeed(companion.level(), pos) < 0.0F) {
                        continue;
                    }
                    double distance = companion.distanceToSqr(Vec3.atCenterOf(pos));
                    if (distance < bestDistance) {
                        best = pos.immutable();
                        bestDistance = distance;
                    }
                }
            }
        }
        return best;
    }

    private static boolean matches(BlockState state, String target) {
        if (!CompanionEntity.isMineable(state, true) || state.isAir()) {
            return false;
        }
        if (target.isBlank() || "*".equals(target)) {
            return true;
        }
        String id = BuiltInRegistries.BLOCK.getKey(state.getBlock()).toString().toLowerCase(Locale.ROOT);
        String normalized = target.toLowerCase(Locale.ROOT).replace("#", "");
        // Exact match or namespace-suffix match. Substring match is intentionally
        // avoided so `iron` no longer matches `iron_bars` / `iron_block`.
        if (id.equals(normalized) || id.endsWith(":" + normalized)) {
            return true;
        }
        // A small allowlist of semantic aliases: target=iron_ore should also
        // match deepslate_ore variants, and target=_log should match any log.
        if (normalized.endsWith("_ore") && id.endsWith("_ore")) {
            String oreFamily = normalized.substring(0, normalized.length() - 4);
            return id.equals(oreFamily + "_ore") || id.equals(oreFamily + "_deepslate_ore")
                || id.endsWith(":" + oreFamily + "_ore") || id.endsWith(":" + oreFamily + "_deepslate_ore");
        }
        if (normalized.equals("_log") || normalized.equals("log")) {
            return id.endsWith("_log") && !id.contains("stripped");
        }
        if (normalized.equals("coal_ore")) {
            return id.equals("minecraft:coal_ore") || id.equals("minecraft:deepslate_coal_ore");
        }
        return false;
    }

    private static boolean itemMatches(ItemStack stack, String target) {
        if (target.isBlank() || "*".equals(target)) {
            return true;
        }
        String id = BuiltInRegistries.ITEM.getKey(stack.getItem()).toString().toLowerCase(Locale.ROOT);
        String normalized = target.toLowerCase(Locale.ROOT).replace("#", "");
        if (id.equals(normalized) || id.endsWith(":" + normalized)) {
            return true;
        }
        // Same ore-family alias as block matching, plus raw_ore → ingot chain.
        if (normalized.endsWith("_ore") && id.endsWith("_ore")) {
            String oreFamily = normalized.substring(0, normalized.length() - 4);
            return id.equals(oreFamily + "_ore") || id.equals(oreFamily + "_deepslate_ore")
                || id.endsWith(":" + oreFamily + "_ore") || id.endsWith(":" + oreFamily + "_deepslate_ore");
        }
        if (normalized.equals("iron")) {
            return id.equals("minecraft:iron_ingot") || id.equals("minecraft:raw_iron")
                || id.equals("minecraft:iron_ore") || id.equals("minecraft:deepslate_iron_ore");
        }
        if (normalized.equals("gold")) {
            return id.equals("minecraft:gold_ingot") || id.equals("minecraft:raw_gold")
                || id.equals("minecraft:gold_ore") || id.equals("minecraft:deepslate_gold_ore");
        }
        return false;
    }

    private static int findInventorySlot(
        CompanionEntity companion,
        java.util.function.Predicate<ItemStack> predicate
    ) {
        for (int slot = 0; slot < companion.getCompanionInventory().getContainerSize(); slot++) {
            ItemStack stack = companion.getCompanionInventory().getItem(slot);
            if (!stack.isEmpty() && predicate.test(stack)) {
                return slot;
            }
        }
        return -1;
    }

    private static JsonObject positionArgs(BlockPos pos) {
        JsonObject args = new JsonObject();
        args.addProperty("x", pos.getX());
        args.addProperty("y", pos.getY());
        args.addProperty("z", pos.getZ());
        return args;
    }

    private static int collectNearbyDrops(
        CompanionEntity companion,
        SkillTask task,
        double radius,
        boolean requireTargetMatch,
        boolean countAsProgress
    ) {
        int movedTotal = 0;
        for (ItemEntity item : companion.level().getEntitiesOfClass(
            ItemEntity.class, companion.getBoundingBox().inflate(radius),
            entity -> entity.isAlive() && (!requireTargetMatch || itemMatches(entity.getItem(), task.target))
        )) {
            ItemStack source = item.getItem();
            int before = source.getCount();
            ItemStack remainder = companion.getCompanionInventory().addItem(source.copy());
            int moved = before - remainder.getCount();
            movedTotal += moved;
            task.collectedItems += moved;
            if (countAsProgress) {
                task.progress += moved;
            }
            if (remainder.isEmpty()) {
                item.discard();
            } else {
                item.setItem(remainder);
            }
            if (task.progress >= task.targetCount) {
                break;
            }
        }
        return movedTotal;
    }

    private static void moveSearchPattern(CompanionEntity companion, SkillTask task) {
        double angle = (task.emptyScans * 1.61803398875D + companion.getRandom().nextDouble()) * Math.PI * 2.0D;
        double step = Math.min(task.radius, 8.0D + (task.emptyScans % 4) * 4.0D);
        double x = task.origin.getX() + 0.5D + Math.cos(angle) * step;
        double z = task.origin.getZ() + 0.5D + Math.sin(angle) * step;
        companion.getNavigation().moveTo(x, companion.getY(), z, 1.0D);
    }

    private static void periodicReport(
        CompanionEntity companion, ServerPlayer player, SkillTask task,
        String status, String detail, long tick
    ) {
        periodicReport(companion, player, task, status, detail, tick, false);
    }

    private static void periodicReport(
        CompanionEntity companion, ServerPlayer player, SkillTask task,
        String status, String detail, long tick, boolean force
    ) {
        if (force || tick - task.lastReportTick >= 200L) {
            task.lastReportTick = tick;
            report(companion, player, task, status, detail);
        }
    }

    private static void finish(CompanionEntity companion, ServerPlayer player, SkillTask task, String status, String detail) {
        ACTIVE.remove(task.companionId);
        companion.cancelMining();
        companion.getNavigation().stop();
        if (task.returnToPlayer && "completed".equals(status)) {
            companion.roamFreely();
            companion.getNavigation().moveTo(player, 1.1D);
        } else if (!"follow".equals(task.kind) && !"guard".equals(task.kind)) {
            companion.roamFreely();
        }
        report(companion, player, task, status, detail);
    }

    private static void report(CompanionEntity companion, ServerPlayer player, SkillTask task, String status, String detail) {
        task.detail = detail;
        CompanionServiceClient.reportSkillStatus(companion, player, baseStatus(task, status, detail));
    }

    private static JsonObject baseStatus(SkillTask task, String status, String detail) {
        JsonObject json = new JsonObject();
        json.addProperty("task_id", task.taskId);
        json.addProperty("kind", task.kind);
        json.addProperty("target", task.target);
        json.addProperty("status", status);
        json.addProperty("progress", task.progress);
        json.addProperty("target_count", task.targetCount);
        json.addProperty("collected_items", task.collectedItems);
        json.addProperty("detail", detail);
        json.addProperty("failures", task.failures);
        return json;
    }

    private static String describe(SkillTask task) {
        return task.kind + "(" + task.target + ", " + task.targetCount + ")";
    }

    private static String string(JsonObject args, String key, String fallback) {
        return args.has(key) && args.get(key).isJsonPrimitive() ? args.get(key).getAsString() : fallback;
    }

    private static int integer(JsonObject args, String key, int fallback) {
        return args.has(key) && args.get(key).isJsonPrimitive() ? args.get(key).getAsInt() : fallback;
    }

    private static double number(JsonObject args, String key, double fallback) {
        return args.has(key) && args.get(key).isJsonPrimitive() ? args.get(key).getAsDouble() : fallback;
    }

    private static boolean bool(JsonObject args, String key, boolean fallback) {
        return args.has(key) && args.get(key).isJsonPrimitive() ? args.get(key).getAsBoolean() : fallback;
    }

    public record StartResult(boolean success, String detail) {
    }

    private static final class SkillTask {
        private final UUID companionId;
        private final UUID playerId;
        private final String taskId;
        private final String kind;
        private final String target;
        private int targetCount;
        private final double radius;
        private final boolean returnToPlayer;
        @SuppressWarnings("unused")
        private final boolean playerDirected;
        private final BlockPos origin;
        private final long startedTick;
        private long lastTick;
        private long lastProgressTick;
        private long lastReportTick;
        private long lastNavigationTick;
        private int progress;
        private int failures;
        private int emptyScans;
        private int collectedItems;
        private BlockPos pendingBlock;
        private BlockPos destination;
        private BlockPos lastPosition;
        private long lastMotionTick;
        private String detail = "准备执行";

        private SkillTask(
            UUID companionId, UUID playerId, String taskId, String kind, String target,
            int targetCount, double radius, boolean returnToPlayer, boolean playerDirected,
            BlockPos origin, long startedTick
        ) {
            this.companionId = companionId;
            this.playerId = playerId;
            this.taskId = taskId;
            this.kind = kind;
            this.target = target;
            this.targetCount = targetCount;
            this.radius = radius;
            this.returnToPlayer = returnToPlayer;
            this.playerDirected = playerDirected;
            this.origin = origin.immutable();
            this.startedTick = startedTick;
            this.lastTick = startedTick;
            this.lastProgressTick = startedTick;
            this.lastReportTick = startedTick - 200L;
            this.lastNavigationTick = startedTick;
            this.lastPosition = origin.immutable();
            this.lastMotionTick = startedTick;
        }
    }
}
