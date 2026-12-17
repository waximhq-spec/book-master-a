"""Offline stand-in for a model (BOOKMASTER_LLM=mock). It builds well-formed output from sentences
of the supplied text so the whole app can be exercised without a key. It is NOT an analysis."""

from __future__ import annotations

import json
import re

TAG = "[MOCK] "


def _sentences(text: str) -> list[tuple[str, str]]:
    out, ref = [], ""
    for line in text.splitlines():
        m = re.match(r"^\[(p\.|loc) ([^\]]+)\]$", line.strip())
        if m:
            ref = f"{m.group(1)} {m.group(2)}"
            continue
        for s in re.split(r"(?<=[.!?])\s+", line):
            s = s.strip()
            if 40 <= len(s) <= 260:
                out.append((s, ref))
    return out


class Mock:
    name = "mock"
    model = "mock"

    def complete(self, prompt: str, system: str = "", max_tokens: int = 1500) -> str:
        if "You repair JSON" in system:
            return prompt.split("\n\n", 1)[-1]
        if "TASK=chapter" in system:
            sents = _sentences(prompt.split("BOOK TEXT:", 1)[-1]) or [("No usable sentences.", "")]
            pick = lambda i: sents[i % len(sents)]  # noqa: E731
            words = sorted({w for s, _ in sents for w in re.findall(r"\b[A-Z][a-z]{5,}\b", s)})[:8] or ["Idea"]
            return json.dumps({
                "thesis": TAG + pick(0)[0],
                "explanation": "\n\n".join(f"{TAG}{s} ({r})" for s, r in sents[:6]),
                "concepts": [{"term": w, "definition": TAG + pick(i)[0], "ref": pick(i)[1]} for i, w in enumerate(words[:5])],
                "arguments": [{"claim": TAG + pick(i)[0], "reasoning": pick(i + 1)[0], "basis": "explicit" if i % 2 == 0 else "implied", "ref": pick(i)[1]} for i in range(3)],
                "evidence": [{"kind": "example", "description": TAG + pick(i + 3)[0], "supports": "the thesis", "ref": pick(i + 3)[1]} for i in range(2)],
                "details": [TAG + pick(5)[0]],
                "applications": [{"action": TAG + "Apply: " + pick(2)[0], "basis": "interpretation"}],
                "takeaways": [TAG + pick(i)[0] for i in range(3)],
                "ai_interpretation": TAG + "Placeholder interpretation.",
                "flashcards": [{"front": f"{TAG}What does the text say about {w}?", "back": pick(i)[0], "ref": pick(i)[1]} for i, w in enumerate(words[:6])],
                "quiz": [{"question": f"{TAG}Which statement appears in this chapter? ({i + 1})",
                          "options": [pick(i)[0][:90], "The author rejects all evidence.", "Nothing is argued here.", "None of these."],
                          "answer": 0, "explanation": "It is a sentence from the text.", "ref": pick(i)[1], "kind": "recall"} for i in range(4)],
            })
        if "TASK=overview" in system:
            notes = json.loads(prompt.split("CHAPTER NOTES:", 1)[-1])
            return json.dumps({
                "central_thesis": TAG + (notes[0]["thesis"] if notes else ""),
                "overview": "\n\n".join(f"{TAG}{n['chapter']}: {n['thesis']}" for n in notes),
                "structure": [{"chapter": n["chapter"], "role": TAG + "develops the argument"} for n in notes],
                "big_ideas": [{"idea": TAG + (n["concepts"][0] if n["concepts"] else n["chapter"]), "explanation": n["thesis"], "chapters": [n["chapter"]]} for n in notes[:4]],
                "connections": [{"from": a["chapter"], "to": b["chapter"], "relationship": TAG + "builds on"} for a, b in zip(notes, notes[1:])],
                "practical_applications": [TAG + "Use the ideas deliberately."],
                "ai_interpretation": TAG + "Placeholder assessment.",
            })
        if "TASK=metadata" in system:
            return json.dumps({"familiarity": "low", "central_thesis": "unknown", "overview": TAG + "No text available.",
                               "big_ideas": [], "practical_applications": [], "caveats": "Mock model.", "ai_interpretation": ""})
        if "TASK=tutor" in system:
            sents = _sentences(prompt.split("BOOK EXCERPTS:", 1)[-1].split("\n\nQuestion:", 1)[0])
            if not sents:
                return TAG + "The excerpts I found don't cover this."
            return "\n".join(f"- [Book] {s} ({r})" for s, r in sents[:3]) + f"\n\n[Interpretation] {TAG}placeholder."
        return TAG + "ok"
