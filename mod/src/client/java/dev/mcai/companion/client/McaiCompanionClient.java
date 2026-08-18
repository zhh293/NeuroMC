package dev.mcai.companion.client;

import dev.mcai.companion.client.render.CompanionRenderer;
import dev.mcai.companion.entity.ModEntities;
import net.fabricmc.api.ClientModInitializer;
import net.fabricmc.fabric.api.client.rendering.v1.EntityRendererRegistry;

public final class McaiCompanionClient implements ClientModInitializer {
    @Override
    public void onInitializeClient() {
        EntityRendererRegistry.register(ModEntities.COMPANION, CompanionRenderer::new);
    }
}

