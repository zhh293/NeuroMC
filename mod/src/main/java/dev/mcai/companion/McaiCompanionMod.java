package dev.mcai.companion;

import dev.mcai.companion.command.CompanionCommands;
import dev.mcai.companion.entity.CompanionEntity;
import dev.mcai.companion.entity.ModEntities;
import dev.mcai.companion.service.CompanionAutonomyController;
import dev.mcai.companion.service.CompanionChatListener;
import dev.mcai.companion.service.CompanionReflexController;
import dev.mcai.companion.service.CompanionSkillController;
import dev.mcai.companion.service.PendingActionTracker;
import net.fabricmc.api.ModInitializer;
import net.fabricmc.fabric.api.object.builder.v1.entity.FabricDefaultAttributeRegistry;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

public final class McaiCompanionMod implements ModInitializer {
    public static final String MOD_ID = "mcai_companion";
    public static final Logger LOGGER = LoggerFactory.getLogger(MOD_ID);

    @Override
    public void onInitialize() {
        FabricDefaultAttributeRegistry.register(ModEntities.COMPANION, CompanionEntity.createAttributes());
        CompanionCommands.register();
        CompanionChatListener.register();
        CompanionReflexController.register();
        CompanionAutonomyController.register();
        CompanionSkillController.register();
        PendingActionTracker.register();
        LOGGER.info("MCAI Cyber Companion initialized");
    }
}
