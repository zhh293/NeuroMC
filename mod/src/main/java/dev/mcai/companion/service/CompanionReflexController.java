package dev.mcai.companion.service;

import com.google.gson.JsonObject;
import dev.mcai.companion.config.CompanionConfig;
import dev.mcai.companion.entity.CompanionEntity;
import net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents;
import net.minecraft.core.BlockPos;
import net.minecraft.core.component.DataComponents;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.world.entity.monster.Creeper;
import net.minecraft.world.entity.monster.Monster;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.phys.Vec3;

import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.Map;
import java.util.Set;
import java.util.UUID;

/**
 * Fast, model-independent survival reflexes.
 *
 * Deliberation can take seconds; eating, retreating and defending cannot. This
 * controller runs four times a second and only handles immediate reversible
 * reactions. Long-term intent remains owned by the service/task controller.
 */
public final class CompanionReflexController {
    private static final Map<UUID, Long> NEXT_EAT_TICK = new HashMap<>();

    private CompanionReflexController() {
    }

    public static void register() {
        ServerTickEvents.END_SERVER_TICK.register(CompanionReflexController::tick);
    }

    private static void tick(MinecraftServer server) {
        long tick = server.getTickCount();
        if (tick % 5L != 0L) {
            return;
        }
        CompanionConfig config = CompanionConfig.get();
        Set<UUID> observed = new HashSet<>();
        for (ServerPlayer player : server.getPlayerList().getPlayers()) {
            for (CompanionEntity companion : player.serverLevel().getEntitiesOfClass(
                CompanionEntity.class,
                player.getBoundingBox().inflate(config.companionSearchRadius),
                entity -> entity.isAlive() && player.getUUID().equals(entity.getOwnerUUID())
            )) {
                if (!observed.add(companion.getUUID())) {
                    continue;
                }
                // Order matters: survival hazards that ignore movement first.
                extinguishAndDodgeHazards(companion);
                escapeDrowning(companion);
                dodgeCreeperFuse(companion, player);
                fallPreview(companion);
                eatIfNeeded(companion, tick);
                reactToImmediateThreat(companion, player);
                pickUpDroppedWeapon(companion);
            }
        }
        NEXT_EAT_TICK.keySet().removeIf(id -> !observed.contains(id));
    }

    private static void eatIfNeeded(CompanionEntity companion, long tick) {
        if (companion.getHealth() > companion.getMaxHealth() * 0.45F
            || tick < NEXT_EAT_TICK.getOrDefault(companion.getUUID(), 0L)) {
            return;
        }
        for (int slot = 0; slot < companion.getCompanionInventory().getContainerSize(); slot++) {
            ItemStack stack = companion.getCompanionInventory().getItem(slot);
            if (stack.isEmpty() || stack.get(DataComponents.FOOD) == null) {
                continue;
            }
            JsonObject args = new JsonObject();
            args.addProperty("inventory_slot", slot);
            AdvancedActions.Result result = AdvancedActions.execute("consume_item", args, companion, null);
            NEXT_EAT_TICK.put(companion.getUUID(), tick + 200L);
            if (result != null && result.success()) {
                return;
            }
        }
        NEXT_EAT_TICK.put(companion.getUUID(), tick + 60L);
    }

    private static void reactToImmediateThreat(CompanionEntity companion, ServerPlayer player) {
        Monster hostile = companion.level().getEntitiesOfClass(
            Monster.class,
            companion.getBoundingBox().inflate(4.5D),
            entity -> entity.isAlive()
        ).stream().min(Comparator.comparingDouble(companion::distanceToSqr)).orElse(null);
        if (hostile == null) {
            return;
        }
        if (companion.getHealth() <= companion.getMaxHealth() * 0.30F) {
            companion.setTarget(null);
            companion.getNavigation().moveTo(player, 1.25D);
            return;
        }
        companion.setTarget(hostile);
    }

    /** Run away from a Creeper whose fuse has ignited. Overrides all other intents. */
    private static void dodgeCreeperFuse(CompanionEntity companion, ServerPlayer player) {
        Creeper nearest = companion.level().getEntitiesOfClass(
            Creeper.class,
            companion.getBoundingBox().inflate(8.0D),
            entity -> entity.isAlive() && entity.getSwellDir() > 0
        ).stream().min(Comparator.comparingDouble(companion::distanceToSqr)).orElse(null);
        if (nearest == null) {
            return;
        }
        Vec3 away = companion.position().subtract(nearest.position()).normalize().scale(6.0D);
        Vec3 dest = companion.position().add(away);
        companion.setTarget(null);
        companion.getNavigation().moveTo(dest.x, companion.getY(), dest.z, 1.3D);
        // Cancel any active mining — survival comes first.
        companion.cancelMining();
    }

