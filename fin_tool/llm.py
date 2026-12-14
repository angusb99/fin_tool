"""Optional AI suggestions for uncategorised merchants, using Claude (Anthropic) or OpenAI.

Nothing leaves your machine unless you save an API key in Settings (or set ANTHROPIC_API_KEY /
OPENAI_API_KEY) *and* press "Suggest with AI" on the Review page. Suggestions only pre-fill the review
form; nothing is categorised until you save it.

What is sent, per uncategorised merchant: the cleaned merchant name, one sample bank description, the
number of transactions, whether money went in or out, and the typical amount. Your category names are
sent too. Account names, balances, dates and notes are never sent.

The OpenAI provider also takes a base URL, so any OpenAI-compatible server (for example a local model
server) can be used instead of api.openai.com.
"""
from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Sequence, Tuple


@dataclass(frozen=True)
class Provider:
    id: str
    label: str        # shown in the UI
    env_var: str
    key_file: str     # file name inside the instance folder
    default_model: str


ANTHROPIC = Provider("anthropic", "Claude (Anthropic)", "ANTHROPIC_API_KEY", "anthropic_api_key", "claude-opus-5-5")
OPENAI = Provider("openai", "OpenAI", "OPENAI_API_KEY", "openai_api_key", "gpt-5-mini")
PROVIDERS: Dict[str, Provider] = {p.id: p for p in (ANTHROPIC, OPENAI)}
DEFAULT_PROVIDER = ANTHROPIC.id

CLAUDE_MODELS = {
    "claude-opus-5-5": "Claude Opus 5.5 (most accurate)",
    "claude-sonnet-5-5": "Claude Sonnet 5.5 (faster, cheaper)",
    "claude-haiku-5-5": "Claude Haiku 5.5 (fastest, cheapest)",
}
MODELS = CLAUDE_MODELS  # backwards-compatible name
DEFAULT_MODEL = ANTHROPIC.default_model
# OpenAI model ids change often, so the setting is free text; these are only suggestions.
OPENAI_MODEL_SUGGESTIONS = ("gpt-5-mini", "gpt-5", "gpt-5-nano", "gpt-5.4-mini", "gpt-4.1-mini")
# Claude models that accept server-side refusal fallbacks (Haiku 5.5 has none).
_FALLBACK_MODELS = {"claude-opus-5-5", "claude-sonnet-5-5"}
_FALLBACK_BETA = "server-side-fallback-2026-07-01"

BATCH_SIZE = 60      # merchants per request
MAX_MERCHANTS = 300  # per click, to keep the wait (and the bill) predictable
MAX_WORKERS = 4
UNSURE = "Unsure"
CONFIDENCE = ("high", "medium", "low")
KIND_WORDS = {"expense": "spending", "income": "income", "transfer": "transfer between own accounts"}

SYSTEM_PROMPT = """\
You help categorise personal bank transactions for a private budgeting app. You get a list of \
merchants the app could not categorise, each with a cleaned name, one raw bank description, whether \
money went out or came in, how many transactions there were and a typical amount. Pick the single \
best category for each merchant from the user's category list.

Bank descriptions are terse: they include payment-processor prefixes (SQ *, PAYPAL *, ZLR*), store \
numbers, suburbs and card fragments. Identify the underlying business where you can.

Money out is usually spending; money in is usually income or a refund. Use a transfer category for \
moves between the person's own accounts, credit card repayments and savings deposits. Payments to or \
from a named person are often transfers or reimbursements: only choose a category if the description \
makes it clear.

The person reviews every suggestion before it is saved, and a wrong guess costs them more than an \
honest "Unsure". Answer "Unsure" when you cannot tell what the merchant is. Set confidence to "high" \
only when you recognise the business and the category is obvious, "medium" when it is a reasonable \
inference, and "low" when it is a guess. Keep each reason under 12 words, saying what you think the \
merchant is (e.g. "Australian supermarket chain")."""


class LLMError(Exception):
    """A problem worth showing to the user as-is."""


@dataclass
class Merchant:
    key: str
    name: str
    sample: str
    count: int
    total_cents: int


@dataclass
class Category:
    id: int
    name: str
    kind: str


@dataclass
class Suggestion:
    merchant_key: str
    category_id: Optional[int]  # None means the model was unsure
    category_name: Optional[str]
    confidence: str
    reason: str


# --- configuration & API keys -----------------------------------------------------------
# Keys are kept in files in the instance folder (next to the database, readable only by you), not in
# the database, so a copied or exported database never carries them.

@dataclass
class LLMConfig:
    provider: Provider
    api_key: Optional[str]
    model: str
    base_url: Optional[str] = None


def key_path(key_dir: str, provider: Provider) -> Path:
    return Path(key_dir) / provider.key_file


