"""The same forms in a program that has a plain Rust version as a whole."""

from dataclasses import dataclass, field


@dataclass
class Basket:
    owner: str
    items: list[str] = field(default_factory=list)
    weights: list[float] = field(default_factory=list)


def longest(words: list[str]) -> int:
    return max((len(w) for w in words), default=0)


def wrap(text: str, width: int) -> list[str]:
    lines: list[str] = []
    line = ""
    for word in text.split():
        if line and len(line) + 1 + len(word) > width:
            lines.append(line)
            line = ""
        if line:
            line += " "
        line += word
    if line:
        lines.append(line)
    return lines


b = Basket("ann")
print(longest(b.items), max(b.weights, default=0.5))
b.items.append("melon")
b.items.append("fig")
b.weights.append(2.25)
print(longest(b.items), max(b.weights, default=0.5), min(b.items, default="none"))
n = 2
if b.items and n and not (b.weights and n > 5):
    print("ready", b.owner)
for row in wrap("one two three four five six", 9):
    print(row)
print(max(b.items, key=lambda w: len(w), default="-"))
other = Basket("bob")
print(len(other.items), min(other.items, default="none"), bool(other.items or n))
