package dev.mcai.companion.service;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import dev.mcai.companion.McaiCompanionMod;
import dev.mcai.companion.entity.CompanionEntity;
import net.minecraft.core.BlockPos;
import net.minecraft.network.chat.Component;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.tags.BlockTags;
import net.minecraft.tags.ItemTags;
import net.minecraft.util.Mth;
import net.minecraft.world.entity.EquipmentSlot;
import net.minecraft.world.entity.LivingEntity;
import net.minecraft.world.entity.item.ItemEntity;
import net.minecraft.world.entity.monster.Monster;
import net.minecraft.world.item.BlockItem;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.Items;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.phys.AABB;

import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.UUID;
import java.util.function.Predicate;

public final class CompanionActionExecutor {
    private static final Set<String> ALLOWED = Set.of(
        "say", "follow_player", "stay", "move_to", "look_at_player",
        "pick_up_nearby", "drop_item", "equip", "unequip", "wander_nearby", "roam_freely",
        "attack_hostile", "mine_block", "place_block", "craft_basic",
        "sort_inventory", "transfer_container", "sort_container", "use_furnace", "consume_item", "equip_best",
        "farm_block", "interact_block", "sleep_nearby", "craft_item", "build_blueprint",
        "remember_waypoint", "go_to_waypoint", "explore_route", "begin_skill", "cancel_skill"
    );

    private CompanionActionExecutor() {
    }

    public static void apply(UUID companionId, UUID playerId, JsonObject decision, MinecraftServer server) {
        ServerPlayer player = server.getPlayerList().getPlayer(playerId);
        if (player == null || !(player.serverLevel().getEntity(companionId) instanceof CompanionEntity companion)) {
            return;
        }
        if (!decision.has("protocol_version") || decision.get("protocol_version").getAsInt() != 1) {
            McaiCompanionMod.LOGGER.warn("Rejected incompatible companion protocol response");
            return;
        }
        String reply = decision.has("reply") ? decision.get("reply").getAsString() : "……";
        if (!reply.isBlank()) {
            speak(companion, reply);
        }
        if (decision.has("warnings") && decision.get("warnings").isJsonArray()) {
            JsonArray warnings = decision.getAsJsonArray("warnings");
            for (int index = 0; index < Math.min(2, warnings.size()); index++) {
                if (warnings.get(index).isJsonPrimitive()) {
                    player.sendSystemMessage(Component.literal("[伙伴判断] " + warnings.get(index).getAsString()));
                }
            }
        }
        if (!decision.has("actions") || !decision.get("actions").isJsonArray()) {
            return;
        }

        JsonArray actions = decision.getAsJsonArray("actions");
        List<ActionOutcome> outcomes = new ArrayList<>();
        int count = Math.min(actions.size(), 4);
        for (int index = 0; index < count; index++) {
            if (!actions.get(index).isJsonObject()) {
                continue;
            }
            JsonObject action = actions.get(index).getAsJsonObject();
            String type = action.has("type") ? action.get("type").getAsString() : "";
            JsonObject args = action.has("args") && action.get("args").isJsonObject()
                ? action.getAsJsonObject("args") : new JsonObject();
            if (!ALLOWED.contains(type)) {
                outcomes.add(ActionOutcome.failed(type, "动作不在游戏白名单中", true));
                continue;
            }
            try {
                outcomes.add(execute(type, args, companion, player));
            } catch (RuntimeException error) {
                McaiCompanionMod.LOGGER.warn("Action {} failed", type, error);
                outcomes.add(ActionOutcome.failed(type, "执行时发生异常", true));
            }
        }

        JsonArray reported = new JsonArray();
        for (ActionOutcome outcome : outcomes) {
            if (outcome.visible()) {
                String symbol = outcome.success() ? "✓ " : "✗ ";
                player.sendSystemMessage(Component.literal("[伙伴行动] " + symbol + outcome.detail()));
            }
            if (outcome.reportable()) {
                reported.add(outcome.toJson());
            }
        }
        if (!reported.isEmpty()) {
            CompanionServiceClient.reportResults(companion, player, reported);
        }
    }

