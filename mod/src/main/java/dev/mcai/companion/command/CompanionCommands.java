package dev.mcai.companion.command;

import com.mojang.brigadier.arguments.StringArgumentType;
import com.mojang.brigadier.arguments.IntegerArgumentType;
import com.mojang.brigadier.context.CommandContext;
import dev.mcai.companion.config.CompanionConfig;
import dev.mcai.companion.entity.CompanionEntity;
import dev.mcai.companion.entity.ModEntities;
import dev.mcai.companion.service.CompanionServiceClient;
import net.fabricmc.fabric.api.command.v2.CommandRegistrationCallback;
import net.minecraft.commands.CommandSourceStack;
import net.minecraft.commands.Commands;
import net.minecraft.network.chat.Component;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.world.entity.EquipmentSlot;
import net.minecraft.world.item.ItemStack;

import java.util.Comparator;

public final class CompanionCommands {
    private CompanionCommands() {
    }

    public static void register() {
        CommandRegistrationCallback.EVENT.register((dispatcher, registryAccess, environment) -> dispatcher.register(
            Commands.literal("companion")
                .then(Commands.literal("spawn").executes(CompanionCommands::spawn))
                .then(Commands.literal("say")
                    .then(Commands.argument("message", StringArgumentType.greedyString()).executes(CompanionCommands::say)))
                .then(Commands.literal("chat")
                    .then(Commands.argument("message", StringArgumentType.greedyString()).executes(CompanionCommands::say)))
                .then(Commands.literal("follow").executes(context -> direct(context, true)))
                .then(Commands.literal("stay").executes(context -> direct(context, false)))
                .then(Commands.literal("status").executes(CompanionCommands::status))
                .then(Commands.literal("inventory").executes(CompanionCommands::inventory))
                .then(Commands.literal("hand")
                    .then(Commands.argument("slot", IntegerArgumentType.integer(0, CompanionEntity.INVENTORY_SIZE - 1))
                        .executes(CompanionCommands::hand)))
                .then(Commands.literal("waypoints").executes(CompanionCommands::waypoints))
        ));
    }

    private static int spawn(CommandContext<CommandSourceStack> context) throws com.mojang.brigadier.exceptions.CommandSyntaxException {
        ServerPlayer player = context.getSource().getPlayerOrException();
        CompanionEntity entity = ModEntities.COMPANION.create(player.serverLevel());
        if (entity == null) {
            return 0;
        }
        entity.moveTo(player.getX() + 1.0D, player.getY(), player.getZ() + 1.0D, player.getYRot(), 0.0F);
        entity.setCustomName(Component.literal("露米"));
        entity.setCustomNameVisible(true);
        entity.bind(player);
        player.serverLevel().addFreshEntity(entity);
        context.getSource().sendSuccess(() -> Component.translatable("text.mcai_companion.spawned"), false);
        return 1;
    }

    private static int say(CommandContext<CommandSourceStack> context) throws com.mojang.brigadier.exceptions.CommandSyntaxException {
        ServerPlayer player = context.getSource().getPlayerOrException();
        CompanionEntity companion = nearest(player);
        if (companion == null) {
            context.getSource().sendFailure(Component.translatable("text.mcai_companion.no_companion"));
            return 0;
        }
        String message = StringArgumentType.getString(context, "message");
        context.getSource().sendSuccess(() -> Component.literal("<" + player.getGameProfile().getName() + "> " + message), false);
        CompanionServiceClient.chat(companion, player, message);
        return 1;
    }

    private static int direct(CommandContext<CommandSourceStack> context, boolean follow) throws com.mojang.brigadier.exceptions.CommandSyntaxException {
        ServerPlayer player = context.getSource().getPlayerOrException();
        CompanionEntity companion = nearest(player);
        if (companion == null) {
            context.getSource().sendFailure(Component.translatable("text.mcai_companion.no_companion"));
            return 0;
        }
        if (follow) {
            companion.follow(player);
            context.getSource().sendSuccess(() -> Component.literal("露米开始跟随你。"), false);
        } else {
            companion.stay();
            context.getSource().sendSuccess(() -> Component.literal("露米会留在这里。"), false);
        }
        return 1;
    }

