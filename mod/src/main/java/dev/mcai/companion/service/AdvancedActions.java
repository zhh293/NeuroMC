package dev.mcai.companion.service;

import com.google.gson.JsonObject;
import dev.mcai.companion.entity.CompanionEntity;
import net.minecraft.core.BlockPos;
import net.minecraft.core.NonNullList;
import net.minecraft.core.component.DataComponents;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.tags.BlockTags;
import net.minecraft.util.Mth;
import net.minecraft.world.Container;
import net.minecraft.world.SimpleContainer;
import net.minecraft.world.entity.EquipmentSlot;
import net.minecraft.world.item.ArmorItem;
import net.minecraft.world.item.BlockItem;
import net.minecraft.world.item.BowItem;
import net.minecraft.world.item.CrossbowItem;
import net.minecraft.world.item.DiggerItem;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.Items;
import net.minecraft.world.item.SwordItem;
import net.minecraft.world.item.crafting.CraftingInput;
import net.minecraft.world.item.crafting.CraftingRecipe;
import net.minecraft.world.item.crafting.Ingredient;
import net.minecraft.world.item.crafting.RecipeHolder;
import net.minecraft.world.item.crafting.RecipeType;
import net.minecraft.world.item.crafting.ShapedRecipe;
import net.minecraft.world.level.block.BedBlock;
import net.minecraft.world.level.block.Block;
import net.minecraft.world.level.block.ButtonBlock;
import net.minecraft.world.level.block.CropBlock;
import net.minecraft.world.level.block.DoorBlock;
import net.minecraft.world.level.block.FenceGateBlock;
import net.minecraft.world.level.block.LeverBlock;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.entity.AbstractFurnaceBlockEntity;
import net.minecraft.world.level.block.entity.BlockEntity;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.phys.BlockHitResult;
import net.minecraft.world.phys.Vec3;

import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

final class AdvancedActions {
    private AdvancedActions() { }

    static Result execute(String type, JsonObject args, CompanionEntity companion, ServerPlayer player) {
        return switch (type) {
            case "sort_inventory" -> sortInventory(companion);
            case "transfer_container" -> transferContainer(companion, player, args);
            case "sort_container" -> sortContainer(companion, player, args);
            case "use_furnace" -> useFurnace(companion, player, args);
            case "consume_item" -> consumeItem(companion, args);
            case "equip_best" -> equipBest(companion);
            case "farm_block" -> farmBlock(companion, player, args);
            case "interact_block" -> interactBlock(companion, player, args);
            case "sleep_nearby" -> sleepNearby(companion, args);
            case "craft_item" -> craftItem(companion, args);
            case "build_blueprint" -> buildBlueprint(companion, player, args);
            case "remember_waypoint" -> rememberWaypoint(companion, args);
            case "go_to_waypoint" -> goToWaypoint(companion, args);
            case "explore_route" -> exploreRoute(companion, args);
            default -> null;
        };
    }

    private static Result sortInventory(CompanionEntity companion) {
        SimpleContainer inventory = companion.getCompanionInventory();
        List<ItemStack> compacted = new ArrayList<>();
        for (int slot = 0; slot < inventory.getContainerSize(); slot++) {
            ItemStack remaining = inventory.getItem(slot).copy();
            if (remaining.isEmpty()) continue;
            for (ItemStack existing : compacted) {
                if (ItemStack.isSameItemSameComponents(existing, remaining)) {
                    int moved = Math.min(remaining.getCount(), existing.getMaxStackSize() - existing.getCount());
                    existing.grow(moved);
                    remaining.shrink(moved);
                }
                if (remaining.isEmpty()) break;
            }
            if (!remaining.isEmpty()) compacted.add(remaining);
        }
        compacted.sort(Comparator.comparing(stack -> BuiltInRegistries.ITEM.getKey(stack.getItem()).toString()));
        inventory.clearContent();
        for (int slot = 0; slot < compacted.size() && slot < inventory.getContainerSize(); slot++) {
            inventory.setItem(slot, compacted.get(slot));
        }
        inventory.setChanged();
        return Result.ok("背包已整理，共 " + compacted.size() + " 组物品");
    }