    private static ActionOutcome execute(
        String type,
        JsonObject args,
        CompanionEntity companion,
        ServerPlayer player
    ) {
        return switch (type) {
            case "say" -> {
                if (args.has("text")) {
                    speak(companion, args.get("text").getAsString());
                }
                yield ActionOutcome.ok(type, "已说话", false, false);
            }
            case "follow_player" -> {
                boolean playerDirected = args.has("_player_directed") && args.get("_player_directed").getAsBoolean();
                if (playerDirected) {
                    companion.follow(player);
                    yield ActionOutcome.pending(type, "按玩家要求开始持续跟随", true, true);
                }
                companion.roamFreely();
                companion.getNavigation().moveTo(player, 1.1D);
                yield ActionOutcome.pending(type, "暂时靠近玩家，但不锁定为持续跟随", true, true);
            }
            case "stay" -> {
                companion.stay();
                yield ActionOutcome.ok(type, "留在原地", true, true);
            }
            case "roam_freely" -> {
                companion.roamFreely();
                yield ActionOutcome.ok(type, "切换为自由活动", true, true);
            }
            case "move_to" -> {
                double tx = args.get("x").getAsDouble();
                double ty = args.get("y").getAsDouble();
                double tz = args.get("z").getAsDouble();
                companion.getNavigation().moveTo(tx, ty, tz, 1.0D);
                PendingActionTracker.trackMoveTo(companion, tx, ty, tz);
                yield ActionOutcome.pending(type, "开始移动", false, false);
            }
            case "look_at_player" -> {
                companion.getLookControl().setLookAt(player, 30.0F, 30.0F);
                PendingActionTracker.trackLookAt(companion);
                yield ActionOutcome.pending(type, "看向玩家", false, false);
            }
            case "pick_up_nearby" -> pickUpNearby(
                companion, args.has("radius") ? args.get("radius").getAsDouble() : 4.0D
            );
            case "drop_item" -> dropItem(companion, args);
            case "equip" -> equip(companion, args);
            case "unequip" -> unequip(companion, args);
            case "wander_nearby" -> {
                wanderNearby(companion, args);
                PendingActionTracker.trackWanderNearby(companion);
                yield ActionOutcome.pending(type, "开始在附近闲逛", false, false);
            }
            case "attack_hostile" -> attackHostile(companion, args);
            case "mine_block" -> mineBlock(companion, args, player);
            case "place_block" -> placeBlock(companion, args, player);
            case "craft_basic" -> craftBasic(companion, args);
            case "begin_skill" -> {
                CompanionSkillController.StartResult result = CompanionSkillController.begin(companion, player, args);
                yield result.success()
                    ? ActionOutcome.pending(type, result.detail(), true, false)
                    : ActionOutcome.failed(type, result.detail(), true);
            }
            case "cancel_skill" -> {
                CompanionSkillController.StartResult result = CompanionSkillController.cancel(
                    companion, player, "玩家或伙伴要求停止当前任务"
                );
                yield result.success()
                    ? ActionOutcome.ok(type, result.detail(), true, false)
                    : ActionOutcome.failed(type, result.detail(), true);
            }
            default -> {
                AdvancedActions.Result advanced = AdvancedActions.execute(type, args, companion, player);
                yield advanced == null
                    ? ActionOutcome.failed(type, "未知动作", true)
                    : new ActionOutcome(
                        type,
                        advanced.success(),
                        advanced.success() ? "completed" : "failed",
                        advanced.detail(),
                        true,
                        true
                    );
            }
        };
    }

    private static ActionOutcome pickUpNearby(CompanionEntity companion, double requestedRadius) {
        double radius = Mth.clamp(requestedRadius, 1.0D, 8.0D);
        int picked = 0;
        for (ItemEntity item : companion.level().getEntitiesOfClass(
            ItemEntity.class, companion.getBoundingBox().inflate(radius), entity -> entity.isAlive()
        )) {
            int before = item.getItem().getCount();
            ItemStack remainder = companion.getCompanionInventory().addItem(item.getItem().copy());
            picked += before - remainder.getCount();
            if (remainder.isEmpty()) {
                item.discard();
            } else {
                item.setItem(remainder);
            }
        }
        return picked > 0
            ? ActionOutcome.ok("pick_up_nearby", "捡起了 " + picked + " 个物品", true, true)
            : ActionOutcome.failed("pick_up_nearby", "附近没有可捡物品，或背包已满", true);
    }

