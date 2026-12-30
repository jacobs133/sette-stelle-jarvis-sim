import { afterEach, describe, expect, it, vi } from "vitest";
import {
  HttpAdapter,
  mapBackendSettingsToFrontend,
  mapFrontendSettingsToBackend,
  parseChatStreamMetaHeaders,
} from "@/lib/jarvis/api";

describe("settings persistence & unlimited message streaming", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("maps settings cleanly between frontend camelCase and backend snake_case", () => {
    const backendPayload = mapFrontendSettingsToBackend({
      theme: "chiaro",
      adapter: "demo",
      temperature: 0.4,
      context: 32768,
      voiceMode: "wake_word",
      voiceEnabled: true,
      micEnabled: true,
      pushToTalkEnabled: true,
      wakeWordEnabled: true,
      wakeWordThreshold: 0.42,
      wakeWordConfirmationFrames: 3,
      wakeWordNoiseFloor: 0.012,
      followUpWindowS: 24,
      sttModel: "medium",
      voiceDevice: "cuda",
      ttsVoice: "it_IT-riccardo-x_low",
      ttsSpeed: 1.2,
      ttsVolume: 0.8,
      microphoneDeviceId: "usb-mic-1",
      voiceLanguage: "en",
      voiceMaxAudioSeconds: 60,
      vadThreshold: 0.4,
      chatShowMemoryHint: false,
      chatHistoryWindow: 0,
    });

    expect(backendPayload["theme"]).toBe("light");
    expect(backendPayload["adapter"]).toBe("mock");
    expect(backendPayload["voice_mode"]).toBe("wake_word");
    expect(backendPayload["voice"]).toBe(true);
    expect(backendPayload["microphone"]).toBe(true);
    expect(backendPayload["push_to_talk"]).toBe(true);
    expect(backendPayload["wake_word"]).toBe(true);
    expect(backendPayload["wake_word_threshold"]).toBe(0.42);
    expect(backendPayload["wake_word_confirmation_frames"]).toBe(3);
    expect(backendPayload["wake_word_noise_floor"]).toBe(0.012);
    expect(backendPayload["follow_up_window_s"]).toBe(24);
    expect(backendPayload["voice_engine"]).toEqual({ stt_model: "medium", device: "cuda" });
    expect(backendPayload["tts_voice"]).toBe("it_IT-riccardo-x_low");
    expect(backendPayload["tts_speed"]).toBe(1.2);
    expect(backendPayload["tts_volume"]).toBe(0.8);
    expect(backendPayload["microphone_device_id"]).toBe("usb-mic-1");
    expect(backendPayload["voice_language"]).toBe("en");
    expect(backendPayload["voice_max_audio_seconds"]).toBe(60);
    expect(backendPayload["vad_threshold"]).toBe(0.4);
    expect(backendPayload["chat_show_memory_hint"]).toBe(false);
    expect(backendPayload["chat_history_window"]).toBe(0);

    const roundTrip = mapBackendSettingsToFrontend(backendPayload);
    expect(roundTrip.theme).toBe("chiaro");
    expect(roundTrip.adapter).toBe("demo");
    expect(roundTrip.voiceMode).toBe("wake_word");
    expect(roundTrip.voiceEnabled).toBe(true);
    expect(roundTrip.micEnabled).toBe(true);
    expect(roundTrip.pushToTalkEnabled).toBe(true);
    expect(roundTrip.wakeWordEnabled).toBe(true);
    expect(roundTrip.wakeWordThreshold).toBe(0.42);
    expect(roundTrip.wakeWordConfirmationFrames).toBe(3);
    expect(roundTrip.wakeWordNoiseFloor).toBe(0.012);
    expect(roundTrip.followUpWindowS).toBe(24);
    expect(roundTrip.sttModel).toBe("medium");
    expect(roundTrip.voiceDevice).toBe("cuda");
    expect(roundTrip.ttsVoice).toBe("it_IT-riccardo-x_low");
    expect(roundTrip.ttsSpeed).toBe(1.2);
    expect(roundTrip.ttsVolume).toBe(0.8);
    expect(roundTrip.microphoneDeviceId).toBe("usb-mic-1");
    expect(roundTrip.voiceLanguage).toBe("en");
    expect(roundTrip.voiceMaxAudioSeconds).toBe(60);
    expect(roundTrip.vadThreshold).toBe(0.4);
    expect(roundTrip.chatShowMemoryHint).toBe(false);
    expect(roundTrip.chatHistoryWindow).toBe(0);
  });

  it("parses chunking and archive headers from chat stream responses", () => {
    const headers = new Headers({
      "X-Jarvis-Model": "qwen3:30b",
      "X-Jarvis-Provider": "ollama",
      "X-Jarvis-Context-Mode": "chunked",
      "X-Jarvis-Chunks-Total": "7",
      "X-Jarvis-Chunks-Sent": "4",
      "X-Jarvis-Message-Saved": "true",
      "X-Jarvis-Memory-Count": "5",
    });

    const meta = parseChatStreamMetaHeaders(headers);
    expect(meta).toEqual({
      model: "qwen3:30b",
      provider: "ollama",
      routerMode: undefined,
      taskCategory: undefined,
      taskLabel: undefined,
      reason: undefined,
      fallbackUsed: false,
      selectionTimeMs: undefined,
      memoryCount: 5,
      contextMode: "chunked",
      chunksTotal: 7,
      chunksSent: 4,
      messageSaved: true,
    });
  });

  it("loads and saves persistent settings snapshots via /api/v1/settings", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      if (url.endsWith("/api/v1/settings") && (!init?.method || init.method === "GET")) {
        return new Response(
          JSON.stringify({
            values: { theme: "light", tts_speed: 1.15, tts_voice: "it_IT-riccardo-x_low" },
            persisted: true,
            settings_path: "C:\\Users\\test\\AppData\\Local\\JARVIS\\settings\\app_settings.json",
            storage_dir: "C:\\Users\\test\\AppData\\Local\\JARVIS",
            last_error: null,
            corrupt_backup_path: null,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/api/v1/settings") && init?.method === "PUT") {
        const parsed = JSON.parse(String(init.body)) as { values: Record<string, unknown> };
        return new Response(
          JSON.stringify({
            values: parsed.values,
            persisted: true,
            settings_path: "C:\\Users\\test\\AppData\\Local\\JARVIS\\settings\\app_settings.json",
            storage_dir: "C:\\Users\\test\\AppData\\Local\\JARVIS",
            last_error: null,
            corrupt_backup_path: null,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      throw new Error(`Unexpected URL: ${url}`);
    });

    const adapter = new HttpAdapter("http://127.0.0.1:8000");
    const loaded = await adapter.settingsSnapshot();
    expect(loaded.persisted).toBe(true);
    expect(loaded.values.theme).toBe("chiaro");
    expect(loaded.values.ttsSpeed).toBe(1.15);
    expect(loaded.values.ttsVoice).toBe("it_IT-riccardo-x_low");

    const saved = await adapter.saveSettingsSnapshot({ ttsVolume: 0.65, chatHistoryWindow: 0 });
    expect(saved.persisted).toBe(true);
    expect(saved.values.ttsVolume).toBe(0.65);
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("streams a 50,000+ character message with temperature and num_ctx without truncation", async () => {
    const huge = "A".repeat(52_000) + "FINE";
    let capturedBody: Record<string, unknown> | null = null;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (_input, init) => {
      capturedBody = JSON.parse(String(init?.body)) as Record<string, unknown>;
      const encoder = new TextEncoder();
      const body = new ReadableStream({
        start(controller) {
          controller.enqueue(encoder.encode("ok"));
          controller.close();
        },
      });
      return new Response(body, {
        status: 200,
        headers: {
          "X-Jarvis-Model": "qwen3:30b",
          "X-Jarvis-Context-Mode": "chunked",
          "X-Jarvis-Chunks-Total": "3",
          "X-Jarvis-Chunks-Sent": "3",
          "X-Jarvis-Message-Saved": "true",
        },
      });
    });

    const adapter = new HttpAdapter("http://127.0.0.1:8000");
    let receivedMeta: {
      contextMode?: string | undefined;
      messageSaved?: boolean | undefined;
    } | null = null;
    let out = "";
    for await (const ch of adapter.stream(huge, new AbortController().signal, {
      temperature: 0.3,
      numCtx: 16384,
      onMeta: (m) => {
        receivedMeta = m;
      },
    })) {
      out += ch;
    }

    expect(out).toBe("ok");
    expect(capturedBody?.["message"]).toBe(huge);
    expect(String(capturedBody?.["message"]).length).toBe(52_004);
    expect(capturedBody?.["temperature"]).toBe(0.3);
    expect(capturedBody?.["num_ctx"]).toBe(16384);
    expect(receivedMeta).toMatchObject({ contextMode: "chunked", messageSaved: true });
  });
});