    /** If standing in or adjacent to fire/lava/magma, leap to a safe adjacent block. */
    private static void extinguishAndDodgeHazards(CompanionEntity companion) {
        BlockPos feet = companion.blockPosition();
        if (!isHazard(companion, feet) && !isHazard(companion, feet.above())
            && !isHazard(companion, feet.below())) {
            return;
        }
        // Extinguish fire on self if possible.
        if (companion.getRemainingFireTicks() > 0) {
            // Will be cleared by vanilla when stepping in water; otherwise the
            // navigation move below will run from the source.
        }
        BlockPos escape = findSafeAdjacent(companion, feet);
        if (escape != null) {
            companion.setDeltaMovement(
                escape.getX() - companion.getX(),
                Math.max(0.3D, escape.getY() - companion.getY() + 0.5D),
                escape.getZ() - companion.getZ()
            );
            companion.getNavigation().moveTo(
                escape.getX() + 0.5D, escape.getY(), escape.getZ() + 0.5D, 1.35D
            );
        }
    }

    /** Surface for air when oxygen is critically low and head is in water. */
    private static void escapeDrowning(CompanionEntity companion) {
        if (companion.getAirSupply() >= 4) {
            return;
        }
        BlockPos head = companion.blockPosition().above();
        BlockState headState = companion.level().getBlockState(head);
        if (!headState.is(Blocks.WATER) && !headState.is(Blocks.LAVA)) {
            return;
        }
        Vec3 up = companion.position().add(0.0D, 1.5D, 0.0D);
        companion.setDeltaMovement(0.0D, 0.3D, 0.0D);
        companion.getNavigation().moveTo(up.x, up.y, up.z, 1.2D);
    }

    /** Cancel navigation when the path would lead off a >3-block cliff with no support. */
    private static void fallPreview(CompanionEntity companion) {
        if (companion.getNavigation().isDone() || !companion.getNavigation().isInProgress()) {
            return;
        }
        BlockPos target = companion.getNavigation().getTargetPos();
        if (target == null) {
            return;
        }
        double dropY = companion.getY() - target.getY();
        if (dropY < 3.0D) {
            return;
        }
        BlockState support = companion.level().getBlockState(target.below());
        if (support.isAir() || support.getDestroySpeed(companion.level(), target.below()) < 0.0F) {
            // The path leads off a cliff with no floor; cancel and let the
            // higher-level controller replan.
            companion.getNavigation().stop();
        }
    }

    /** If mainhand is empty and a dropped weapon/tool is within 6 blocks, go pick it up. */
    private static void pickUpDroppedWeapon(CompanionEntity companion) {
        ItemStack mainhand = companion.getMainHandItem();
        if (!mainhand.isEmpty()) {
            return;
        }
        boolean found = !companion.level().getEntitiesOfClass(
            net.minecraft.world.entity.item.ItemEntity.class,
            companion.getBoundingBox().inflate(6.0D),
            entity -> entity.isAlive() && isWeaponOrTool(entity.getItem())
        ).isEmpty();
        if (!found) {
            return;
        }
        JsonObject args = new JsonObject();
        args.addProperty("radius", 6.0D);
        AdvancedActions.Result result = AdvancedActions.execute("pick_up_nearby", args, companion, null);
        if (result != null && result.success()) {
            // Picked something up; the model will see it next turn.
        }
    }

    private static boolean isHazard(CompanionEntity companion, BlockPos pos) {
        BlockState state = companion.level().getBlockState(pos);
        return state.is(Blocks.LAVA) || state.is(Blocks.FIRE)
            || state.is(Blocks.MAGMA_BLOCK) || state.is(Blocks.CAMPFIRE)
            || state.is(Blocks.SOUL_FIRE);
    }

    private static BlockPos findSafeAdjacent(CompanionEntity companion, BlockPos from) {
        for (int dx : new int[]{-1, 1, 0, 0}) {
            for (int dz : new int[]{0, 0, -1, 1}) {
                if (dx == 0 && dz == 0) continue;
                BlockPos candidate = from.offset(dx, 0, dz);
                BlockState floor = companion.level().getBlockState(candidate);
                BlockState head = companion.level().getBlockState(candidate.above());
                if (!floor.isAir() && !isHazard(companion, candidate)
                    && !isHazard(companion, candidate.above())
                    && head.isAir() && floor.getDestroySpeed(companion.level(), candidate) >= 0.0F) {
                    return candidate;
                }
            }
        }
        return null;
    }

    private static boolean isWeaponOrTool(ItemStack stack) {
        if (stack.isEmpty()) return false;
        var tool = stack.get(DataComponents.TOOL);
        if (tool != null) return true;
        var id = net.minecraft.core.registries.BuiltInRegistries.ITEM.getKey(stack.getItem()).toString();
        return id.endsWith("_sword") || id.endsWith("_pickaxe") || id.endsWith("_axe")
            || id.endsWith("_shovel") || id.endsWith("_hoe") || id.endsWith("_bow")
            || id.endsWith("_crossbow") || id.endsWith("_trident") || id.endsWith("_shield");
    }
}
