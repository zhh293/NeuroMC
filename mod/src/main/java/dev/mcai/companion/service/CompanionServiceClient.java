package dev.mcai.companion.service;

import com.google.gson.Gson;
import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import dev.mcai.companion.McaiCompanionMod;
import dev.mcai.companion.config.CompanionConfig;
import dev.mcai.companion.entity.CompanionEntity;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.core.component.DataComponents;
import net.minecraft.world.entity.item.ItemEntity;
import net.minecraft.world.entity.monster.Monster;
import net.minecraft.world.Container;
import net.minecraft.world.entity.EquipmentSlot;
import net.minecraft.world.level.block.BedBlock;
import net.minecraft.world.level.block.ButtonBlock;
import net.minecraft.world.level.block.CropBlock;
import net.minecraft.world.level.block.DoorBlock;
import net.minecraft.world.level.block.FenceGateBlock;
import net.minecraft.world.level.block.LeverBlock;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.entity.AbstractFurnaceBlockEntity;
import net.minecraft.world.level.block.entity.BlockEntity;

import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.time.Duration;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.CompletableFuture;

public final class CompanionServiceClient {
    private static final Gson GSON = new Gson();
    private static final HttpClient CLIENT = HttpClient.newBuilder()
        .connectTimeout(Duration.ofSeconds(5))
        .build();

    private CompanionServiceClient() {
    }

    public static CompletableFuture<Void> chat(CompanionEntity companion, ServerPlayer player, String message) {
        return decide(companion, player, "chat", message);
    }

    public static CompletableFuture<Void> event(CompanionEntity companion, ServerPlayer player, String eventType, String message) {
        return decide(companion, player, eventType, message);
    }

    public static void reportResults(CompanionEntity companion, ServerPlayer player, JsonArray outcomes) {
        reportResultPayload(companion, player, outcomes);
    }

    public static void reportSkillStatus(CompanionEntity companion, ServerPlayer player, JsonObject status) {
        reportResultPayload(companion, player, status);
    }

    private static void reportResultPayload(
        CompanionEntity companion,
        ServerPlayer player,
        com.google.gson.JsonElement result
    ) {
        CompanionConfig config = CompanionConfig.get();
        JsonObject payload = new JsonObject();
        payload.addProperty("companion_id", config.companionId);
        payload.addProperty("player_name", player.getGameProfile().getName());
        payload.addProperty("event_type", "action_result");
        payload.addProperty("request_id", UUID.randomUUID().toString());
        payload.addProperty("message", GSON.toJson(result));
        payload.add("world", worldSnapshot(companion, player));

        HttpRequest.Builder requestBuilder = HttpRequest.newBuilder()
            .uri(URI.create(config.serviceUrl.replaceAll("/$", "") + "/v1/results"))
            .timeout(Duration.ofSeconds(Math.max(5, config.requestTimeoutSeconds)))
            .header("Content-Type", "application/json; charset=utf-8")
            .POST(HttpRequest.BodyPublishers.ofString(GSON.toJson(payload)));
        if (!config.sharedToken.isBlank()) {
            requestBuilder.header("X-MCAI-Token", config.sharedToken);
        }
        MinecraftServer server = player.getServer();
        CLIENT.sendAsync(requestBuilder.build(), HttpResponse.BodyHandlers.ofString())
            .thenAccept(response -> {
                if (response.statusCode() / 100 != 2 || response.body() == null || response.body().isBlank()) {
                    return;
                }
                JsonObject followUp = JsonParser.parseString(response.body()).getAsJsonObject();
                if (followUp.has("protocol_version") && followUp.has("actions")) {
                    server.execute(() -> CompanionActionExecutor.apply(
                        companion.getUUID(), player.getUUID(), followUp, server
                    ));
                }
            })
            .exceptionally(error -> {
                McaiCompanionMod.LOGGER.debug("Could not report companion action results", error);
                return null;
            });
    }

