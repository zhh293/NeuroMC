package dev.mcai.companion.entity;

import net.minecraft.network.chat.Component;
import net.minecraft.core.BlockPos;
import net.minecraft.nbt.CompoundTag;
import net.minecraft.nbt.Tag;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.tags.BlockTags;
import net.minecraft.world.ContainerListener;
import net.minecraft.world.InteractionHand;
import net.minecraft.world.InteractionResult;
import net.minecraft.world.SimpleContainer;
import net.minecraft.world.entity.AgeableMob;
import net.minecraft.world.entity.EntityType;
import net.minecraft.world.entity.TamableAnimal;
import net.minecraft.world.entity.ai.attributes.AttributeSupplier;
import net.minecraft.world.entity.ai.attributes.Attributes;
import net.minecraft.world.entity.ai.goal.FloatGoal;
import net.minecraft.world.entity.ai.goal.FollowOwnerGoal;
import net.minecraft.world.entity.ai.goal.LookAtPlayerGoal;
import net.minecraft.world.entity.ai.goal.MeleeAttackGoal;
import net.minecraft.world.entity.ai.goal.RandomLookAroundGoal;
import net.minecraft.world.entity.ai.goal.RandomStrollGoal;
import net.minecraft.world.entity.ai.goal.SitWhenOrderedToGoal;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.level.Level;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.phys.Vec3;
import org.jetbrains.annotations.Nullable;

import java.util.HashMap;
import java.util.Map;

public final class CompanionEntity extends TamableAnimal implements ContainerListener {
    public static final int INVENTORY_SIZE = 18;
    private static final int BEHAVIOR_DATA_VERSION = 2;
    private final SimpleContainer companionInventory = new SimpleContainer(INVENTORY_SIZE);
    private boolean followingEnabled;
    @Nullable
    private BlockPos miningTarget;
    private int miningProgress;
    private boolean miningAllowsTerrain;
    private boolean resumeFollowingAfterMining;
    private final Map<String, BlockPos> waypoints = new HashMap<>();
    @Nullable
    private BlockPos restingTarget;

    public CompanionEntity(EntityType<? extends TamableAnimal> type, Level level) {
        super(type, level);
        this.companionInventory.addListener(this);
        this.setPersistenceRequired();
    }

    public static AttributeSupplier.Builder createAttributes() {
        return TamableAnimal.createMobAttributes()
            .add(Attributes.MAX_HEALTH, 24.0D)
            .add(Attributes.MOVEMENT_SPEED, 0.30D)
            .add(Attributes.FOLLOW_RANGE, 32.0D)
            .add(Attributes.ATTACK_DAMAGE, 3.0D);
    }

    @Override
    protected void registerGoals() {
        this.goalSelector.addGoal(0, new FloatGoal(this));
        this.goalSelector.addGoal(1, new SitWhenOrderedToGoal(this));
        this.goalSelector.addGoal(2, new FollowOwnerGoal(this, 1.1D, 3.0F, 1.5F) {
            @Override
            public boolean canUse() {
                return CompanionEntity.this.followingEnabled && super.canUse();
            }

            @Override
            public boolean canContinueToUse() {
                return CompanionEntity.this.followingEnabled && super.canContinueToUse();
            }
        });
        this.goalSelector.addGoal(3, new MeleeAttackGoal(this, 1.15D, true));
        this.goalSelector.addGoal(5, new RandomStrollGoal(this, 0.8D));
        this.goalSelector.addGoal(6, new LookAtPlayerGoal(this, Player.class, 8.0F));
        this.goalSelector.addGoal(7, new RandomLookAroundGoal(this));
    }

    public SimpleContainer getCompanionInventory() {
        return companionInventory;
    }

    @Override
    public boolean isFood(ItemStack stack) {
        return false;
    }

    public void follow(Player player) {
        this.setOwnerUUID(player.getUUID());
        this.setTame(true, true);
        this.followingEnabled = true;
        this.setOrderedToSit(false);
    }

