package dev.mcai.companion.service;

import dev.mcai.companion.config.CompanionConfig;
import dev.mcai.companion.entity.CompanionEntity;
import net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.world.entity.item.ItemEntity;
import net.minecraft.world.entity.monster.Monster;

import java.util.HashMap;
import java.util.HashSet;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;

public final class CompanionAutonomyController {
    private static final Map<UUID, Long> NEXT_DECISION_TICK = new HashMap<>();
    private static final Map<UUID, Observation> LAST_OBSERVATION = new HashMap<>();
    private static final Map<String, Long> EVENT_COOLDOWNS = new HashMap<>();
    private static final Set<UUID> IN_FLIGHT = ConcurrentHashMap.newKeySet();

    private CompanionAutonomyController() {
    }

    public static void register() {
        ServerTickEvents.END_SERVER_TICK.register(CompanionAutonomyController::tick);
    }

    private static void tick(MinecraftServer server) {
        CompanionConfig config = CompanionConfig.get();
        if (!config.autonomyEnabled) {
            return;
        }
        long tick = server.getTickCount();
        if (tick % 20 != 0) {
            return;
        }

        Set<UUID> observed = new HashSet<>();
        for (ServerPlayer player : server.getPlayerList().getPlayers()) {
            for (CompanionEntity companion : player.serverLevel().getEntitiesOfClass(
                CompanionEntity.class,
                player.getBoundingBox().inflate(config.companionSearchRadius),
                entity -> entity.isAlive() && player.getUUID().equals(entity.getOwnerUUID())
            )) {
                UUID id = companion.getUUID();
                if (!observed.add(id)) {
                    continue;
                }
                Observation current = observe(companion, player);
                Observation previous = LAST_OBSERVATION.put(id, current);
                if (previous == null) {
                    NEXT_DECISION_TICK.put(id, tick + 60L);
                    continue;
                }

                PerceivedEvent event = detectEvent(id, previous, current, tick, config);
                if (event != null && IN_FLIGHT.add(id)) {
                    request(companion, player, event.type(), event.message(), tick, config);
                    continue;
                }

                long due = NEXT_DECISION_TICK.getOrDefault(id, tick);
                if (tick >= due && IN_FLIGHT.add(id)) {
                    request(
                        companion,
                        player,
                        "autonomy_tick",
                        "没有人命令你。根据内在需求、当前目标和环境，主动决定下一件小事；可以行动、搭话，也可以安静观察。",
                        tick,
                        config
                    );
                }
            }
        }

        NEXT_DECISION_TICK.keySet().removeIf(id -> !observed.contains(id));
        LAST_OBSERVATION.keySet().removeIf(id -> !observed.contains(id));
        EVENT_COOLDOWNS.entrySet().removeIf(entry -> entry.getValue() + 2400L < tick);
    }

    private static void request(
        CompanionEntity companion,
        ServerPlayer player,
        String eventType,
        String message,
        long tick,
        CompanionConfig config
    ) {
        long base = Math.max(10, config.autonomyIntervalSeconds) * 20L;
        long jitter = companion.getRandom().nextInt((int) Math.max(1L, base / 2L));
        NEXT_DECISION_TICK.put(companion.getUUID(), tick + base + jitter);
        CompanionServiceClient.event(companion, player, eventType, message)
            .whenComplete((unused, error) -> IN_FLIGHT.remove(companion.getUUID()));
    }

    private static PerceivedEvent detectEvent(
        UUID id,
        Observation before,
        Observation now,
        long tick,
        CompanionConfig config
    ) {
        if (now.companionHealth() + 0.5F < before.companionHealth()) {
            return cooled(id, "companion_hurt", "你刚刚受伤了，判断危险并自主反应。", tick, config);
        }
        if (now.playerHealth() + 0.5F < before.playerHealth()) {
            return cooled(id, "player_hurt", "玩家刚刚受伤了。你可以关心、警戒或采取合适行动。", tick, config);
        }
        if (now.hostileCount() > 0 && before.hostileCount() == 0) {
            return cooled(id, "hostile_appeared", "附近出现了敌对生物，判断威胁并按你的性格反应。", tick, config);
        }
        if (now.itemCount() > 0 && before.itemCount() == 0) {
            return cooled(id, "item_spotted", "附近出现了掉落物。判断它是否值得关注或捡起。", tick, config);
        }
        if (now.distanceToPlayer() > 14.0D && before.distanceToPlayer() <= 14.0D) {
            return cooled(id, "player_far", "玩家正在离你变远。你可以追上去、呼喊或按自己的想法留下。", tick, config);
        }
        if (now.night() && !before.night()) {
            return cooled(id, "night_fell", "天黑了。根据环境安全和你的当前目标主动反应。", tick, config);
        }
        if (!now.night() && before.night()) {
            return cooled(id, "dawn", "天亮了。你可以主动规划今天想做的小事。", tick, config);
        }
        if (now.raining() != before.raining()) {
            return cooled(id, "weather_changed", now.raining() ? "开始下雨了。" : "雨停了。", tick, config);
        }
        return null;
    }

    private static PerceivedEvent cooled(
        UUID id,
        String type,
        String message,
        long tick,
        CompanionConfig config
    ) {
        String key = id + ":" + type;
        long due = EVENT_COOLDOWNS.getOrDefault(key, 0L);
        if (tick < due) {
            return null;
        }
        EVENT_COOLDOWNS.put(key, tick + Math.max(5, config.eventCooldownSeconds) * 20L);
        return new PerceivedEvent(type, message);
    }

    private static Observation observe(CompanionEntity companion, ServerPlayer player) {
        int hostileCount = companion.level().getEntitiesOfClass(
            Monster.class, companion.getBoundingBox().inflate(12.0D), entity -> entity.isAlive()
        ).size();
        int itemCount = companion.level().getEntitiesOfClass(
            ItemEntity.class, companion.getBoundingBox().inflate(8.0D), entity -> entity.isAlive()
        ).size();
        return new Observation(
            companion.getHealth(),
            player.getHealth(),
            companion.distanceTo(player),
            hostileCount,
            itemCount,
            companion.level().isNight(),
            companion.level().isRaining()
        );
    }

    private record Observation(
        float companionHealth,
        float playerHealth,
        double distanceToPlayer,
        int hostileCount,
        int itemCount,
        boolean night,
        boolean raining
    ) {
    }

    private record PerceivedEvent(String type, String message) {
    }
}