    private static int status(CommandContext<CommandSourceStack> context) throws com.mojang.brigadier.exceptions.CommandSyntaxException {
        ServerPlayer player = context.getSource().getPlayerOrException();
        CompanionEntity companion = nearest(player);
        if (companion == null) {
            context.getSource().sendFailure(Component.translatable("text.mcai_companion.no_companion"));
            return 0;
        }
        CompanionConfig config = CompanionConfig.get();
        String message = "露米 | 生命 " + Math.round(companion.getHealth()) + "/" + Math.round(companion.getMaxHealth())
            + " | 背包 " + countItems(companion) + "/" + companion.getCompanionInventory().getContainerSize()
            + " | " + (companion.isOrderedToSit() ? "停留" : companion.isFollowingEnabled() ? "跟随" : "自由活动")
            + " | AI " + config.serviceUrl;
        context.getSource().sendSuccess(() -> Component.literal(message), false);
        return 1;
    }

    private static int inventory(CommandContext<CommandSourceStack> context) throws com.mojang.brigadier.exceptions.CommandSyntaxException {
        ServerPlayer player = context.getSource().getPlayerOrException();
        CompanionEntity companion = nearest(player);
        if (companion == null) {
            context.getSource().sendFailure(Component.translatable("text.mcai_companion.no_companion"));
            return 0;
        }
        StringBuilder contents = new StringBuilder("伙伴背包：");
        int occupied = 0;
        for (int slot = 0; slot < companion.getCompanionInventory().getContainerSize(); slot++) {
            var stack = companion.getCompanionInventory().getItem(slot);
            if (stack.isEmpty()) {
                continue;
            }
            if (occupied++ > 0) {
                contents.append("，");
            }
            contents.append("[").append(slot).append("] ")
                .append(stack.getHoverName().getString()).append(" ×").append(stack.getCount());
        }
        if (occupied == 0) {
            contents.append("空");
        }
        context.getSource().sendSuccess(() -> Component.literal(contents.toString()), false);
        return 1;
    }

    private static int hand(CommandContext<CommandSourceStack> context) throws com.mojang.brigadier.exceptions.CommandSyntaxException {
        ServerPlayer player = context.getSource().getPlayerOrException();
        CompanionEntity companion = nearest(player);
        if (companion == null) {
            context.getSource().sendFailure(Component.translatable("text.mcai_companion.no_companion"));
            return 0;
        }
        int slot = IntegerArgumentType.getInteger(context, "slot");
        ItemStack selected = companion.getCompanionInventory().getItem(slot);
        if (selected.isEmpty()) {
            context.getSource().sendFailure(Component.literal("伙伴背包槽位 " + slot + " 是空的。"));
            return 0;
        }
        ItemStack previous = companion.getItemBySlot(EquipmentSlot.MAINHAND).copy();
        companion.setItemSlot(EquipmentSlot.MAINHAND, selected.copy());
        companion.getCompanionInventory().setItem(slot, previous);
        context.getSource().sendSuccess(
            () -> Component.literal("露米现在手持 " + selected.getHoverName().getString() + "。"), false
        );
        return 1;
    }

    private static int waypoints(CommandContext<CommandSourceStack> context) throws com.mojang.brigadier.exceptions.CommandSyntaxException {
        ServerPlayer player = context.getSource().getPlayerOrException();
        CompanionEntity companion = nearest(player);
        if (companion == null) {
            context.getSource().sendFailure(Component.translatable("text.mcai_companion.no_companion"));
            return 0;
        }
        if (companion.getWaypoints().isEmpty()) {
            context.getSource().sendSuccess(() -> Component.literal("露米还没有记住地标。"), false);
            return 1;
        }
        StringBuilder text = new StringBuilder("露米记住的地标：");
        companion.getWaypoints().forEach((name, pos) -> text.append(" ").append(name)
            .append("(").append(pos.toShortString()).append(")"));
        context.getSource().sendSuccess(() -> Component.literal(text.toString()), false);
        return 1;
    }

    private static CompanionEntity nearest(ServerPlayer player) {
        double radius = CompanionConfig.get().companionSearchRadius;
        return player.serverLevel().getEntitiesOfClass(
            CompanionEntity.class,
            player.getBoundingBox().inflate(radius),
            entity -> entity.isAlive() && (entity.getOwnerUUID() == null || entity.getOwnerUUID().equals(player.getUUID()))
        ).stream().min(Comparator.comparingDouble(player::distanceToSqr)).orElse(null);
    }

    private static int countItems(CompanionEntity companion) {
        int occupied = 0;
        for (int slot = 0; slot < companion.getCompanionInventory().getContainerSize(); slot++) {
            if (!companion.getCompanionInventory().getItem(slot).isEmpty()) {
                occupied++;
            }
        }
        return occupied;
    }
}