    private static ActionOutcome dropItem(CompanionEntity companion, JsonObject args) {
        int slot = args.has("slot") ? args.get("slot").getAsInt() : -1;
        int count = args.has("count") ? args.get("count").getAsInt() : 1;
        if (slot < 0 || slot >= companion.getCompanionInventory().getContainerSize() || count <= 0) {
            return ActionOutcome.failed("drop_item", "背包槽位或数量无效", true);
        }
        ItemStack dropped = companion.getCompanionInventory().removeItem(slot, count);
        if (dropped.isEmpty()) {
            return ActionOutcome.failed("drop_item", "指定背包槽位是空的", true);
        }
        companion.spawnAtLocation(dropped);
        return ActionOutcome.ok("drop_item", "放下了 " + dropped.getCount() + " 个 " + dropped.getHoverName().getString(), true, true);
    }

    private static ActionOutcome equip(CompanionEntity companion, JsonObject args) {
        int inventorySlot = args.get("inventory_slot").getAsInt();
        EquipmentSlot equipmentSlot = parseSlot(args.get("slot").getAsString());
        if (inventorySlot < 0 || inventorySlot >= companion.getCompanionInventory().getContainerSize()) {
            return ActionOutcome.failed("equip", "装备来源槽位无效", true);
        }
        ItemStack candidate = companion.getCompanionInventory().getItem(inventorySlot);
        if (candidate.isEmpty()) {
            return ActionOutcome.failed("equip", "装备来源槽位是空的", true);
        }
        if (!companion.getItemBySlot(equipmentSlot).isEmpty()) {
            return ActionOutcome.failed("equip", "目标装备位已经有物品", true);
        }
        companion.setItemSlot(equipmentSlot, candidate.copy());
        companion.getCompanionInventory().setItem(inventorySlot, ItemStack.EMPTY);
        return ActionOutcome.ok("equip", "装备了 " + candidate.getHoverName().getString(), true, true);
    }

    private static ActionOutcome unequip(CompanionEntity companion, JsonObject args) {
        EquipmentSlot equipmentSlot = parseSlot(args.get("slot").getAsString());
        ItemStack equipped = companion.getItemBySlot(equipmentSlot);
        if (equipped.isEmpty()) {
            return ActionOutcome.failed("unequip", "目标装备位是空的", true);
        }
        ItemStack remainder = companion.getCompanionInventory().addItem(equipped.copy());
        companion.setItemSlot(equipmentSlot, remainder);
        return remainder.isEmpty()
            ? ActionOutcome.ok("unequip", "收起了 " + equipped.getHoverName().getString(), true, true)
            : ActionOutcome.failed("unequip", "背包已满，无法收起装备", true);
    }

    private static EquipmentSlot parseSlot(String name) {
        return EquipmentSlot.valueOf(name.toUpperCase(Locale.ROOT));
    }

    private static void wanderNearby(CompanionEntity companion, JsonObject args) {
        double radius = args.has("radius") ? Mth.clamp(args.get("radius").getAsDouble(), 1.0D, 16.0D) : 6.0D;
        double angle = companion.getRandom().nextDouble() * Math.PI * 2.0D;
        companion.getNavigation().moveTo(
            companion.getX() + Math.cos(angle) * radius,
            companion.getY(),
            companion.getZ() + Math.sin(angle) * radius,
            0.8D
        );
    }

    private static ActionOutcome attackHostile(CompanionEntity companion, JsonObject args) {
        double radius = args.has("radius") ? Mth.clamp(args.get("radius").getAsDouble(), 2.0D, 12.0D) : 8.0D;
        Monster target = companion.level().getEntitiesOfClass(
            Monster.class, companion.getBoundingBox().inflate(radius), entity -> entity.isAlive()
        ).stream().min(Comparator.comparingDouble(companion::distanceToSqr)).orElse(null);
        if (target == null) {
            return ActionOutcome.failed("attack_hostile", "附近没有可攻击的敌怪", true);
        }
        companion.setTarget(target);
        PendingActionTracker.trackAttack(companion, target);
        return ActionOutcome.pending("attack_hostile", "开始攻击 " + target.getName().getString(), true, true);
    }

