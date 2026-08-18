package dev.mcai.companion.config;

import com.google.gson.Gson;
import com.google.gson.GsonBuilder;
import dev.mcai.companion.McaiCompanionMod;
import net.fabricmc.loader.api.FabricLoader;

import java.io.IOException;
import java.io.Reader;
import java.io.Writer;
import java.nio.file.Files;
import java.nio.file.Path;

public final class CompanionConfig {
    private static final Gson GSON = new GsonBuilder().setPrettyPrinting().create();
    private static final Path PATH = FabricLoader.getInstance().getConfigDir().resolve("mcai-companion.json");
    private static CompanionConfig instance;

    public String serviceUrl = "http://127.0.0.1:8765";
    public String companionId = "lumi";
    public String sharedToken = "";
    public int requestTimeoutSeconds = 45;
    public double companionSearchRadius = 48.0D;
    public boolean autonomyEnabled = true;
    public int autonomyIntervalSeconds = 20;
    public int eventCooldownSeconds = 18;
    public boolean listenToNormalChat = true;
    public double normalChatRadius = 32.0D;

    public static synchronized CompanionConfig get() {
        if (instance == null) {
            instance = load();
        }
        return instance;
    }

    private static CompanionConfig load() {
        if (Files.exists(PATH)) {
            try (Reader reader = Files.newBufferedReader(PATH)) {
                CompanionConfig config = GSON.fromJson(reader, CompanionConfig.class);
                if (config != null) {
                    return config;
                }
            } catch (IOException exception) {
                McaiCompanionMod.LOGGER.warn("Could not read {}", PATH, exception);
            }
        }
        CompanionConfig config = new CompanionConfig();
        try {
            Files.createDirectories(PATH.getParent());
            try (Writer writer = Files.newBufferedWriter(PATH)) {
                GSON.toJson(config, writer);
            }
        } catch (IOException exception) {
            McaiCompanionMod.LOGGER.warn("Could not write default config {}", PATH, exception);
        }
        return config;
    }
}
