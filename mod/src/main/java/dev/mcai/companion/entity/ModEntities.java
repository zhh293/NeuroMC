package dev.mcai.companion.entity;

import dev.mcai.companion.McaiCompanionMod;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.entity.EntityType;
import net.minecraft.world.entity.MobCategory;
import net.minecraft.core.Registry;

public final class ModEntities {
    public static final EntityType<CompanionEntity> COMPANION = Registry.register(
        BuiltInRegistries.ENTITY_TYPE,
        ResourceLocation.fromNamespaceAndPath(McaiCompanionMod.MOD_ID, "companion"),
        EntityType.Builder.of(CompanionEntity::new, MobCategory.CREATURE)
            .sized(0.6F, 1.65F)
            .clientTrackingRange(10)
            .build("mcai_companion:companion")
    );

    private ModEntities() {
    }
}

