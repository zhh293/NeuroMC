package dev.mcai.companion.service;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import dev.mcai.companion.McaiCompanionMod;
import dev.mcai.companion.entity.CompanionEntity;
import net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents;
import net.minecraft.core.BlockPos;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.world.entity.monster.Monster;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.phys.Vec3;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.Iterator;
import java.util.List;
import java.util.Map;
import java.util.UUID;

/**
 * Tracks locomotion / combat / mining actions whose outcome is asynchronous —
 * "started" was reported but completion happens later. Reports back to the
 * Python agent as a tool-style result so the model can learn whether its
 * action actually achieved the goal.
 *
 * Runs at 4 Hz (every 5 server ticks). All actions have an 8-second deadline
 * to avoid leaking entries when pathing silently fails.
 */
public final class PendingActionTracker {
    private static final long DEADLINE_TICKS = 160L; // 8 seconds at 20 TPS
    private static final double REACHED_SQR = 2.25D; // within 1.5 blocks of target

    private static final Map<UUID, List<PendingAction>> PENDING = new HashMap<>();

    private PendingActionTracker() {
    }

    public static void register() {
        ServerTickEvents.END_SERVER_TICK.register(PendingActionTracker::tick);
    }

    public static void trackMoveTo(CompanionEntity companion, double x, double y, double z) {
        track(companion, new PendingAction(
            "move_to", BlockPos.containing(x, y, z), null, companion.tickCount + DEADLINE_TICKS
        ));
    }

    public static void trackWanderNearby(CompanionEntity companion) {
        // Wander has no fixed target; resolve as completed after ~3 seconds so
        // the model knows the wander happened rather than got stuck.
        track(companion, new PendingAction(
            "wander_nearby", null, null, companion.tickCount + 60L
        ));
    }

    public static void trackLookAt(CompanionEntity companion) {
        track(companion, new PendingAction(
            "look_at_player", null, null, companion.tickCount + 10L
        ));
    }

    public static void trackAttack(CompanionEntity companion, Monster target) {
        track(companion, new PendingAction(
            "attack_hostile", null, target, companion.tickCount + DEADLINE_TICKS
        ));
    }

    public static void trackMine(CompanionEntity companion, BlockPos target) {
        track(companion, new PendingAction(
            "mine_block", target.immutable(), null, companion.tickCount + DEADLINE_TICKS
        ));
    }

    private static void track(CompanionEntity companion, PendingAction action) {
        PENDING.computeIfAbsent(companion.getUUID(), k -> new ArrayList<>()).add(action);
    }

    private static void tick(MinecraftServer server) {
        long tick = server.getTickCount();
        if (tick % 5L != 0L) {
            return;
        }
        if (PENDING.isEmpty()) {
            return;
        }
        Iterator<Map.Entry<UUID, List<PendingAction>>> outer = PENDING.entrySet().iterator();
        while (outer.hasNext()) {
            Map.Entry<UUID, List<PendingAction>> entry = outer.next();
            UUID companionId = entry.getKey();
            CompanionEntity companion = lookupCompanion(server, companionId);
            if (companion == null) {
                // Entity unloaded; drop pending actions silently — they will
                // re-register if the player re-enters and issues new ones.
                outer.remove();
                continue;
            }
            ServerPlayer player = lookupOwner(server, companion);
            List<PendingAction> list = entry.getValue();
            Iterator<PendingAction> inner = list.iterator();
            while (inner.hasNext()) {
                PendingAction pending = inner.next();
                if (checkCompletion(companion, player, pending, tick)) {
                    inner.remove();
                }
            }
            if (list.isEmpty()) {
                outer.remove();
            }
        }
    }

    private static boolean checkCompletion(
        CompanionEntity companion, ServerPlayer player, PendingAction pending, long tick
    ) {
        boolean timedOut = tick > pending.deadlineTick;
        switch (pending.type) {
            case "move_to": {
                boolean reached = companion.distanceToSqr(Vec3.atCenterOf(pending.blockTarget)) < REACHED_SQR;
                if (reached) {
                    report(companion, player, pending, "completed", "已抵达目标坐标");
                    return true;
                }
                if (timedOut) {
                    boolean pathing = !companion.getNavigation().isDone();
                    report(companion, player, pending, "failed",
                        pathing ? "8 秒内未能抵达，仍在寻路" : "8 秒内未能抵达，寻路已停止");
                    return true;
                }
                return false;
            }
            case "wander_nearby": {
                // Wander is short and aimless; report completion at deadline.
                if (timedOut) {
                    report(companion, player, pending, "completed", "闲逛结束");
                    return true;
                }
                return false;
            }
            case "look_at_player": {
                // Resolves immediately at deadline.
                if (timedOut) {
                    report(companion, player, pending, "completed", "看向玩家");
                    return true;
                }
                return false;
            }
            case "attack_hostile": {
                Monster target = pending.entityTarget;
                if (target == null || !target.isAlive()) {
                    report(companion, player, pending, "completed", "目标已清除");
                    return true;
                }
                if (companion.distanceToSqr(target) > 256.0D) {
                    report(companion, player, pending, "failed", "目标距离超过 16 格，已放弃");
                    return true;
                }
                if (timedOut) {
                    report(companion, player, pending, "failed", "8 秒内未能击杀目标");
                    return true;
                }
                return false;
            }
            case "mine_block": {
                BlockState state = companion.level().getBlockState(pending.blockTarget);
                if (state.isAir()) {
                    report(companion, player, pending, "completed", "方块已破坏");
                    return true;
                }
                if (timedOut) {
                    report(companion, player, pending, "failed", "8 秒内未能完成挖掘");
                    return true;
                }
                return false;
            }
            default:
                return true;
        }
    }

    private static void report(
        CompanionEntity companion, ServerPlayer player, PendingAction pending,
        String status, String detail
    ) {
        if (player == null) {
            return;
        }
        JsonObject outcome = new JsonObject();
        outcome.addProperty("type", pending.type);
        outcome.addProperty("success", "completed".equals(status));
        outcome.addProperty("status", status);
        outcome.addProperty("detail", detail);
        JsonArray outcomes = new JsonArray();
        outcomes.add(outcome);
        try {
            CompanionServiceClient.reportResults(companion, player, outcomes);
        } catch (RuntimeException error) {
            McaiCompanionMod.LOGGER.debug("Could not report pending action outcome", error);
        }
    }

    private static CompanionEntity lookupCompanion(MinecraftServer server, UUID companionId) {
        for (ServerPlayer player : server.getPlayerList().getPlayers()) {
            var entity = player.serverLevel().getEntity(companionId);
            if (entity instanceof CompanionEntity companion) {
                return companion;
            }
        }
        return null;
    }

    private static ServerPlayer lookupOwner(MinecraftServer server, CompanionEntity companion) {
        return server.getPlayerList().getPlayer(companion.getOwnerUUID());
    }

    private static final class PendingAction {
        final String type;
        final BlockPos blockTarget;
        final Monster entityTarget;
        final long deadlineTick;

        PendingAction(String type, BlockPos blockTarget, Monster entityTarget, long deadlineTick) {
            this.type = type;
            this.blockTarget = blockTarget;
            this.entityTarget = entityTarget;
            this.deadlineTick = deadlineTick;
        }
    }
}