    private static CompletableFuture<Void> decide(
        CompanionEntity companion,
        ServerPlayer player,
        String eventType,
        String message
    ) {
        CompanionConfig config = CompanionConfig.get();
        if ("chat".equals(eventType)) {
            player.displayClientMessage(
                net.minecraft.network.chat.Component.literal("[露米] 我听到了，正在想……"),
                false
            );
        }
        JsonObject payload = new JsonObject();
        payload.addProperty("companion_id", config.companionId);
        payload.addProperty("player_name", player.getGameProfile().getName());
        payload.addProperty("message", message);
        payload.addProperty("event_type", eventType);
        payload.addProperty("request_id", UUID.randomUUID().toString());
        payload.add("world", worldSnapshot(companion, player));

        HttpRequest.Builder requestBuilder = HttpRequest.newBuilder()
            .uri(URI.create(config.serviceUrl.replaceAll("/$", "") + ("chat".equals(eventType) ? "/v1/chat" : "/v1/events")))
            .timeout(Duration.ofSeconds(Math.max(5, config.requestTimeoutSeconds)))
            .header("Content-Type", "application/json; charset=utf-8")
            .POST(HttpRequest.BodyPublishers.ofString(GSON.toJson(payload)));
        if (!config.sharedToken.isBlank()) {
            requestBuilder.header("X-MCAI-Token", config.sharedToken);
        }

        MinecraftServer server = player.getServer();
        return CLIENT.sendAsync(requestBuilder.build(), HttpResponse.BodyHandlers.ofString())
            .thenAccept(response -> {
                if (response.statusCode() / 100 != 2) {
                    throw new IllegalStateException("HTTP " + response.statusCode());
                }
                JsonObject decision = JsonParser.parseString(response.body()).getAsJsonObject();
                server.execute(() -> CompanionActionExecutor.apply(companion.getUUID(), player.getUUID(), decision, server));
            })
            .exceptionally(error -> {
                McaiCompanionMod.LOGGER.warn("Companion service request failed", error);
                server.execute(() -> player.displayClientMessage(
                    net.minecraft.network.chat.Component.literal(
                        "[露米] 这次没有拿到有效决定：" + readableError(error) + "。我还在，可以再试一次。"
                    ),
                    false
                ));
                return null;
            });
    }

    private static String readableError(Throwable error) {
        Throwable current = error;
        while (current.getCause() != null) {
            current = current.getCause();
        }
        String message = current.getMessage();
        if (message == null || message.isBlank()) {
            return current.getClass().getSimpleName();
        }
        return message.length() > 160 ? message.substring(0, 160) : message;
    }