    private static Result transferContainer(CompanionEntity companion, ServerPlayer player, JsonObject args) {
        if (!player.mayBuild()) return Result.fail("玩家没有容器操作权限");
        BlockPos pos = position(args);
        if (!near(companion, pos, 6.0D)) return Result.fail("容器距离超过 6 格");
        BlockEntity blockEntity = companion.level().getBlockEntity(pos);
        if (!(blockEntity instanceof Container container) || blockEntity instanceof AbstractFurnaceBlockEntity) {
            return Result.fail("目标不是可存取容器");
        }
        String mode = string(args, "mode");
        int slot = integer(args, "slot", -1);
        int count = Mth.clamp(integer(args, "count", 1), 1, 64);
        if ("deposit".equals(mode)) {
            if (slot < 0 || slot >= companion.getCompanionInventory().getContainerSize()) return Result.fail("伙伴背包槽位无效");
            ItemStack source = companion.getCompanionInventory().getItem(slot);
            if (source.isEmpty()) return Result.fail("伙伴背包槽位为空");
            ItemStack moving = source.copyWithCount(Math.min(count, source.getCount()));
            int before = moving.getCount();
            insert(container, moving);
            int moved = before - moving.getCount();
            source.shrink(moved);
            container.setChanged();
            return moved > 0 ? Result.ok("向容器存入了 " + moved + " 个物品") : Result.fail("容器已满");
        }
        if (slot < 0 || slot >= container.getContainerSize()) return Result.fail("容器槽位无效");
        ItemStack source = container.getItem(slot);
        if (source.isEmpty()) return Result.fail("容器槽位为空");
        ItemStack moving = source.copyWithCount(Math.min(count, source.getCount()));
        int before = moving.getCount();
        ItemStack remainder = companion.getCompanionInventory().addItem(moving);
        int moved = before - remainder.getCount();
        source.shrink(moved);
        container.setChanged();
        return moved > 0 ? Result.ok("从容器取出了 " + moved + " 个物品") : Result.fail("伙伴背包已满");
    }

    private static Result sortContainer(CompanionEntity companion, ServerPlayer player, JsonObject args) {
        if (!player.mayBuild()) return Result.fail("玩家没有容器操作权限");
        BlockPos pos = position(args);
        if (!near(companion, pos, 6.0D)) return Result.fail("容器距离超过 6 格");
        BlockEntity blockEntity = companion.level().getBlockEntity(pos);
        if (!(blockEntity instanceof Container container) || blockEntity instanceof AbstractFurnaceBlockEntity) {
            return Result.fail("目标不是可整理容器");
        }
        List<ItemStack> compacted = new ArrayList<>();
        for (int slot = 0; slot < container.getContainerSize(); slot++) {
            ItemStack remaining = container.getItem(slot).copy();
            if (remaining.isEmpty()) continue;
            for (ItemStack existing : compacted) {
                if (ItemStack.isSameItemSameComponents(existing, remaining)) {
                    int moved = Math.min(remaining.getCount(), existing.getMaxStackSize() - existing.getCount());
                    existing.grow(moved);
                    remaining.shrink(moved);
                }
                if (remaining.isEmpty()) break;
            }
            if (!remaining.isEmpty()) compacted.add(remaining);
        }
        compacted.sort(Comparator.comparing(stack -> BuiltInRegistries.ITEM.getKey(stack.getItem()).toString()));
        container.clearContent();
        for (int slot = 0; slot < compacted.size() && slot < container.getContainerSize(); slot++) {
            container.setItem(slot, compacted.get(slot));
        }
        container.setChanged();
        return Result.ok("容器已整理，共 " + compacted.size() + " 组物品");
    }

