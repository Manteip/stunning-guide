import os
import re
import json
import requests
import textwrap
import fnmatch
from typing import List, Dict, Optional
from openai import AzureOpenAI

"""
PR Cost Review Bot

This bot reviews pull requests for Azure cost optimization opportunities.

Key features:
- Configurable file filtering using glob patterns (include/exclude)
- Default filtering: includes *.cs files, excludes infrastructure/tooling files
- PR-scoped comment tracking (comments don't mix between PRs)
- Silent exit when no relevant files are changed
- Rolling comment per PR (updates existing comment instead of creating new ones)

Configuration via environment variables:
- FILE_INCLUDE_PATTERNS: comma-separated glob patterns for files to include
- FILE_EXCLUDE_PATTERNS: comma-separated glob patterns for files to exclude
- RUN_MODE: "summary" (default) or "inline" for comment style
"""

# ---------- GitHub context ----------
GITHUB_API = "https://api.github.com"
REPO = os.getenv("REPO")
PR_NUMBER = os.getenv("PR_NUMBER")
TOKEN = os.getenv("GITHUB_TOKEN")
RUN_MODE = os.getenv("RUN_MODE", "summary").lower()  # "summary" | "inline"

# File filtering configuration
FILE_INCLUDE_PATTERNS = os.getenv("FILE_INCLUDE_PATTERNS", "").strip()
FILE_EXCLUDE_PATTERNS = os.getenv("FILE_EXCLUDE_PATTERNS", "").strip()

# Default patterns
DEFAULT_INCLUDE_PATTERNS = ["*.cs"]
DEFAULT_EXCLUDE_PATTERNS = [
    "*.yml", "*.yaml", "*.py", "*.md", "*.json",
    ".github/**", "script/**", "tool/**", "tools/**"
]

HEADERS = {
    "Authorization": f"Bearer {TOKEN}",
    "Accept": "application/vnd.github+json",
}

PROMPT_PATH = "prompts/azure_cost_review.md"
BOT_MARKER = f"<!-- pr-cost-review-bot-{REPO}-{PR_NUMBER} -->"  # PR-specific comment anchor

# ---------- Azure OpenAI ----------
AZURE_OPENAI_API_KEY = os.getenv("AZURE_OPENAI_API_KEY")
AZURE_OPENAI_ENDPOINT = os.getenv("AZURE_OPENAI_ENDPOINT")
AZURE_OPENAI_API_VERSION = os.getenv("AZURE_OPENAI_API_VERSION", "2025-01-01-preview")
AZURE_OPENAI_CHAT_DEPLOYMENT_NAME = os.getenv("AZURE_OPENAI_CHAT_DEPLOYMENT_NAME", "gpt-4o-mini")


# ---------------- File filtering helpers ----------------
def parse_patterns(pattern_str: str) -> List[str]:
    """Parse comma-separated patterns and return as list."""
    if not pattern_str:
        return []
    return [p.strip() for p in pattern_str.split(",") if p.strip()]

def should_include_file(filename: str, include_patterns: List[str], exclude_patterns: List[str]) -> bool:
    """Check if file should be included based on include/exclude patterns."""
    # Check exclude patterns first (more specific)
    for pattern in exclude_patterns:
        if fnmatch.fnmatch(filename, pattern) or fnmatch.fnmatch(filename, f"**/{pattern}"):
            return False
    
    # If no include patterns specified, include all files that weren't excluded
    if not include_patterns:
        return True
    
    # Check include patterns
    for pattern in include_patterns:
        if fnmatch.fnmatch(filename, pattern) or fnmatch.fnmatch(filename, f"**/{pattern}"):
            return True
    
    return False

def get_effective_patterns():
    """Get the effective include/exclude patterns to use."""
    include_patterns = parse_patterns(FILE_INCLUDE_PATTERNS) or DEFAULT_INCLUDE_PATTERNS
    exclude_patterns = parse_patterns(FILE_EXCLUDE_PATTERNS) or DEFAULT_EXCLUDE_PATTERNS
    return include_patterns, exclude_patterns

# ---------------- HTTP helpers ----------------
def gh_get(path, params=None):
    r = requests.get(f"{GITHUB_API}{path}", headers=HEADERS, params=params)
    r.raise_for_status()
    return r.json()

def gh_post(path, payload):
    r = requests.post(f"{GITHUB_API}{path}", headers=HEADERS, json=payload)
    r.raise_for_status()
    return r.json()

def gh_patch(full_url, payload):
    r = requests.patch(full_url, headers=HEADERS, json=payload)
    r.raise_for_status()
    return r.json()


# ---------------- PR files ----------------
def get_pr_files() -> List[Dict]:
    """Get PR files filtered by include/exclude patterns."""
    include_patterns, exclude_patterns = get_effective_patterns()
    files: List[Dict] = []
    page = 1
    
    while True:
        batch = gh_get(
            f"/repos/{REPO}/pulls/{PR_NUMBER}/files",
            params={"per_page": 100, "page": page},
        )
        
        # Filter files based on patterns
        filtered_batch = []
        for f in batch:
            filename = f.get("filename", "")
            if should_include_file(filename, include_patterns, exclude_patterns):
                filtered_batch.append(f)
        
        files.extend(filtered_batch)
        if len(batch) < 100:
            break
        page += 1
    
    return files


