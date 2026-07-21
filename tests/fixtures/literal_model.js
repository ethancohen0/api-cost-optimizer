// Fixture: control case — model given as a plain string literal. This already
// worked before the resolution fix and must keep working (regression guard).
import Anthropic from "@anthropic-ai/sdk";

const client = new Anthropic();

export async function classify(text) {
  return client.messages.create({
    model: "claude-opus-4-8",
    max_tokens: 1500,
    messages: [{ role: "user", content: text }],
  });
}