def save_key(key_dir: str, provider: Provider, key: str) -> None:
    p = key_path(key_dir, provider)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(p), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(key)
    p.chmod(0o600)


def delete_key(key_dir: str, provider: Provider) -> None:
    key_path(key_dir, provider).unlink(missing_ok=True)


def active_key(key_dir: str, provider: Provider) -> Tuple[Optional[str], Optional[str]]:
    """(key, where it came from: 'saved' | 'env' | None). A saved key wins over the environment."""
    p = key_path(key_dir, provider)
    if p.exists():
        key = p.read_text().strip()
        if key:
            return key, "saved"
    env = os.environ.get(provider.env_var, "").strip()
    if env:
        return env, "env"
    return None, None


def current_provider(settings: Mapping[str, str]) -> Provider:
    return PROVIDERS.get(settings.get("llm_provider", ""), PROVIDERS[DEFAULT_PROVIDER])


def resolve(settings: Mapping[str, str], key_dir: str) -> Optional[LLMConfig]:
    """The configuration to use for suggestions, or None if the chosen provider isn't set up."""
    provider = current_provider(settings)
    key, _source = active_key(key_dir, provider)
    if provider is ANTHROPIC:
        model = settings.get("llm_model") or ANTHROPIC.default_model
        if model not in CLAUDE_MODELS:
            model = ANTHROPIC.default_model
        return LLMConfig(provider, key, model) if key else None
    base_url = (settings.get("openai_base_url") or "").strip() or None
    model = (settings.get("openai_model") or "").strip() or OPENAI.default_model
    # A custom base URL (e.g. a local model server) may not need a key.
    return LLMConfig(provider, key, model, base_url) if (key or base_url) else None


def base_url_problem(url: str) -> Optional[str]:
    if url and not (url.startswith("http://") or url.startswith("https://")):
        return "The base URL must start with http:// or https://"
    return None


def mask(key: str) -> str:
    return f"{key[:7]}…{key[-4:]}" if len(key) > 14 else "…"


def key_problem(key: str) -> Optional[str]:
    if not key or len(key) < 20 or any(ch.isspace() for ch in key):
        return "That doesn't look like an API key - copy the whole key from the Claude Console."
    return None


# --- prompt --------------------------------------------------------------------------------

def _amount(cents: int, symbol: str) -> str:
    return f"{symbol}{abs(cents) / 100:,.2f}"


def build_request(merchants: Sequence[Merchant], categories: Sequence[Category],
                  currency: str = "$") -> Tuple[str, dict]:
    """Return (user message, output JSON schema) for one batch. Merchants are referred to by index."""
    cat_lines = "\n".join(f"- {c.name} ({KIND_WORDS.get(c.kind, c.kind)})" for c in categories)
    items = [{
        "id": i,
        "merchant": m.name,
        "bank_description": m.sample,
        "direction": "money in" if m.total_cents > 0 else "money out",
        "transactions": m.count,
        "typical_amount": _amount(round(m.total_cents / max(1, m.count)), currency),
    } for i, m in enumerate(merchants)]
    user = (f"Categories:\n{cat_lines}\n\nMerchants:\n{json.dumps(items, ensure_ascii=False, indent=1)}\n\n"
            f"Return one suggestion per merchant id.")
    schema = {
        "type": "object",
        "properties": {
            "suggestions": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "integer"},
                        "category": {"type": "string", "enum": [c.name for c in categories] + [UNSURE]},
                        "confidence": {"type": "string", "enum": list(CONFIDENCE)},
                        "reason": {"type": "string"},
                    },
                    "required": ["id", "category", "confidence", "reason"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["suggestions"],
        "additionalProperties": False,
    }
    return user, schema


# --- calling the model -------------------------------------------------------------------------

def _make_client(cfg: LLMConfig):
    if cfg.provider is ANTHROPIC:
        try:
            import anthropic
        except ImportError as exc:  # pragma: no cover - depends on the environment
            raise LLMError("The 'anthropic' package isn't installed. Run: pip install -r requirements.txt") from exc
        return anthropic.Anthropic(api_key=cfg.api_key, timeout=120.0, max_retries=2)
    try:
        import openai
    except ImportError as exc:  # pragma: no cover - depends on the environment
        raise LLMError("The 'openai' package isn't installed. Run: pip install -r requirements.txt") from exc
    # Local OpenAI-compatible servers often need no key, but the SDK insists on one.
    return openai.OpenAI(api_key=cfg.api_key or "not-needed", base_url=cfg.base_url, timeout=120.0, max_retries=2)