    private static JsonObject worldSnapshot(CompanionEntity companion, ServerPlayer player) {
        JsonObject world = new JsonObject();
        world.addProperty("dimension", companion.level().dimension().location().toString());
        world.addProperty("day_time", companion.level().getDayTime());
        world.addProperty("raining", companion.level().isRaining());
        world.addProperty("companion_health", companion.getHealth());
        world.addProperty("companion_max_health", companion.getMaxHealth());
        world.addProperty("player_health", player.getHealth());
        world.addProperty("player_max_health", player.getMaxHealth());
        world.addProperty("player_food", player.getFoodData().getFoodLevel());
        world.addProperty("distance_to_player", companion.distanceTo(player));
        world.addProperty("following", companion.isFollowingEnabled());
        world.addProperty("night", companion.level().isNight());
        world.addProperty("thundering", companion.level().isThundering());

        JsonObject position = new JsonObject();
        position.addProperty("x", companion.getX());
        position.addProperty("y", companion.getY());
        position.addProperty("z", companion.getZ());
        world.add("position", position);

        JsonObject playerPosition = new JsonObject();
        playerPosition.addProperty("x", player.getX());
        playerPosition.addProperty("y", player.getY());
        playerPosition.addProperty("z", player.getZ());
        world.add("player_position", playerPosition);

        JsonArray inventory = new JsonArray();
        for (int slot = 0; slot < companion.getCompanionInventory().getContainerSize(); slot++) {
            var stack = companion.getCompanionInventory().getItem(slot);
            if (!stack.isEmpty()) {
                JsonObject item = new JsonObject();
                item.addProperty("slot", slot);
                item.addProperty("item", stack.getItem().toString());
                item.addProperty("count", stack.getCount());
                item.addProperty("food", stack.has(DataComponents.FOOD));
                item.addProperty("damageable", stack.isDamageableItem());
                inventory.add(item);
            }
        }
        world.add("inventory", inventory);

        JsonObject equipment = new JsonObject();
        for (EquipmentSlot slot : EquipmentSlot.values()) {
            var stack = companion.getItemBySlot(slot);
            if (!stack.isEmpty()) {
                JsonObject item = new JsonObject();
                item.addProperty("item", BuiltInRegistries.ITEM.getKey(stack.getItem()).toString());
                item.addProperty("count", stack.getCount());
                item.addProperty("durability", stack.getMaxDamage() - stack.getDamageValue());
                equipment.add(slot.getName(), item);
            }
        }
        world.add("equipment", equipment);

        JsonArray hostiles = new JsonArray();
        for (Monster hostile : companion.level().getEntitiesOfClass(
            Monster.class, companion.getBoundingBox().inflate(12.0D), entity -> entity.isAlive()
        )) {
            JsonObject seen = new JsonObject();
            seen.addProperty("type", hostile.getType().toString());
            seen.addProperty("distance", companion.distanceTo(hostile));
            hostiles.add(seen);
            if (hostiles.size() >= 8) {
                break;
            }
        }
        world.add("nearby_hostiles", hostiles);

        JsonArray droppedItems = new JsonArray();
        for (ItemEntity item : companion.level().getEntitiesOfClass(
            ItemEntity.class, companion.getBoundingBox().inflate(8.0D), entity -> entity.isAlive()
        )) {
            JsonObject seen = new JsonObject();
            seen.addProperty("item", item.getItem().getItem().toString());
            seen.addProperty("count", item.getItem().getCount());
            seen.addProperty("distance", companion.distanceTo(item));
            droppedItems.add(seen);
            if (droppedItems.size() >= 8) {
                break;
            }
        }
        world.add("nearby_dropped_items", droppedItems);
        world.add("nearby_mineable_blocks", nearbyMineableBlocks(companion));
        world.add("nearby_place_positions", nearbyPlacePositions(companion));
        addUtilityObservations(world, companion);

        JsonObject waypoints = new JsonObject();
        companion.getWaypoints().forEach((name, waypoint) -> {
            JsonObject positionJson = new JsonObject();
            positionJson.addProperty("x", waypoint.getX());
            positionJson.addProperty("y", waypoint.getY());
            positionJson.addProperty("z", waypoint.getZ());
            waypoints.add(name, positionJson);
        });
        world.add("waypoints", waypoints);
        JsonObject activeSkill = CompanionSkillController.snapshot(companion.getUUID());
        if (activeSkill != null) {
            world.add("active_skill", activeSkill);
        }
        return world;
    }

    private static void addUtilityObservations(JsonObject world, CompanionEntity companion) {
        JsonArray containers = new JsonArray();
        JsonArray furnaces = new JsonArray();
        JsonArray craftingTables = new JsonArray();
        JsonArray farms = new JsonArray();
        JsonArray interactables = new JsonArray();
        JsonArray beds = new JsonArray();
        BlockPos center = companion.blockPosition();
        for (int y = -3; y <= 3; y++) {
            for (int x = -6; x <= 6; x++) {
                for (int z = -6; z <= 6; z++) {
                    BlockPos pos = center.offset(x, y, z);
                    var state = companion.level().getBlockState(pos);
                    BlockEntity blockEntity = companion.level().getBlockEntity(pos);
                    if (blockEntity instanceof AbstractFurnaceBlockEntity furnace && furnaces.size() < 8) {
                        JsonObject seen = blockObservation(companion, pos, state.getBlock().getName().getString());
                        seen.add("slots", containerContents(furnace, 3));
                        furnaces.add(seen);
                    } else if (blockEntity instanceof Container container && containers.size() < 8) {
                        JsonObject seen = blockObservation(companion, pos, state.getBlock().getName().getString());
                        seen.addProperty("size", container.getContainerSize());
                        seen.add("slots", containerContents(container, 16));
                        containers.add(seen);
                    }
                    if (state.is(Blocks.CRAFTING_TABLE) && craftingTables.size() < 8) {
                        craftingTables.add(blockObservation(companion, pos, state.getBlock().getName().getString()));
                    }
                    if (state.getBlock() instanceof CropBlock crop && farms.size() < 12) {
                        JsonObject seen = blockObservation(companion, pos, state.getBlock().getName().getString());
                        seen.addProperty("mature", crop.isMaxAge(state));
                        farms.add(seen);
                    }
                    if ((state.getBlock() instanceof DoorBlock || state.getBlock() instanceof FenceGateBlock
                        || state.getBlock() instanceof ButtonBlock || state.getBlock() instanceof LeverBlock)
                        && interactables.size() < 12) {
                        interactables.add(blockObservation(companion, pos, state.getBlock().getName().getString()));
                    }
                    if (state.getBlock() instanceof BedBlock && beds.size() < 4) {
                        beds.add(blockObservation(companion, pos, state.getBlock().getName().getString()));
                    }
                }
            }
        }
        world.add("nearby_containers", containers);
        world.add("nearby_furnaces", furnaces);
        world.add("nearby_crafting_tables", craftingTables);
        world.add("nearby_farm_blocks", farms);
        world.add("nearby_interactable_blocks", interactables);
        world.add("nearby_beds", beds);
    }