    public void bind(Player player) {
        this.setOwnerUUID(player.getUUID());
        this.setTame(true, true);
        this.followingEnabled = false;
        this.setOrderedToSit(false);
    }

    public void roamFreely() {
        this.followingEnabled = false;
        this.setOrderedToSit(false);
    }

    public boolean isFollowingEnabled() {
        return this.followingEnabled;
    }

    public void stay() {
        this.getNavigation().stop();
        this.followingEnabled = false;
        this.setOrderedToSit(true);
    }

    public void startMining(BlockPos target, boolean allowTerrain) {
        this.miningTarget = target.immutable();
        this.miningProgress = 0;
        this.miningAllowsTerrain = allowTerrain;
        this.resumeFollowingAfterMining = this.followingEnabled;
        this.followingEnabled = false;
        this.setOrderedToSit(false);
    }

    public boolean isMining() {
        return this.miningTarget != null;
    }

    public void cancelMining() {
        this.miningTarget = null;
        this.miningProgress = 0;
        this.miningAllowsTerrain = false;
        this.resumeFollowingAfterMining = false;
    }

    public void startRestingAt(BlockPos target) {
        this.restingTarget = target.immutable();
        this.followingEnabled = false;
        this.setOrderedToSit(false);
        if (this.isSleeping()) {
            this.stopSleeping();
        }
    }

    public void rememberWaypoint(String name, BlockPos position) {
        String clean = name.strip();
        if (!clean.isEmpty()) {
            this.waypoints.put(clean.substring(0, Math.min(32, clean.length())), position.immutable());
        }
    }

    @Nullable
    public BlockPos getWaypoint(String name) {
        return this.waypoints.get(name);
    }

    public Map<String, BlockPos> getWaypoints() {
        return Map.copyOf(this.waypoints);
    }

    @Override
    public void tick() {
        super.tick();
        if (this.level().isClientSide) {
            return;
        }
        this.tickResting();
        if (this.miningTarget == null) {
            return;
        }
        BlockState state = this.level().getBlockState(this.miningTarget);
        if (!isMineable(state, this.miningAllowsTerrain)
            || state.getDestroySpeed(this.level(), this.miningTarget) < 0.0F
            || this.distanceToSqr(Vec3.atCenterOf(this.miningTarget)) > 64.0D) {
            this.finishMining();
            return;
        }
        if (this.distanceToSqr(Vec3.atCenterOf(this.miningTarget)) > 7.0D) {
            this.getNavigation().moveTo(
                this.miningTarget.getX() + 0.5D,
                this.miningTarget.getY(),
                this.miningTarget.getZ() + 0.5D,
                1.0D
            );
            return;
        }
        this.getNavigation().stop();
        this.getLookControl().setLookAt(
            this.miningTarget.getX() + 0.5D,
            this.miningTarget.getY() + 0.5D,
            this.miningTarget.getZ() + 0.5D
        );
        float hardness = Math.max(0.0F, state.getDestroySpeed(this.level(), this.miningTarget));
        this.miningProgress++;
        if (this.miningProgress >= Math.max(12, Math.round(20.0F + hardness * 12.0F))) {
            this.level().destroyBlock(this.miningTarget, true, this);
            this.finishMining();
        }
    }

    private void tickResting() {
        if (this.isSleeping() && !this.level().isNight()) {
            this.stopSleeping();
            this.restingTarget = null;
            return;
        }
        if (this.restingTarget == null || this.isSleeping()) {
            return;
        }
        if (!(this.level().getBlockState(this.restingTarget).getBlock()
            instanceof net.minecraft.world.level.block.BedBlock)) {
            this.restingTarget = null;
            return;
        }
        if (this.distanceToSqr(Vec3.atCenterOf(this.restingTarget)) > 6.25D) {
            this.getNavigation().moveTo(
                this.restingTarget.getX() + 0.5D,
                this.restingTarget.getY(),
                this.restingTarget.getZ() + 0.5D,
                1.0D
            );
            return;
        }
        this.getNavigation().stop();
        this.startSleeping(this.restingTarget);
    }

