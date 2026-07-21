"""Fixture: Python equivalent — os.environ.get() with the model as the SECOND
argument. Naive "first string literal wins" resolution would pick the env var
name ("ANTHROPIC_MODEL") instead of the model ID."""
import os
import anthropic

MODEL = os.environ.get("ANTHROPIC_MODEL", "claude-3-opus-20240229")

client = anthropic.Anthropic()


def summarize(doc):
    return client.messages.create(
        model=MODEL,
        max_tokens=2000,
        messages=[{"role": "user", "content": doc}],
    )
