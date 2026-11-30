"""Turn on LangSmith tracing, and keep personal data out of the traces.

WHAT THIS FILE IS FOR
This file lets us SEE what the app did on each request: which functions ran, what went in
and out, how long each step took, and how many tokens the model used. That information is
sent to LangSmith, where we can look through it in a dashboard.

The file has three parts:

1. HIDE PERSONAL DATA  (mask_text, redact)
   Traces leave our computer and are stored on LangSmith's servers, so sensitive numbers
   are masked first:
       "Customer account 123456789012 asks about foreclosure"
           -> "Customer account [ACCOUNT] asks about foreclosure"
   - mask_text(text) replaces card numbers, account numbers and emails in one string.
   - redact(data) goes through a whole trace (dicts, lists, strings) and calls mask_text
     on every piece of text.

2. TURN TRACING ON  (setup_tracing)
   LangSmith reads its settings from environment variables (os.environ), but our Settings
   class only reads .env and does NOT put the values into os.environ. So this function:
   - checks .env: is LANGSMITH_TRACING=true and is an API key set?
   - if yes: copies the key and project name into os.environ, and creates a
     tracing_client that runs redact() on every trace before sending it
   - if no: switches tracing off, and tracing_client is None
   It runs ONCE, automatically, the first time any file imports app.observability
   (aws.py does this on line 7).

3. RECORD TOKEN COUNTS  (record_tokens)
   Bedrock tells us how many tokens each answer used. This attaches those counts to the
   current trace, so LangSmith can show usage and cost for every question.

HOW aws.py USES IT
    @trace("bedrock.embed", "embedding", output=lambda vector: {"dimensions": len(vector)})
    def embed(text): ...

trace() is a shortcut for LangSmith's @traceable. Each time embed() runs, it records the
call: input, output, time taken and any error. It always uses tracing_client, so the
masking from part 1 is applied without having to remember it.

THE FLOW
    aws.embed("...") -> @traceable records it -> redact() masks it
                     -> sent to LangSmith -> we see it in the dashboard

When something goes wrong later (a wrong answer, a slow request), open LangSmith and see
exactly which step caused it. Once LangGraph is added, each node of the graph will also
appear there automatically.
"""

import os
import re

from langsmith import Client, traceable
from langsmith.run_helpers import get_current_run_tree

from app.config import get_settings


# ---------------------------------------------------------------------------
# 1. Mask personal data before a trace leaves our app
# ---------------------------------------------------------------------------

def mask_text(text):
    text = re.sub(r"\b\d{13,19}\b", "[CARD]", text)            # card numbers
    text = re.sub(r"\b\d{9,12}\b", "[ACCOUNT]", text)          # account numbers
    text = re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+", "[EMAIL]", text)  # email addresses
    return text


def redact(data):
    """LangSmith gives us the inputs/outputs as a dict; mask every text value in it."""
    if isinstance(data, str):
        return mask_text(data)
    if isinstance(data, dict):
        return {key: redact(value) for key, value in data.items()}
    if isinstance(data, list):
        return [redact(value) for value in data]
    return data  # numbers, None, etc. stay as they are


# ---------------------------------------------------------------------------
# 2. Switch tracing on (only if .env says so and there is an API key)
# ---------------------------------------------------------------------------

def setup_tracing():
    s = get_settings()

    if s.langsmith_tracing and s.langsmith_api_key:
        os.environ["LANGSMITH_TRACING"] = "true"
        os.environ["LANGSMITH_API_KEY"] = s.langsmith_api_key
        os.environ["LANGSMITH_PROJECT"] = s.langsmith_project
        # This client runs redact() on every trace before sending it
        return Client(hide_inputs=redact, hide_outputs=redact)

    os.environ["LANGSMITH_TRACING"] = "false"
    return None


tracing_client = setup_tracing()


def trace(name, run_type="tool", output=None):
    """Shortcut for LangSmith's @traceable, with our masking client already filled in.

        @trace("s3.upload_file")                                  # simple
        @trace("bedrock.embed", "embedding",
               output=lambda vector: {"dimensions": len(vector)})  # log a short summary instead

    run_type: "llm", "embedding", "tool", "retriever" or "chain".
    output:   optional function that turns the return value into a small summary for the trace.
    """
    return traceable(name=name, run_type=run_type, client=tracing_client, process_outputs=output)


# ---------------------------------------------------------------------------
# 3. Show token counts on an LLM trace
# ---------------------------------------------------------------------------

def record_tokens(bedrock_usage):
    """Pass Bedrock's resp["usage"]; LangSmith then shows tokens and cost for this call."""
    run = get_current_run_tree()  # the trace we are inside right now (None if tracing is off)
    if run:
        run.set(usage_metadata={
            "input_tokens": bedrock_usage.get("inputTokens", 0),
            "output_tokens": bedrock_usage.get("outputTokens", 0),
            "total_tokens": bedrock_usage.get("totalTokens", 0),
        })
