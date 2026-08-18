package dev.mcai.companion.service;

import dev.mcai.companion.config.CompanionConfig;
import dev.mcai.companion.entity.CompanionEntity;
import net.fabricmc.fabric.api.message.v1.ServerMessageEvents;
import net.minecraft.server.level.ServerPlayer;

import java.util.Comparator;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;

/** Lets an owned nearby companion hear ordinary player chat without a command. */
public final class CompanionChatListener {
    private static final Set<UUID> IN_FLIGHT = ConcurrentHashMap.newKeySet();

    private CompanionChatListener() {
    }

    public static void register() {
        ServerMessageEvents.CHAT_MESSAGE.register((message, player, parameters) -> {
            CompanionConfig config = CompanionConfig.get();
            if (!config.listenToNormalChat) {
                return;
            }
            String content = message.signedContent().trim();
            if (content.isBlank()) {
                return;
            }
            CompanionEntity companion = nearestListener(player, config.normalChatRadius);
            if (companion == null || !IN_FLIGHT.add(companion.getUUID())) {
                return;
            }
            CompanionServiceClient.chat(companion, player, content)
                .whenComplete((unused, error) -> IN_FLIGHT.remove(companion.getUUID()));
        });
    }

    private static CompanionEntity nearestListener(ServerPlayer player, double requestedRadius) {
        double radius = Math.max(4.0D, Math.min(64.0D, requestedRadius));
        return player.serverLevel().getEntitiesOfClass(
            CompanionEntity.class,
            player.getBoundingBox().inflate(radius),
            entity -> entity.isAlive() && player.getUUID().equals(entity.getOwnerUUID())
        ).stream().min(Comparator.comparingDouble(player::distanceToSqr)).orElse(null);
    }
}