    private static ActionOutcome mineBlock(CompanionEntity companion, JsonObject args, ServerPlayer player) {
        if (!player.mayBuild()) {
            return ActionOutcome.failed("mine_block", "当前玩家没有修改世界的权限", true);
        }
        BlockPos target = BlockPos.containing(
            args.get("x").getAsDouble(), args.get("y").getAsDouble(), args.get("z").getAsDouble()
        );
        BlockState state = companion.level().getBlockState(target);
        boolean playerDirected = args.has("_player_directed") && args.get("_player_directed").getAsBoolean();
        if (companion.distanceToSqr(target.getCenter()) > 64.0D) {
            return ActionOutcome.failed("mine_block", "采集目标距离超过 8 格", true);
        }
        if (!CompanionEntity.isMineable(state, playerDirected)
            || state.getDestroySpeed(companion.level(), target) < 0.0F) {
            return ActionOutcome.failed("mine_block", "目标为空气或不可破坏方块", true);
        }
        companion.startMining(target, playerDirected);
        PendingActionTracker.trackMine(companion, target);
        return ActionOutcome.pending(
            "mine_block",
            "开始采集 " + state.getBlock().getName().getString() + " @ " + target.toShortString(),
            true,
            true
        );
    }

    private static ActionOutcome placeBlock(CompanionEntity companion, JsonObject args, ServerPlayer player) {
        if (!player.mayBuild()) {
            return ActionOutcome.failed("place_block", "当前玩家没有修改世界的权限", true);
        }
        int slot = args.get("inventory_slot").getAsInt();
        if (slot < 0 || slot >= companion.getCompanionInventory().getContainerSize()) {
            return ActionOutcome.failed("place_block", "背包槽位无效", true);
        }
        ItemStack stack = companion.getCompanionInventory().getItem(slot);
        if (!(stack.getItem() instanceof BlockItem blockItem)) {
            return ActionOutcome.failed("place_block", "指定槽位没有可放置方块", true);
        }
        BlockPos target = BlockPos.containing(
            args.get("x").getAsDouble(), args.get("y").getAsDouble(), args.get("z").getAsDouble()
        );
        if (companion.distanceToSqr(target.getCenter()) > 36.0D) {
            return ActionOutcome.failed("place_block", "放置目标距离超过 6 格", true);
        }
        if (!companion.level().getBlockState(target).canBeReplaced()) {
            return ActionOutcome.failed("place_block", "目标位置不是空位", true);
        }
        BlockState placed = blockItem.getBlock().defaultBlockState();
        if (!isSafePlaceable(placed) || !placed.canSurvive(companion.level(), target)) {
            return ActionOutcome.failed("place_block", "该方块不在安全建材白名单中，或无法在此处放置", true);
        }
        if (!companion.level().getEntitiesOfClass(
            LivingEntity.class, new AABB(target), entity -> entity.isAlive()
        ).isEmpty()) {
            return ActionOutcome.failed("place_block", "目标位置被玩家或生物占据", true);
        }
        if (!companion.level().setBlock(target, placed, 3)) {
            return ActionOutcome.failed("place_block", "世界拒绝了方块放置", true);
        }
        stack.shrink(1);
        companion.getCompanionInventory().setChanged();
        return ActionOutcome.ok(
            "place_block",
            "放置了 " + placed.getBlock().getName().getString() + " @ " + target.toShortString(),
            true,
            true
        );
    }

    private static boolean isSafePlaceable(BlockState state) {
        return state.is(BlockTags.PLANKS)
            || state.is(BlockTags.WOOL)
            || state.is(Blocks.COBBLESTONE)
            || state.is(Blocks.STONE)
            || state.is(Blocks.DIRT)
            || state.is(Blocks.GLASS)
            || state.is(Blocks.TORCH)
            || state.is(Blocks.CRAFTING_TABLE)
            || state.is(Blocks.FURNACE)
            || state.is(Blocks.BLAST_FURNACE)
            || state.is(Blocks.SMOKER)
            || state.is(Blocks.CHEST)
            || state.is(Blocks.BARREL);
    }

