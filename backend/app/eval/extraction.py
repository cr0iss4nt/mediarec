from typing import Any

from app.config import Settings
from app.eval.cases import ExtractionCase
from app.eval.metrics import mean, set_f1
from app.llm.ollama import OllamaClient
from app.llm.openrouter import OpenRouterClient
from app.pipeline.extract import EXTRACTION_SCHEMA, SYSTEM, Extraction, build_user_prompt
from app.text import normalize_title


def _names(item) -> set[str]:
    return {normalize_title(n) for n in (item.title, item.title_en) if n}


def _list_f1(pred_items, gold_titles: list[str]) -> float:
    gold = {normalize_title(t) for t in gold_titles}
    if not pred_items and not gold:
        return 1.0
    if not pred_items or not gold:
        return 0.0
    matched_gold = {g for g in gold if any(g in _names(p) for p in pred_items)}
    matched_pred = [p for p in pred_items if _names(p) & gold]
    precision = len(matched_pred) / len(pred_items)
    recall = len(matched_gold) / len(gold)
    return 0.0 if precision + recall == 0 else 2 * precision * recall / (precision + recall)


def score_extraction(case: ExtractionCase, ex: Extraction | None) -> dict[str, Any]:
    if ex is None:
        return {
            "valid": 0.0,
            "liked_f1": 0.0,
            "disliked_f1": 0.0,
            "target_f1": 0.0,
            "target_exact": 0.0,
            "language": 0.0,
            "hint_acc": 0.0 if case.medium_hints else None,
            "title_en_acc": 0.0 if case.english_titles else None,
        }
    pred_targets = {m.value for m in ex.target_media}
    gold_targets = {m.value for m in case.target_media}
    hint_acc = None
    if case.medium_hints:
        hits = 0
        for title, medium in case.medium_hints.items():
            norm = normalize_title(title)
            match = next((p for p in ex.liked + ex.disliked if norm in _names(p)), None)
            hits += bool(match and match.medium_hint and match.medium_hint.value == medium.value)
        hint_acc = hits / len(case.medium_hints)
    title_en_acc = None
    if case.english_titles:
        hits = 0
        for title, english in case.english_titles.items():
            norm = normalize_title(title)
            match = next(
                (
                    p
                    for p in ex.liked + ex.disliked
                    if normalize_title(p.title) == norm or norm in _names(p)
                ),
                None,
            )
            hits += bool(
                match
                and match.title_en
                and normalize_title(match.title_en) == normalize_title(english)
            )
        title_en_acc = hits / len(case.english_titles)
    return {
        "valid": 1.0,
        "liked_f1": _list_f1(ex.liked, case.liked),
        "disliked_f1": _list_f1(ex.disliked, case.disliked),
        "target_f1": set_f1(pred_targets, gold_targets),
        "target_exact": 1.0 if pred_targets == gold_targets else 0.0,
        "language": 1.0 if ex.language == case.language else 0.0,
        "hint_acc": hint_acc,
        "title_en_acc": title_en_acc,
    }


FIELDS = [
    "valid",
    "liked_f1",
    "disliked_f1",
    "target_f1",
    "target_exact",
    "language",
    "hint_acc",
    "title_en_acc",
]


def aggregate(scores: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {"cases": len(scores)}
    for f in FIELDS:
        out[f] = mean(s[f] for s in scores if s[f] is not None)
    core = [
        out[f] for f in ("liked_f1", "disliked_f1", "target_f1", "language") if out[f] is not None
    ]
    out["field_accuracy"] = mean(core)
    return out


async def run_extraction_eval(
    cases: list[ExtractionCase],
    local: OllamaClient | None,
    remote: OpenRouterClient | None,
    settings: Settings,
    mode: str,
) -> dict[str, Any]:
    if mode not in ("local", "remote"):
        raise ValueError("mode must be local or remote")
    results = []
    for case in cases:
        user = build_user_prompt(case.message, [])
        error = None
        ex = None
        try:
            if mode == "local":
                raw = await local.chat_json(SYSTEM, user, EXTRACTION_SCHEMA)
            else:
                raw, _ = await remote.chat_json(SYSTEM, user)
            ex = Extraction.model_validate(raw)
        except Exception as exc:
            error = f"{type(exc).__name__}: {str(exc)[:200]}"
        results.append({"id": case.id, "error": error, **score_extraction(case, ex)})
    return {"metrics": aggregate(results), "cases": results}