    private static Result useFurnace(CompanionEntity companion, ServerPlayer player, JsonObject args) {
        if (!player.mayBuild()) return Result.fail("玩家没有熔炉操作权限");
        BlockPos pos = position(args);
        if (!near(companion, pos, 6.0D)) return Result.fail("熔炉距离超过 6 格");
        if (!(companion.level().getBlockEntity(pos) instanceof AbstractFurnaceBlockEntity furnace)) {
            return Result.fail("目标不是熔炉、烟熏炉或高炉");
        }
        String mode = string(args, "mode");
        if ("collect_output".equals(mode)) {
            ItemStack output = furnace.getItem(2);
            if (output.isEmpty()) return Result.fail("熔炉暂时没有产物");
            int before = output.getCount();
            ItemStack remainder = companion.getCompanionInventory().addItem(output.copy());
            int moved = before - remainder.getCount();
            output.shrink(moved);
            furnace.setChanged();
            return moved > 0 ? Result.ok("收取了 " + moved + " 个熔炼产物") : Result.fail("伙伴背包已满");
        }
        int inventorySlot = integer(args, "inventory_slot", -1);
        if (inventorySlot < 0 || inventorySlot >= companion.getCompanionInventory().getContainerSize()) return Result.fail("背包槽位无效");
        int furnaceSlot = "load_fuel".equals(mode) ? 1 : 0;
        ItemStack source = companion.getCompanionInventory().getItem(inventorySlot);
        if (source.isEmpty() || !furnace.canPlaceItem(furnaceSlot, source)) {
            return Result.fail(furnaceSlot == 1 ? "该物品不能作为燃料" : "该物品不能在这个炉子中熔炼");
        }
        ItemStack target = furnace.getItem(furnaceSlot);
        if (!target.isEmpty() && !ItemStack.isSameItemSameComponents(target, source)) return Result.fail("熔炉对应槽位已有其他物品");
        int space = target.isEmpty() ? source.getMaxStackSize() : target.getMaxStackSize() - target.getCount();
        int moved = Math.min(space, source.getCount());
        if (moved <= 0) return Result.fail("熔炉槽位已满");
        if (target.isEmpty()) furnace.setItem(furnaceSlot, source.copyWithCount(moved)); else target.grow(moved);
        source.shrink(moved);
        furnace.setChanged();
        return Result.ok((furnaceSlot == 1 ? "装入燃料 " : "装入原料 ") + moved + " 个");
    }

    private static Result consumeItem(CompanionEntity companion, JsonObject args) {
        int slot = integer(args, "inventory_slot", -1);
        if (slot < 0 || slot >= companion.getCompanionInventory().getContainerSize()) return Result.fail("背包槽位无效");
        ItemStack food = companion.getCompanionInventory().getItem(slot);
        var properties = food.get(DataComponents.FOOD);
        if (food.isEmpty() || properties == null) return Result.fail("指定槽位不是食物");
        if (companion.getHealth() >= companion.getMaxHealth() && !properties.canAlwaysEat()) return Result.fail("现在不需要进食");
        String name = food.getHoverName().getString();
        companion.eat(companion.level(), food);
        companion.heal(Math.max(1.0F, properties.nutrition() * 0.75F));
        companion.getCompanionInventory().setChanged();
        return Result.ok("吃了 " + name + "，当前生命 " + Math.round(companion.getHealth()) + "/" + Math.round(companion.getMaxHealth()));
    }

    private static Result equipBest(CompanionEntity companion) {
        int changed = 0;
        for (int slot = 0; slot < companion.getCompanionInventory().getContainerSize(); slot++) {
            ItemStack stack = companion.getCompanionInventory().getItem(slot);
            if (stack.isEmpty()) continue;
            EquipmentSlot target = null;
            int score = 0;
            if (stack.getItem() instanceof ArmorItem armor) {
                target = armor.getEquipmentSlot();
                score = armor.getDefense() * 100 + stack.getMaxDamage() - stack.getDamageValue();
            } else if (stack.is(Items.SHIELD)) {
                target = EquipmentSlot.OFFHAND;
                score = 100;
            } else if (stack.getItem() instanceof SwordItem || stack.getItem() instanceof DiggerItem
                || stack.getItem() instanceof BowItem || stack.getItem() instanceof CrossbowItem) {
                target = EquipmentSlot.MAINHAND;
                score = 10 + stack.getMaxDamage() - stack.getDamageValue();
            }
            if (target == null) continue;
            ItemStack equipped = companion.getItemBySlot(target);
            if (!equipped.isEmpty() && equipmentScore(equipped) >= score) continue;
            if (!equipped.isEmpty() && !canAccept(companion.getCompanionInventory(), equipped)) continue;
            ItemStack candidate = stack.copy();
            companion.getCompanionInventory().setItem(slot, ItemStack.EMPTY);
            if (!equipped.isEmpty()) companion.getCompanionInventory().addItem(equipped.copy());
            companion.setItemSlot(target, candidate);
            changed++;
        }
        return changed > 0 ? Result.ok("自动更换了 " + changed + " 件装备") : Result.fail("没有发现更合适的装备");
    }