    private static ActionOutcome craftBasic(CompanionEntity companion, JsonObject args) {
        String recipe = args.get("recipe").getAsString();
        int requested = Mth.clamp(args.has("batches") ? args.get("batches").getAsInt() : 1, 1, 4);
        int completed = 0;
        String outputName = recipe;
        for (int batch = 0; batch < requested; batch++) {
            ItemStack output;
            Predicate<ItemStack> first;
            int firstCount;
            Predicate<ItemStack> second = stack -> false;
            int secondCount = 0;
            switch (recipe) {
                case "planks" -> {
                    output = new ItemStack(Blocks.OAK_PLANKS, 4);
                    first = stack -> stack.is(ItemTags.LOGS);
                    firstCount = 1;
                }
                case "sticks" -> {
                    output = new ItemStack(Items.STICK, 4);
                    first = stack -> stack.is(ItemTags.PLANKS);
                    firstCount = 2;
                }
                case "crafting_table" -> {
                    output = new ItemStack(Blocks.CRAFTING_TABLE, 1);
                    first = stack -> stack.is(ItemTags.PLANKS);
                    firstCount = 4;
                }
                case "torches" -> {
                    output = new ItemStack(Blocks.TORCH, 4);
                    first = stack -> stack.is(Items.COAL) || stack.is(Items.CHARCOAL);
                    firstCount = 1;
                    second = stack -> stack.is(Items.STICK);
                    secondCount = 1;
                }
                default -> {
                    return ActionOutcome.failed("craft_basic", "未知基础配方 " + recipe, true);
                }
            }
            outputName = output.getHoverName().getString();
            if (countMatching(companion, first) < firstCount
                || countMatching(companion, second) < secondCount
                || !canAccept(companion, output)) {
                break;
            }
            consume(companion, first, firstCount);
            consume(companion, second, secondCount);
            companion.getCompanionInventory().addItem(output);
            completed++;
        }
        companion.getCompanionInventory().setChanged();
        return completed > 0
            ? ActionOutcome.ok("craft_basic", "完成 " + completed + " 批 " + outputName, true, true)
            : ActionOutcome.failed("craft_basic", "材料不足、背包已满或配方条件不满足", true);
    }

    private static int countMatching(CompanionEntity companion, Predicate<ItemStack> predicate) {
        int count = 0;
        for (int slot = 0; slot < companion.getCompanionInventory().getContainerSize(); slot++) {
            ItemStack stack = companion.getCompanionInventory().getItem(slot);
            if (predicate.test(stack)) {
                count += stack.getCount();
            }
        }
        return count;
    }

    private static void consume(CompanionEntity companion, Predicate<ItemStack> predicate, int requested) {
        int remaining = requested;
        for (int slot = 0; slot < companion.getCompanionInventory().getContainerSize() && remaining > 0; slot++) {
            ItemStack stack = companion.getCompanionInventory().getItem(slot);
            if (predicate.test(stack)) {
                int taken = Math.min(remaining, stack.getCount());
                stack.shrink(taken);
                remaining -= taken;
            }
        }
    }

    private static boolean canAccept(CompanionEntity companion, ItemStack output) {
        for (int slot = 0; slot < companion.getCompanionInventory().getContainerSize(); slot++) {
            ItemStack existing = companion.getCompanionInventory().getItem(slot);
            if (existing.isEmpty()) {
                return true;
            }
            if (ItemStack.isSameItemSameComponents(existing, output)
                && existing.getCount() + output.getCount() <= existing.getMaxStackSize()) {
                return true;
            }
        }
        return false;
    }

    private static void speak(CompanionEntity companion, String message) {
        String name = companion.hasCustomName() ? companion.getCustomName().getString() : "伙伴";
        Component line = Component.literal("<" + name + "> " + message);
        if (companion.level() instanceof ServerLevel level) {
            for (ServerPlayer audience : level.players()) {
                if (audience.distanceToSqr(companion) <= 48.0D * 48.0D) {
                    audience.sendSystemMessage(line);
                }
            }
        }
    }

    private record ActionOutcome(
        String type,
        boolean success,
        String status,
        String detail,
        boolean visible,
        boolean reportable
    ) {
        static ActionOutcome ok(String type, String detail, boolean visible, boolean reportable) {
            return new ActionOutcome(type, true, "completed", detail, visible, reportable);
        }

        static ActionOutcome pending(String type, String detail, boolean visible, boolean reportable) {
            return new ActionOutcome(type, true, "pending", detail, visible, reportable);
        }

        static ActionOutcome failed(String type, String detail, boolean visible) {
            return new ActionOutcome(type, false, "failed", detail, visible, true);
        }

        JsonObject toJson() {
            JsonObject json = new JsonObject();
            json.addProperty("type", type);
            json.addProperty("success", success);
            json.addProperty("status", status);
            json.addProperty("detail", detail);
            return json;
        }
    }
}
