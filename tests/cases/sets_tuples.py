# Sets (order-free uses only) and tuples.
a = {1, 2, 3, 4}
b = {3, 4, 5}
print(sorted(a | b), sorted(a & b), sorted(a - b), sorted(a ^ b), len(a), 3 in a, 9 in a)
a.add(10)
a.discard(1)
a.remove(2)
print(sorted(a), a == {3, 4, 10}, {1, 2}.issubset({1, 2, 3}), b.issuperset({5}))
seen: set[str] = set()
dupes: list[str] = []
for w in "a b c a d b a".split():
    if w in seen:
        dupes.append(w)
    seen.add(w)
print(dupes, sorted(seen), len(seen), sum({1, 2, 3}), max({4, 9, 1}), sorted({x % 3 for x in range(10)}))
t = (1, "two", 3.0)
x, y, z = t
print(t, x, y, z, t[0], t[-1], len(t), (5,), (1, (2, 3)))
p, q = 1, 2
p, q = q, p
print(p, q)
print((1, 2) < (1, 3), (2, "a") > (1, "z"), (1, "a") == (1, "a"), max([(1, "b"), (1, "a")]))
points = [(3, 4), (1, 1), (0, 5)]
for px, py in points:
    print(px * py, end=",")
print()
for i, (px, py) in enumerate(points):
    print(i, px + py)
for (ax, ay), (bx, by) in zip(points, points[1:]):
    print(ax - bx, ay - by)
for name, score in zip(["ann", "bob", "cy"], [90, 85]):
    print(name, score)
def minmax(xs: list[int]) -> tuple[int, int]:
    return min(xs), max(xs)
lo, hi = minmax([4, -2, 9])
print(lo, hi, minmax([7]))
