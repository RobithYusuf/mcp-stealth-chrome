"""vision_ocr(frames=N): reading the same text from several frames and voting.

Text that wobbles or turns in 3D is misread from any one frame: a vision model read "wwugyq" for
WVUGYQ on one frame and "1FLA9N" for IFVA6N on five. Each frame is read on its own and the reads
are combined here, with no model involved, so the combination is the same every time.

The vote, with reads of different lengths:
  1. The length is voted first. The most common length wins; on a tie, the length whose reads agree
     most with each other, then the longer one (a letter dropped is likelier than one invented).
  2. Only the reads of that length vote, character by character, case sensitive. A position
     is decided by the most common character; a tie there goes to the character seen in the
     earliest frame, and the position is reported as tied.
  3. A read of another length is not mixed in: it is listed as disagreeing, with its length.
Nothing is aligned, so a read that dropped a letter in the middle disagrees at every later
position; it is outvoted, not repaired. `agreement` is the share of the frames read whose text
is exactly the voted text.
"""
from __future__ import annotations

from collections import Counter
from typing import Any


def clean(read: str) -> str:
    """The text of one read: surrounding whitespace and an enclosing pair of quotes removed."""
    text = str(read).strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'`":
        text = text[1:-1].strip()
    return text


def _pair_agreement(texts: list[str]) -> float:
    """The mean share of equal characters over all pairs of same-length reads."""
    if len(texts) < 2 or not texts[0]:
        return 1.0 if texts else 0.0
    total = pairs = 0
    for i in range(len(texts)):
        for j in range(i + 1, len(texts)):
            total += sum(a == b for a, b in zip(texts[i], texts[j])) / len(texts[0])
            pairs += 1
    return total / pairs


def vote(reads: list[tuple[int, str]]) -> dict[str, Any]:
    """reads: [(frame number, text)], in frame order. Returns the voted text and how sure it is."""
    if not reads:
        raise ValueError("nothing to vote on")
    lengths = Counter(len(t) for _, t in reads)
    top = max(lengths.values())
    tied = [n for n, c in lengths.items() if c == top]
    if len(tied) > 1:
        tied.sort(key=lambda n: (_pair_agreement([t for _, t in reads if len(t) == n]), n), reverse=True)
    length = tied[0]
    voters = [(f, t) for f, t in reads if len(t) == length]
    chars: list[str] = []
    split: list[dict[str, Any]] = []
    for pos in range(length):
        counts = Counter(t[pos] for _, t in voters)
        best = max(counts.values())
        leaders = [c for c, n in counts.items() if n == best]
        pick = next(t[pos] for _, t in voters if t[pos] in leaders)  # earliest frame among the leaders
        chars.append(pick)
        if len(counts) > 1:
            split.append({"position": pos, "chosen": pick, "votes": dict(counts), "tie": len(leaders) > 1})
    text = "".join(chars)
    exact = [f for f, t in reads if t == text]
    return {
        "text": text,
        "frames_voting": [f for f, _ in voters],
        "exact_frames": exact,
        "disagreed_frames": [f for f, t in reads if t != text],
        "other_length_frames": [{"frame": f, "length": len(t)} for f, t in reads if len(t) != length],
        "agreement": round(len(exact) / len(reads), 3),
        "split_positions": split,
        "tied_positions": [s["position"] for s in split if s["tie"]],
        "length_tie": len(tied) > 1,
    }


def confidence(result: dict[str, Any], reads: int) -> str:
    """unanimous; majority (every position decided by more than half of the voting reads); or weak
    (a tied length or position, or a position decided by half or less)."""
    if reads < 2:
        return "single read, not voted"
    if result["agreement"] == 1.0:
        return "unanimous"
    if result["tied_positions"] or result["length_tie"]:
        return "weak"
    for s in result["split_positions"]:
        if max(s["votes"].values()) * 2 <= sum(s["votes"].values()):
            return "weak"
    return "majority"