# ---------------- Prompt + model IO ----------------
def load_prompt() -> str:
    with open(PROMPT_PATH, "r", encoding="utf-8") as f:
        return f.read()

def build_model_input(files: List[Dict]) -> str:
    base = load_prompt()
    parts = [base.strip(), "\n\n=== CODE DIFF (with limited context) ===\n"]
    for f in files:
        filename = f["filename"]
        patch = f.get("patch") or ""
        if not patch:
            continue
        if len(patch) > 30_000:
            patch = patch[:30_000] + "\n... [patch truncated]"
        parts.append(f"\n# File: {filename}\n{patch}")
    return "\n".join(parts)

def initialize_llm() -> AzureOpenAI:
    if not (AZURE_OPENAI_API_KEY and AZURE_OPENAI_ENDPOINT):
        raise RuntimeError("Azure OpenAI env vars missing.")
    return AzureOpenAI(
        api_key=AZURE_OPENAI_API_KEY,
        azure_endpoint=AZURE_OPENAI_ENDPOINT,
        api_version=AZURE_OPENAI_API_VERSION,
    )

def call_model(prompt: str) -> str:
    client = initialize_llm()

    inline_contract = textwrap.dedent("""
      If (and only if) you are asked to produce inline comments, return a pure JSON array:
      [
        {"file": "<relative file path from repo root>", "line": <int line number on new code>, "body": "<short actionable comment>"}
      ]
      Do not wrap in markdown. Do not include extra keys. Keep bodies concise and cost-focused.
    """).strip()

    summary_contract = textwrap.dedent("""
      If producing a summary, group findings by file. For each file start with:
      "### File: <relative path>"
      Then include:
      - Problem
      - Cost impact (specific to Azure services)
      - Recommended fix
      - Reference (brief best-practice note)
    """).strip()

    mode_hint = "Produce inline JSON comments only." if RUN_MODE == "inline" \
        else "Produce a single concise markdown summary comment."

    content = f"{mode_hint}\n\n{summary_contract}\n\n{inline_contract}\n\n---\n{prompt}"

    resp = client.chat.completions.create(
        model=AZURE_OPENAI_CHAT_DEPLOYMENT_NAME,
        messages=[
            {"role": "system", "content": "You are a senior Azure cost optimization reviewer. Be precise, cost-focused, and practical."},
            {"role": "user", "content": content},
        ],
        temperature=0.2,
    )
    return resp.choices[0].message.content.strip()


# ---------------- Single-comment helpers ----------------
def find_existing_bot_comment_id() -> Optional[int]:
    page = 1
    while True:
        comments = gh_get(
            f"/repos/{REPO}/issues/{PR_NUMBER}/comments",
            params={"per_page": 100, "page": page},
        )
        if not comments:
            break
        for c in comments:
            if BOT_MARKER in (c.get("body") or ""):
                return c["id"]
        if len(comments) < 100:
            break
        page += 1
    return None

def upsert_summary_comment(body_md: str):
    body_with_marker = f"{BOT_MARKER}\n{body_md}"
    existing_id = find_existing_bot_comment_id()
    if existing_id:
        gh_patch(f"{GITHUB_API}/repos/{REPO}/issues/comments/{existing_id}", {"body": body_with_marker})
    else:
        gh_post(f"/repos/{REPO}/issues/{PR_NUMBER}/comments", {"body": body_with_marker})


# ---------------- Inline comments ----------------
def post_inline_review(comments: List[Dict]):
    review_comments = []
    for c in comments:
        if not all(k in c for k in ("file", "line", "body")):
            continue
        review_comments.append({
            "path": c["file"],
            "line": int(c["line"]),
            "side": "RIGHT",
            "body": c["body"],
        })

    if not review_comments:
        bullets = "• " + "\n• ".join([c.get("body","") for c in comments if c.get("body")])
        upsert_summary_comment("> Inline mapping failed, posting summary instead.\n\n" + bullets)
        return

    gh_post(
        f"/repos/{REPO}/pulls/{PR_NUMBER}/reviews",
        {"event": "COMMENT", "comments": review_comments},
    )


# ---------------- Main ----------------
def main():
    files = get_pr_files()

    # Nothing to review? Exit silently without posting any comment.
    if not files:
        print("No relevant files found for cost review. Exiting silently.")
        return

    model_input = build_model_input(files)
    analysis = call_model(model_input)

    if RUN_MODE == "inline":
        try:
            parsed = json.loads(analysis)
            if isinstance(parsed, list):
                post_inline_review(parsed)
                return
        except json.JSONDecodeError:
            pass  # fall back to summary

    # Summary (single comment updated in place)
    upsert_summary_comment(analysis)


if __name__ == "__main__":
    main()