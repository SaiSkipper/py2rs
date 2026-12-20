text = """the quick brown fox jumps over the lazy dog
the dog sleeps and the fox runs"""

counts: dict[str, int] = {}
for word in text.split():
    counts[word] = counts.get(word, 0) + 1

ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
for word, n in ranked[:5]:
    print(f"{word:<8}{'#' * n} {n}")

print(len(counts), "different words")
