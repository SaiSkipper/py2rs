"""min() and max() with default=."""

empty: list[int] = []
words = ["pear", "fig", "apple"]
none: list[str] = []
prices: list[float] = []

print(max(empty, default=0), min(empty, default=-1))
print(max([3, 9, 2], default=0), min([3, 9, 2], default=0))
print(max(prices, default=1.5), min([2.5, 0.5], default=9.0))
print(max(words, default="none"), min(none, default="none"))
print(max(words, key=len, default="-"), min(none, key=lambda w: len(w), default="-"))
print(max((len(w) for w in words), default=0), max((len(w) for w in none), default=0))
print(max([n * 2 for n in empty], default=5) + 1)
fallback = 7
print(min((n for n in empty if n > 2), default=fallback))
pairs = [(1, "a"), (1, "b")]
print(max(pairs, default=(0, "")), max(pairs, key=lambda p: p[0], default=(0, "")))
grid: list[list[int]] = []
print(max((max(row, default=0) for row in grid), default=0))