def _friendly(sdk, exc: Exception, cfg: LLMConfig) -> LLMError:
    """Turn an SDK exception into a message for the page. Both SDKs use the same class names."""
    name = cfg.provider.label
    if isinstance(exc, sdk.AuthenticationError):
        return LLMError(f"{name} rejected the API key. Check it in Settings.")
    if isinstance(exc, sdk.PermissionDeniedError):
        return LLMError(f"This API key isn't allowed to use '{cfg.model}'.")
    if isinstance(exc, sdk.NotFoundError):
        return LLMError(f"Model '{cfg.model}' wasn't found. Pick another in Settings.")
    if isinstance(exc, sdk.RateLimitError):
        return LLMError(f"Rate limited by {name} (or out of credit) - try again later.")
    if isinstance(exc, sdk.BadRequestError):
        return LLMError(f"{name} refused the request: {exc.message}")
    if isinstance(exc, sdk.APIStatusError):
        return LLMError(f"{name} API error ({exc.status_code}) - try again later.")
    if isinstance(exc, sdk.APIConnectionError):
        return LLMError(f"Couldn't reach {name}. Check your internet connection"
                        + (" and the base URL." if cfg.base_url else "."))
    return LLMError(f"Unexpected error from {name}: {exc}")


def _parse(text: Optional[str], cfg: LLMConfig) -> dict:
    try:
        data = json.loads(text or "")
    except ValueError as exc:
        raise LLMError(f"{cfg.provider.label} returned something that wasn't valid JSON - try again.") from exc
    if not isinstance(data, dict):
        raise LLMError(f"{cfg.provider.label} returned an unexpected answer - try again.")
    return data


def _call_anthropic(client, cfg: LLMConfig, user: str, schema: dict) -> dict:
    import anthropic

    kwargs = {}
    if cfg.model in _FALLBACK_MODELS:
        # If a safety classifier declines, the API retries on a suitable model within the same call.
        kwargs.update(betas=[_FALLBACK_BETA], fallbacks="default")
    try:
        response = client.beta.messages.create(
            model=cfg.model,
            max_tokens=16000,
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": user}],
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": schema}},
            **kwargs,
        )
    except anthropic.APIError as exc:
        raise _friendly(anthropic, exc, cfg) from exc
    if response.stop_reason == "refusal":
        raise LLMError("Claude declined to categorise this batch.")
    if response.stop_reason == "max_tokens":
        raise LLMError("Claude's answer was cut off - try again.")
    return _parse(next((b.text for b in response.content if b.type == "text"), ""), cfg)


def _call_openai(client, cfg: LLMConfig, user: str, schema: dict) -> dict:
    import openai

    try:
        response = client.chat.completions.create(
            model=cfg.model,
            messages=[{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": user}],
            response_format={"type": "json_schema",
                             "json_schema": {"name": "category_suggestions", "strict": True, "schema": schema}},
        )
    except openai.APIError as exc:
        raise _friendly(openai, exc, cfg) from exc
    if not response.choices:
        raise LLMError("OpenAI returned no answer - try again.")
    choice = response.choices[0]
    if getattr(choice.message, "refusal", None):
        raise LLMError("The model declined to categorise this batch.")
    if choice.finish_reason == "length":
        raise LLMError("The model's answer was cut off - try again.")
    return _parse(choice.message.content, cfg)


def suggest(merchants: Sequence[Merchant], categories: Sequence[Category], cfg: LLMConfig,
            currency: str = "$") -> List[Suggestion]:
    """Ask the model for a category per merchant. Merchants it can't place come back with category_id None."""
    if not merchants:
        return []
    if not categories:
        raise LLMError("Create some categories first.")
    merchants = list(merchants)[:MAX_MERCHANTS]
    by_name = {c.name.lower(): c for c in categories}
    client = _make_client(cfg)
    call = _call_anthropic if cfg.provider is ANTHROPIC else _call_openai
    batches = [merchants[i:i + BATCH_SIZE] for i in range(0, len(merchants), BATCH_SIZE)]

    def run(batch: List[Merchant]) -> List[Suggestion]:
        user, schema = build_request(batch, categories, currency)
        data = call(client, cfg, user, schema)
        out, seen = [], set()
        for item in data.get("suggestions", []):
            if not isinstance(item, dict):
                continue
            idx = item.get("id")
            if not isinstance(idx, int) or not 0 <= idx < len(batch) or idx in seen:
                continue
            seen.add(idx)
            cat = by_name.get(str(item.get("category", "")).lower())
            conf = item.get("confidence") if item.get("confidence") in CONFIDENCE else "low"
            out.append(Suggestion(batch[idx].key, cat.id if cat else None, cat.name if cat else None,
                                  conf, str(item.get("reason", ""))[:200]))
        return out

    with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(batches))) as pool:
        results = list(pool.map(run, batches))
    return [s for batch in results for s in batch]
