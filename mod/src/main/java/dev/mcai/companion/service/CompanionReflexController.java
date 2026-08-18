package dev.mcai.companion.service;

import com.google.gson.JsonObject;
import dev.mcai.companion.config.CompanionConfig;
import dev.mcai.companion.entity.CompanionEntity;
import net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents;
import net.minecraft.core.component.DataComponents;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.world.entity.monster.Monster;
import net.minecraft.world.item.ItemStack;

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
                eatIfNeeded(companion, tick);
                reactToImmediateThreat(companion, player);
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
}