    private static int equipmentScore(ItemStack stack) {
        if (stack.getItem() instanceof ArmorItem armor) return armor.getDefense() * 100 + stack.getMaxDamage() - stack.getDamageValue();
        if (stack.is(Items.SHIELD)) return 100;
        return 10 + stack.getMaxDamage() - stack.getDamageValue();
    }

    private static Result farmBlock(CompanionEntity companion, ServerPlayer player, JsonObject args) {
        if (!player.mayBuild()) return Result.fail("玩家没有农耕权限");
        BlockPos pos = position(args);
        if (!near(companion, pos, 6.0D)) return Result.fail("作物距离超过 6 格");
        BlockState state = companion.level().getBlockState(pos);
        if (!(state.getBlock() instanceof CropBlock crop) || !crop.isMaxAge(state)) return Result.fail("目标不是成熟作物");
        ServerLevel level = (ServerLevel) companion.level();
        List<ItemStack> drops = Block.getDrops(state, level, pos, level.getBlockEntity(pos), companion, companion.getMainHandItem());
        ItemStack replantedSeed = crop.getCloneItemStack(level, pos, state);
        for (ItemStack drop : drops) {
            if (!replantedSeed.isEmpty() && ItemStack.isSameItemSameComponents(drop, replantedSeed) && !drop.isEmpty()) {
                drop.shrink(1);
                break;
            }
        }
        level.setBlock(pos, crop.getStateForAge(0), 3);
        int collected = 0;
        for (ItemStack drop : drops) {
            ItemStack remainder = companion.getCompanionInventory().addItem(drop.copy());
            collected += drop.getCount() - remainder.getCount();
            if (!remainder.isEmpty()) Block.popResource(level, pos, remainder);
        }
        return Result.ok("收割并补种了作物，收进背包 " + collected + " 个物品");
    }

    private static Result interactBlock(CompanionEntity companion, ServerPlayer player, JsonObject args) {
        BlockPos pos = position(args);
        if (!near(companion, pos, 6.0D)) return Result.fail("交互目标距离超过 6 格");
        BlockState state = companion.level().getBlockState(pos);
        Block block = state.getBlock();
        if (!(block instanceof DoorBlock || block instanceof FenceGateBlock || block instanceof ButtonBlock || block instanceof LeverBlock)) {
            return Result.fail("只允许操作门、栅栏门、按钮和拉杆");
        }
        BlockHitResult hit = new BlockHitResult(Vec3.atCenterOf(pos), player.getDirection(), pos, false);
        var result = state.useWithoutItem(companion.level(), player, hit);
        return result.consumesAction() ? Result.ok("操作了 " + block.getName().getString()) : Result.fail("方块没有响应");
    }

    private static Result sleepNearby(CompanionEntity companion, JsonObject args) {
        BlockPos pos = position(args);
        if (!(companion.level().getBlockState(pos).getBlock() instanceof BedBlock)) return Result.fail("目标位置没有床");
        if (!near(companion, pos, 12.0D)) return Result.fail("床距离超过 12 格");
        companion.startRestingAt(pos);
        return Result.ok("正在走向床铺休息");
    }

