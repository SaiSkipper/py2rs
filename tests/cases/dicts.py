# Dicts keep insertion order.
stock: dict[str, int] = {"apple": 5, "pear": 2}
stock["fig"] = 9
stock["apple"] += 1
print(stock, len(stock), "fig" in stock, "kiwi" not in stock)
print(stock.get("pear", 0), stock.get("kiwi", -1), stock.pop("pear"), stock.pop("none", 0), stock)
stock["pear"] = 1
del stock["apple"]
stock["apple"] = 3
print(stock, list(stock), list(stock.keys()), list(stock.values()), list(stock.items()))
print(stock.setdefault("plum", 4), stock.setdefault("fig", 100), stock)
for k, v in stock.items():
    stock[k] = v * 10
print(stock)
other = {"x": 1}
other.update({"y": 2, "x": 3})
print(other, other == {"y": 2, "x": 3}, other != {"x": 3}, {1: [1]} == {1: [1]})
squares = {n: n * n for n in range(6) if n % 2 == 0}
print(squares, sum(squares.values()), max(squares), sorted(squares, reverse=True))
by_len: dict[int, list[str]] = {}
for w in "one two three four five six seven".split():
    by_len.setdefault(len(w), []).append(w)
print(by_len)
grid: dict[tuple[int, int], str] = {}
grid[(0, 1)] = "a"
grid[(2, -1)] = "b"
print(grid, grid[(0, 1)], (2, -1) in grid)
counts: dict[str, int] = {}
for ch in "mississippi":
    counts[ch] = counts.get(ch, 0) + 1
print(counts, sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))
copy = dict(counts)
copy.clear()
print(copy, counts, dict([(1, "a"), (2, "b")]), bool(copy), bool(counts))
nested: dict[str, dict[str, int]] = {"a": {"x": 1}}
nested["a"]["y"] = 2
alias = nested["a"]
alias["z"] = 3
print(nested)
for i in range(20):
    counts[str(i)] = i
for i in range(0, 20, 2):
    del counts[str(i)]
print(counts)
