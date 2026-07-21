// Fixture: cache_control set on a prefix far below the model's minimum
// cacheable length. The API silently ignores the marker -- the cache never
// fills, but the code reads as though caching is working.
import Anthropic from "@anthropic-ai/sdk";
const client = new Anthropic();

const SMALL_PROMPT = `Answer support questions accurately and cite the ticket ID. Answer support questions accurately and cite the ticket ID. Answer support questions accurately and cite the ticket ID. Answer support questions accurately and cite the ticket ID. Answer support questions accurately and cite the ticket ID. Answer support questions accurately and cite the ticket ID. Answer support questions accurately and cite the ticket ID. Answer support questions accurately and cite the ticket ID. Answer support questions accurately and cite the ticket ID. Answer support questions accurately and cite the ticket ID. Answer support questions accurately and cite the ticket ID. Answer support questions accurately and cite the ticket ID. Answer support questions accurately and cite the ticket ID. Answer support questions accurately and cite the ticket ID. Answer support questions accurately and cite the ticket ID. Answer support questions accurately and cite the ticket ID. Answer support questions accurately and cite the ticket ID. Answer support questions accurately and cite the ticket ID. Answer support questions accurately and cite the ticket ID. Answer support questions accurately and cite the ticket ID. Answer support questions accurately and cite the ticket ID. Answer support questions accurately and cite the ticket ID. Answer support questions accurately and cite the ticket ID. Answer support questions accurately and cite the ticket ID. Answer support questions accurately and cite the ticket ID. Answer support questions accurately and cite the ticket ID. Answer support questions accurately and cite the ticket ID. Answer support questions accurately and cite the ticket ID. Answer support questions accurately and cite the ticket ID. Answer support questions accurately and cite the ticket ID. Answer support questions accurately and cite the ticket ID. Answer support questions accurately and cite the ticket ID. Answer support questions accurately and cite the ticket ID. Answer support quest`;

export async function ask(q) {
  return client.messages.create({
    model: "claude-opus-4-8",
    max_tokens: 1000,
    system: [{ type: "text", text: SMALL_PROMPT, cache_control: { type: "ephemeral" } }],
    messages: [{ role: "user", content: q }],
  });
}