    private static Result craftItem(CompanionEntity companion, JsonObject args) {
        String requested = string(args, "item");
        ResourceLocation id = ResourceLocation.tryParse(requested.contains(":") ? requested : "minecraft:" + requested);
        if (id == null) return Result.fail("物品或配方 ID 无效");
        int batches = Mth.clamp(integer(args, "batches", 1), 1, 8);
        List<RecipeHolder<CraftingRecipe>> recipes = companion.level().getRecipeManager().getAllRecipesFor(RecipeType.CRAFTING);
        RecipeHolder<CraftingRecipe> holder = recipes.stream().filter(candidate -> {
            ItemStack result = candidate.value().getResultItem(companion.registryAccess());
            return candidate.id().equals(id) || BuiltInRegistries.ITEM.getKey(result.getItem()).equals(id);
        }).findFirst().orElse(null);
        if (holder == null) return Result.fail("服务器配方表里没有找到 " + requested);
        if (requiresCraftingTable(holder.value()) && !hasNearbyCraftingTable(companion)) {
            return Result.fail("这个配方需要附近 6 格内有真实工作台");
        }
        int completed = 0;
        String outputName = requested;
        for (int batch = 0; batch < batches; batch++) {
            CraftAttempt attempt = prepareCraft(companion, holder.value());
            if (attempt == null) break;
            ItemStack output = holder.value().assemble(attempt.input(), companion.registryAccess());
            if (output.isEmpty() || !canAccept(companion.getCompanionInventory(), output)) break;
            outputName = output.getHoverName().getString();
            for (int slot : attempt.inventorySlots()) if (slot >= 0) companion.getCompanionInventory().getItem(slot).shrink(1);
            companion.getCompanionInventory().addItem(output.copy());
            NonNullList<ItemStack> remaining = holder.value().getRemainingItems(attempt.input());
            for (ItemStack stack : remaining) {
                if (!stack.isEmpty()) {
                    ItemStack rest = companion.getCompanionInventory().addItem(stack.copy());
                    if (!rest.isEmpty()) companion.spawnAtLocation(rest);
                }
            }
            completed++;
        }
        return completed > 0
            ? Result.ok("按服务器配方完成 " + completed + " 批 " + outputName, completed)
            : Result.fail("材料不足、背包已满或配方无法摆放");
    }

    private static boolean requiresCraftingTable(CraftingRecipe recipe) {
        if (recipe instanceof ShapedRecipe shaped) {
            return shaped.getWidth() > 2 || shaped.getHeight() > 2;
        }
        long ingredients = recipe.getIngredients().stream().filter(ingredient -> !ingredient.isEmpty()).count();
        return ingredients > 4;
    }

    private static boolean hasNearbyCraftingTable(CompanionEntity companion) {
        BlockPos center = companion.blockPosition();
        for (int y = -2; y <= 2; y++) {
            for (int x = -6; x <= 6; x++) {
                for (int z = -6; z <= 6; z++) {
                    if (companion.level().getBlockState(center.offset(x, y, z)).is(Blocks.CRAFTING_TABLE)) {
                        return true;
                    }
                }
            }
        }
        return false;
    }

    private static CraftAttempt prepareCraft(CompanionEntity companion, CraftingRecipe recipe) {
        int width = recipe instanceof ShapedRecipe shaped ? shaped.getWidth() : 3;
        int height = recipe instanceof ShapedRecipe shaped ? shaped.getHeight() : 3;
        List<Ingredient> ingredients = recipe.getIngredients();
        int gridSize = width * height;
        List<ItemStack> grid = new ArrayList<>();
        List<Integer> slots = new ArrayList<>();
        Map<Integer, Integer> reserved = new HashMap<>();
        for (int index = 0; index < gridSize; index++) {
            Ingredient ingredient = index < ingredients.size() ? ingredients.get(index) : Ingredient.EMPTY;
            if (ingredient.isEmpty()) {
                grid.add(ItemStack.EMPTY);
                slots.add(-1);
                continue;
            }
            int chosen = findIngredient(companion.getCompanionInventory(), ingredient, reserved);
            if (chosen < 0) return null;
            reserved.put(chosen, reserved.getOrDefault(chosen, 0) + 1);
            grid.add(companion.getCompanionInventory().getItem(chosen).copyWithCount(1));
            slots.add(chosen);
        }
        CraftingInput input = CraftingInput.of(width, height, grid);
        if (!recipe.matches(input, companion.level())) return null;
        return new CraftAttempt(input, slots);
    }

    private static int findIngredient(Container inventory, Ingredient ingredient, Map<Integer, Integer> reserved) {
        for (int slot = 0; slot < inventory.getContainerSize(); slot++) {
            ItemStack stack = inventory.getItem(slot);
            if (ingredient.test(stack) && stack.getCount() > reserved.getOrDefault(slot, 0)) return slot;
        }
        return -1;
    }