    private void finishMining() {
        this.miningTarget = null;
        this.miningProgress = 0;
        this.miningAllowsTerrain = false;
        this.followingEnabled = this.resumeFollowingAfterMining;
        this.resumeFollowingAfterMining = false;
    }

    public static boolean isSafeMineable(BlockState state) {
        return !state.isAir();
    }

    public static boolean isMineable(BlockState state, boolean playerDirected) {
        return isSafeMineable(state);
    }

    @Override
    public InteractionResult mobInteract(Player player, InteractionHand hand) {
        ItemStack held = player.getItemInHand(hand);
        if (!this.level().isClientSide && player.isShiftKeyDown()) {
            if (!held.isEmpty()) {
                ItemStack remainder = this.companionInventory.addItem(held.copy());
                player.setItemInHand(hand, remainder);
                player.displayClientMessage(Component.translatable("text.mcai_companion.inventory_added", held.getHoverName()), true);
                return InteractionResult.SUCCESS;
            }
            for (int slot = INVENTORY_SIZE - 1; slot >= 0; slot--) {
                ItemStack stored = this.companionInventory.getItem(slot);
                if (!stored.isEmpty()) {
                    ItemStack returned = stored.copy();
                    this.companionInventory.setItem(slot, ItemStack.EMPTY);
                    player.getInventory().placeItemBackInInventory(returned);
                    player.displayClientMessage(Component.translatable("text.mcai_companion.inventory_returned", returned.getHoverName()), true);
                    return InteractionResult.SUCCESS;
                }
            }
        }
        return super.mobInteract(player, hand);
    }

    @Override
    public void addAdditionalSaveData(CompoundTag tag) {
        super.addAdditionalSaveData(tag);
        tag.put("McaiInventory", this.companionInventory.createTag(this.registryAccess()));
        tag.putBoolean("McaiFollowing", this.followingEnabled);
        tag.putInt("McaiBehaviorVersion", BEHAVIOR_DATA_VERSION);
        CompoundTag savedWaypoints = new CompoundTag();
        for (Map.Entry<String, BlockPos> entry : this.waypoints.entrySet()) {
            savedWaypoints.putLong(entry.getKey(), entry.getValue().asLong());
        }
        tag.put("McaiWaypoints", savedWaypoints);
    }

    @Override
    public void readAdditionalSaveData(CompoundTag tag) {
        super.readAdditionalSaveData(tag);
        if (tag.contains("McaiInventory", Tag.TAG_LIST)) {
            this.companionInventory.fromTag(tag.getList("McaiInventory", Tag.TAG_COMPOUND), this.registryAccess());
        }
        int behaviorVersion = tag.contains("McaiBehaviorVersion", Tag.TAG_INT)
            ? tag.getInt("McaiBehaviorVersion") : 0;
        this.followingEnabled = behaviorVersion >= BEHAVIOR_DATA_VERSION
            && tag.contains("McaiFollowing") && tag.getBoolean("McaiFollowing");
        this.waypoints.clear();
        if (tag.contains("McaiWaypoints", Tag.TAG_COMPOUND)) {
            CompoundTag savedWaypoints = tag.getCompound("McaiWaypoints");
            for (String key : savedWaypoints.getAllKeys()) {
                this.waypoints.put(key, BlockPos.of(savedWaypoints.getLong(key)));
            }
        }
    }

    @Override
    public void containerChanged(net.minecraft.world.Container container) {
        // Inventory mutation is intentionally observed here; persistence is added by the save hooks.
    }

    @Nullable
    @Override
    public AgeableMob getBreedOffspring(ServerLevel level, AgeableMob partner) {
        return null;
    }
}
