// Fixture: the dominant production pattern — model ID comes from an env var
// with a literal default, and the call site passes a bare identifier.
import Anthropic from "@anthropic-ai/sdk";

const MODEL = process.env.ANTHROPIC_MODEL || "claude-opus-4-7";

export async function score(transcript) {
  const client = new Anthropic({ apiKey: process.env.ANTHROPIC_API_KEY });
  const msg = await client.messages.create({
    model: MODEL,
    max_tokens: 8000,
    system: [{ type: "text", text: SYSTEM_PROMPT }],
    messages: [{ role: "user", content: transcript }],
  });
  return msg.content;
}