    private static JsonObject blockObservation(CompanionEntity companion, BlockPos pos, String name) {
        JsonObject seen = new JsonObject();
        seen.addProperty("name", name);
        seen.addProperty("block", BuiltInRegistries.BLOCK.getKey(companion.level().getBlockState(pos).getBlock()).toString());
        seen.addProperty("x", pos.getX());
        seen.addProperty("y", pos.getY());
        seen.addProperty("z", pos.getZ());
        seen.addProperty("distance", Math.sqrt(companion.distanceToSqr(pos.getCenter())));
        return seen;
    }

    private static JsonArray containerContents(Container container, int limit) {
        JsonArray contents = new JsonArray();
        for (int slot = 0; slot < container.getContainerSize() && contents.size() < limit; slot++) {
            var stack = container.getItem(slot);
            if (stack.isEmpty()) continue;
            JsonObject item = new JsonObject();
            item.addProperty("slot", slot);
            item.addProperty("item", BuiltInRegistries.ITEM.getKey(stack.getItem()).toString());
            item.addProperty("count", stack.getCount());
            contents.add(item);
        }
        return contents;
    }

    private static JsonArray nearbyMineableBlocks(CompanionEntity companion) {
        JsonArray resources = new JsonArray();
        BlockPos center = companion.blockPosition();
        List<BlockPos> candidates = new ArrayList<>();
        for (int y = -3; y <= 3; y++) {
            for (int x = -5; x <= 5; x++) {
                for (int z = -5; z <= 5; z++) {
                    BlockPos position = center.offset(x, y, z);
                    var state = companion.level().getBlockState(position);
                    if (!CompanionEntity.isMineable(state, true)
                        || state.getDestroySpeed(companion.level(), position) < 0.0F) {
                        continue;
                    }
                    candidates.add(position.immutable());
                }
            }
        }
        candidates.sort(Comparator.comparingDouble(position -> companion.distanceToSqr(position.getCenter())));
        for (BlockPos position : candidates.subList(0, Math.min(32, candidates.size()))) {
            var state = companion.level().getBlockState(position);
            JsonObject block = new JsonObject();
            block.addProperty("block", BuiltInRegistries.BLOCK.getKey(state.getBlock()).toString());
            block.addProperty("x", position.getX());
            block.addProperty("y", position.getY());
            block.addProperty("z", position.getZ());
            block.addProperty("distance", Math.sqrt(companion.distanceToSqr(position.getCenter())));
            block.addProperty("requires_player_request", false);
            resources.add(block);
        }
        return resources;
    }

    private static JsonArray nearbyPlacePositions(CompanionEntity companion) {
        JsonArray positions = new JsonArray();
        BlockPos center = companion.blockPosition();
        for (int radius = 1; radius <= 4 && positions.size() < 16; radius++) {
            for (int x = -radius; x <= radius && positions.size() < 16; x++) {
                for (int z = -radius; z <= radius && positions.size() < 16; z++) {
                    if (Math.max(Math.abs(x), Math.abs(z)) != radius) {
                        continue;
                    }
                    BlockPos target = center.offset(x, 0, z);
                    BlockPos support = target.below();
                    if (!companion.level().getBlockState(target).canBeReplaced()
                        || !companion.level().getBlockState(support).isFaceSturdy(
                            companion.level(), support, Direction.UP
                        )) {
                        continue;
                    }
                    JsonObject position = new JsonObject();
                    position.addProperty("x", target.getX());
                    position.addProperty("y", target.getY());
                    position.addProperty("z", target.getZ());
                    position.addProperty("distance", Math.sqrt(companion.distanceToSqr(target.getCenter())));
                    positions.add(position);
                }
            }
        }
        return positions;
    }
}