    private static Result buildBlueprint(CompanionEntity companion, ServerPlayer player, JsonObject args) {
        if (!player.mayBuild()) return Result.fail("玩家没有建造权限");
        int slot = integer(args, "material_slot", -1);
        if (slot < 0 || slot >= companion.getCompanionInventory().getContainerSize()) return Result.fail("建材槽位无效");
        ItemStack stack = companion.getCompanionInventory().getItem(slot);
        if (!(stack.getItem() instanceof BlockItem blockItem) || !safeMaterial(blockItem.getBlock().defaultBlockState())) return Result.fail("该槽位不是安全建材");
        BlockPos anchor = position(args);
        if (!near(companion, anchor, 8.0D)) return Result.fail("蓝图锚点距离超过 8 格");
        int size = Mth.clamp(integer(args, "size", 3), 1, 5);
        List<BlockPos> blueprint = blueprint(string(args, "blueprint"), anchor, size);
        int budget = Math.min(32, Math.min(stack.getCount(), blueprint.size()));
        int placed = 0;
        for (BlockPos pos : blueprint) {
            if (placed >= budget || companion.distanceToSqr(pos.getCenter()) > 100.0D) break;
            BlockState state = blockItem.getBlock().defaultBlockState();
            if (companion.level().getBlockState(pos).canBeReplaced() && state.canSurvive(companion.level(), pos)
                && companion.level().getEntities(companion, new net.minecraft.world.phys.AABB(pos)).isEmpty()
                && companion.level().setBlock(pos, state, 3)) placed++;
        }
        stack.shrink(placed);
        return placed > 0 ? Result.ok("按蓝图放置了 " + placed + " 个方块") : Result.fail("蓝图位置没有安全可放置空位");
    }

    private static List<BlockPos> blueprint(String kind, BlockPos anchor, int size) {
        List<BlockPos> positions = new ArrayList<>();
        // Clamp size so the largest possible blueprint stays within the 32-block
        // budget enforced by buildBlueprint. A 5x5 house with 3-tall walls + roof
        // is ~5*5 (roof) + 4*5*3 (walls minus door) = 25 + 60 - 1 = 84; we cap
        // size at 4 to stay under 32 budget for shelter.
        int s = Math.max(1, Math.min(4, size));
        switch (kind) {
            case "marker" -> { for (int y = 0; y < size; y++) positions.add(anchor.above(y)); }
            case "wall" -> { for (int x = 0; x < size; x++) for (int y = 0; y < Math.min(3, size); y++) positions.add(anchor.offset(x, y, 0)); }
            case "floor" -> { for (int x = 0; x < size; x++) for (int z = 0; z < size; z++) positions.add(anchor.offset(x, 0, z)); }
            case "shelter" -> {
                // Proper small house: floor + 3-tall walls + roof, with a 1x2 door
                // gap on the +X face. Looks like a hut instead of a 1-tall fence ring.
                int wallHeight = 3;
                int doorZ = s / 2;  // door is on the +X wall, roughly centered in Z
                // Floor
                for (int x = 0; x < s; x++) for (int z = 0; z < s; z++) {
                    positions.add(anchor.offset(x, 0, z));
                }
                // Walls (skip door gap on +X face)
                for (int y = 1; y <= wallHeight; y++) {
                    for (int x = 0; x < s; x++) {
                        for (int z = 0; z < s; z++) {
                            boolean onPerimeter = (x == 0 || x == s - 1 || z == 0 || z == s - 1);
                            if (!onPerimeter) continue;
                            // Door gap: 1 wide (doorZ) and 2 tall (y=1, y=2) on +X face (x == s-1)
                            boolean isDoorBlock = (x == s - 1 && z == doorZ && (y == 1 || y == 2));
                            if (isDoorBlock) continue;
                            positions.add(anchor.offset(x, y, z));
                        }
                    }
                }
                // Roof: cover top
                for (int x = 0; x < s; x++) for (int z = 0; z < s; z++) {
                    positions.add(anchor.offset(x, wallHeight + 1, z));
                }
            }
            default -> { }
        }
        return positions;
    }

