"""and/or where only the truth matters, so the types may differ."""


def wrap(text: str, width: int) -> list[str]:
    lines: list[str] = []
    line = ""
    for word in text.split():
        if line and len(line) + 1 + len(word) > width:
            lines.append(line)
            line = ""
        line = line + " " + word if line else word
    if line:
        lines.append(line)
    return lines


def noisy(n: int) -> int:
    print("noisy", n)
    return n


for row in wrap("the quick brown fox jumps over the lazy dog", 11):
    print(row)

names = ["ann", "", "bob"]
counts = {"ann": 2}
total = 0.0
print("yes" if names and total else "no")
print("yes" if names or total else "no")
if not (names and total) and counts:
    print("not both")
if "" or 0 or (names and not total):
    print("nested")
print(bool(names and 3), bool("" or 0.0), not (counts or 1))
assert names and counts, "never"

# the right side only runs when it is needed
if noisy(0) and "x":
    print("unreachable")
if noisy(1) or names:
    print("short")
if "a" and noisy(2) and 1.5:
    print("all")

n = 3
stack = [1, 2, 3, 4, 5]
while stack and n:
    print(stack.pop(), n)
    n -= 1

print([w for w in names if w and len(w) > 2])
print([k for k in range(6) if k and k % 2 == 0 or k == 5])
print(any(w and len(w) == 3 for w in names), all(w or len(names) for w in names))

# as a value, and/or still returns one of its operands
print("" or "fallback", 0 or 7, [1] and [2])
