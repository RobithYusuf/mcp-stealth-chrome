Solve reCAPTCHA v2 image challenge using a vision-enabled LLM.
Environment keys are used only with their paired environment address or provider default; a different base_url requires api_key.
A key may also be in the macOS Keychain, set by the person with `mcp-stealth-chrome keys set OPENAI_API_KEY`.

Supports Anthropic (Claude) or any OpenAI-compatible API (OpenAI, Groq,
local Ollama, Together.ai, Fireworks and others).

⚠️ MODEL MUST BE MULTIMODAL (vision-capable) — text-only models fail silently.
Supported: any current model that accepts images. Text-only models fail.

Env vars (OpenAI SDK standard — priority checked if args omitted):
    OPENAI_API_KEY + OPENAI_BASE_URL + OPENAI_MODEL  → OpenAI-compat
    ANTHROPIC_API_KEY + ANTHROPIC_MODEL              → Claude
    AI_VISION_* (deprecated, still read)             → backward-compat

Explicit override:
    provider="anthropic" | "openai"
    base_url="https://your-provider.example.com/v1"
    api_key="..."
    model="your-vision-model"

Cost: varies by provider (~$0.005-0.03 per solve).