    private static Result rememberWaypoint(CompanionEntity companion, JsonObject args) {
        String name = string(args, "name").trim();
        BlockPos pos = args.has("x") && args.has("y") && args.has("z") ? position(args) : companion.blockPosition();
        companion.rememberWaypoint(name, pos);
        return Result.ok("记住地标“" + name + "” @ " + pos.toShortString());
    }

    private static Result goToWaypoint(CompanionEntity companion, JsonObject args) {
        String name = string(args, "name").trim();
        BlockPos pos = companion.getWaypoint(name);
        if (pos == null) return Result.fail("没有名为“" + name + "”的地标");
        companion.roamFreely();
        companion.getNavigation().moveTo(pos.getX() + 0.5D, pos.getY(), pos.getZ() + 0.5D, 1.0D);
        return Result.ok("开始前往地标“" + name + "”");
    }

    private static Result exploreRoute(CompanionEntity companion, JsonObject args) {
        double radius = Mth.clamp(args.has("radius") ? args.get("radius").getAsDouble() : 12.0D, 4.0D, 16.0D);
        companion.rememberWaypoint("最近出发点", companion.blockPosition());
        double angle = companion.getRandom().nextDouble() * Math.PI * 2.0D;
        double x = companion.getX() + Math.cos(angle) * radius;
        double z = companion.getZ() + Math.sin(angle) * radius;
        companion.roamFreely();
        companion.getNavigation().moveTo(x, companion.getY(), z, 0.9D);
        return Result.ok("开始探索一条新路线，已记住最近出发点");
    }

    private static void insert(Container container, ItemStack moving) {
        for (int slot = 0; slot < container.getContainerSize() && !moving.isEmpty(); slot++) {
            if (!container.canPlaceItem(slot, moving)) continue;
            ItemStack existing = container.getItem(slot);
            if (existing.isEmpty()) {
                int moved = Math.min(moving.getCount(), moving.getMaxStackSize());
                container.setItem(slot, moving.copyWithCount(moved));
                moving.shrink(moved);
            } else if (ItemStack.isSameItemSameComponents(existing, moving)) {
                int moved = Math.min(moving.getCount(), existing.getMaxStackSize() - existing.getCount());
                existing.grow(moved);
                moving.shrink(moved);
            }
        }
    }

    private static boolean canAccept(Container inventory, ItemStack output) {
        for (int slot = 0; slot < inventory.getContainerSize(); slot++) {
            ItemStack existing = inventory.getItem(slot);
            if (existing.isEmpty() || (ItemStack.isSameItemSameComponents(existing, output)
                && existing.getCount() + output.getCount() <= existing.getMaxStackSize())) return true;
        }
        return false;
    }

    private static boolean safeMaterial(BlockState state) {
        return state.is(BlockTags.PLANKS) || state.is(BlockTags.WOOL)
            || state.is(net.minecraft.world.level.block.Blocks.COBBLESTONE)
            || state.is(net.minecraft.world.level.block.Blocks.STONE)
            || state.is(net.minecraft.world.level.block.Blocks.DIRT)
            || state.is(net.minecraft.world.level.block.Blocks.GLASS);
    }

    private static BlockPos position(JsonObject args) {
        return BlockPos.containing(args.get("x").getAsDouble(), args.get("y").getAsDouble(), args.get("z").getAsDouble());
    }

    private static boolean near(CompanionEntity companion, BlockPos pos, double distance) {
        return companion.distanceToSqr(pos.getCenter()) <= distance * distance;
    }

    private static int integer(JsonObject args, String key, int fallback) { return args.has(key) ? args.get(key).getAsInt() : fallback; }
    private static String string(JsonObject args, String key) { return args.has(key) ? args.get(key).getAsString() : ""; }

    record Result(boolean success, String detail, int affected) {
        static Result ok(String detail) { return new Result(true, detail, 1); }
        static Result ok(String detail, int affected) { return new Result(true, detail, Math.max(0, affected)); }
        static Result fail(String detail) { return new Result(false, detail, 0); }
    }

    private record CraftAttempt(CraftingInput input, List<Integer> inventorySlots) { }
}
